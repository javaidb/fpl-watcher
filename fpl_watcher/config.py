"""Settings: config.yaml for behaviour, me.yaml for anything personal.

Nothing personal lives in the code or config.yaml: the FPL team id, leagues and rivals come
only from the profile file (me.yaml), which is gitignored and on the Pi lives in /etc/fpl-watcher.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

log = logging.getLogger(__name__)

DEFAULT_CONFIG_PATHS = ("/etc/fpl-watcher/config.yaml", "config.yaml")
DEFAULT_PROFILE_PATHS = ("/etc/fpl-watcher/me.yaml", "me.yaml")


class ConfigError(Exception):
    pass


@dataclass
class SuggestSettings:
    """Knobs for projections, lineup and transfer advice (config.yaml `suggest:`)."""
    # Per-appearance points: a blend of these (weights are normalised over what's available)
    weight_form: float = 0.25             # last 30 days: responsive but noisy
    weight_ppg: float = 0.40              # season average
    weight_xg: float = 0.35               # underlying numbers (xG, xA, xGC, saves, bonus)
    ep_next_weight: float = 0.2           # next GW blended with FPL's ep_next (which mostly tracks form)
    # How fixtures change a player's projection:
    #   ratings: from the team model (teams.py): expected goals for, and clean-sheet chance
    #   fdr: FPL's 1-5 difficulty with the multipliers below, and home/away
    fixture_model: str = "ratings"
    # Under ratings: the share of a player's points that follows his team's expected goals
    # (attack) and its clean-sheet chance (defence); the rest is unaffected by the fixture
    attack_share: dict[str, float] = field(
        default_factory=lambda: {"GKP": 0.1, "DEF": 0.3, "MID": 0.7, "FWD": 0.9})
    cs_share: dict[str, float] = field(
        default_factory=lambda: {"GKP": 0.6, "DEF": 0.5, "MID": 0.1, "FWD": 0.0})
    fdr_multipliers: dict[int, float] = field(
        default_factory=lambda: {1: 1.25, 2: 1.12, 3: 1.0, 4: 0.87, 5: 0.75})
    home: float = 1.05                    # fdr model only: the ratings model has its own home edge
    away: float = 0.95
    recovery_per_gw: float = 0.25         # an injured player's chance rises this much per GW after the next
    decay: float = 0.85                   # GW i of the horizon counts decay^i
    bench_weight: float = 0.1             # bench points' share in a squad's value
    hit_cost: float = 4.0
    ft_value: float = 1.5                 # what a free transfer carried to next week is worth, in points
    max_transfers: int = 3
    candidates_per_position: int = 15
    min_chance_in: int = 50               # don't suggest buying players below this chance next GW


@dataclass
class TeamSettings:
    """The team strength model (config.yaml `teams:`)."""
    xg_weight: float = 0.6                # a match's evidence: this share xG, the rest actual goals
    half_life: float = 6.0                # a match this many matches ago counts half
    prior_matches: float = 4.0            # every team starts with this many average matches
    iterations: int = 25


@dataclass
class Config:
    data_dir: Path = Path("data")
    log_dir: Path = Path("logs")
    profile_path: str | None = None       # from paths.profile; else the defaults

    api_base_url: str = "https://fantasy.premierleague.com/api/"
    api_timeout: float = 30.0
    max_requests_per_second: float = 1.0
    cache_minutes: float = 30.0

    horizon_gws: int = 5
    league_top_n: int = 5

    suggest: SuggestSettings = field(default_factory=SuggestSettings)
    teams: TeamSettings = field(default_factory=TeamSettings)

    @property
    def snapshot_dir(self) -> Path:
        return self.data_dir / "snapshots"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"


@dataclass
class League:
    id: int
    label: str | None = None


@dataclass
class Profile:
    entry_id: int
    leagues: list[League] = field(default_factory=list)   # empty: every private classic league
    rivals: list[int] = field(default_factory=list)


def _readable(p: str | None) -> bool:
    return bool(p) and Path(p).is_file() and os.access(p, os.R_OK)


def load_config(path: str | None = None) -> Config:
    candidates = [path] if path else [os.environ.get("FPL_WATCHER_CONFIG"), *DEFAULT_CONFIG_PATHS]
    raw: dict = {}
    base = Path.cwd()
    for c in candidates:
        if c and (Path(c).is_file() if path else _readable(c)):
            with open(c, encoding="utf-8") as f:
                raw = yaml.safe_load(f) or {}
            base = Path(c).resolve().parent
            log.debug("config from %s", c)
            break
    else:
        if path:
            raise ConfigError(f"config file not found: {path}")

    rel = lambda p: p if p is None or Path(p).is_absolute() else str(base / p)
    cfg = Config()
    paths = raw.get("paths") or {}
    cfg.data_dir = Path(rel(paths.get("data_dir", str(cfg.data_dir))))
    cfg.log_dir = Path(rel(paths.get("log_dir", str(cfg.log_dir))))
    cfg.profile_path = rel(paths.get("profile")) if paths.get("profile") else None

    api = raw.get("api") or {}
    cfg.api_base_url = str(api.get("base_url", cfg.api_base_url)).rstrip("/") + "/"
    cfg.api_timeout = float(api.get("timeout", cfg.api_timeout))
    cfg.max_requests_per_second = float(api.get("max_requests_per_second", cfg.max_requests_per_second))
    cfg.cache_minutes = float(api.get("cache_minutes", cfg.cache_minutes))

    comp = raw.get("compile") or {}
    cfg.horizon_gws = int(comp.get("horizon_gws", cfg.horizon_gws))
    cfg.league_top_n = int(comp.get("league_top_n", cfg.league_top_n))
    if cfg.horizon_gws < 1:
        raise ConfigError("compile.horizon_gws must be at least 1")
    cfg.suggest = parse_section(SuggestSettings(), raw.get("suggest") or {}, "suggest")
    if cfg.suggest.fixture_model not in ("ratings", "fdr"):
        raise ConfigError("suggest.fixture_model must be ratings or fdr")
    cfg.teams = parse_section(TeamSettings(), raw.get("teams") or {}, "teams")
    return cfg


def parse_suggest(raw: dict) -> SuggestSettings:
    return parse_section(SuggestSettings(), raw, "suggest")


def parse_section(s, raw: dict, name: str):
    """Overlay a YAML mapping on a settings dataclass, checking names and types."""
    for key, value in raw.items():
        if not hasattr(s, key):
            raise ConfigError(f"unknown setting {name}.{key}")
        current = getattr(s, key)
        if isinstance(current, dict):
            key_type = type(next(iter(current)))
            try:
                value = {**current, **{key_type(k): float(v) for k, v in (value or {}).items()}}
            except (TypeError, ValueError, AttributeError):
                raise ConfigError(f"{name}.{key} wants a mapping like {current}") from None
        else:
            try:
                value = type(current)(value)
            except (TypeError, ValueError):
                raise ConfigError(f"{name}.{key} must be a {type(current).__name__}, got {value!r}") from None
        setattr(s, key, value)
    return s


def _int(value, what: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{what} must be a number, got {value!r}") from None


def parse_profile(raw: dict) -> Profile:
    if not isinstance(raw, dict) or "entry_id" not in raw:
        raise ConfigError("profile needs entry_id (your FPL team id)")
    leagues = []
    for item in raw.get("leagues") or []:
        if isinstance(item, dict):
            leagues.append(League(_int(item.get("id"), "leagues[].id"), item.get("label")))
        else:
            leagues.append(League(_int(item, "leagues[]")))
    rivals = [_int(r, "rivals[]") for r in raw.get("rivals") or []]
    return Profile(entry_id=_int(raw["entry_id"], "entry_id"), leagues=leagues, rivals=rivals)


def load_profile(cfg: Config, path: str | None = None) -> Profile:
    """The personal file. Order: --profile, FPL_WATCHER_PROFILE, paths.profile, then the defaults."""
    if path:
        candidates = [path]
    else:
        candidates = [os.environ.get("FPL_WATCHER_PROFILE"), cfg.profile_path, *DEFAULT_PROFILE_PATHS]
    for c in candidates:
        if c and Path(c).is_file():
            with open(c, encoding="utf-8") as f:
                raw = yaml.safe_load(f) or {}
            log.debug("profile from %s", c)
            return parse_profile(raw)
    tried = ", ".join(c for c in candidates if c)
    raise ConfigError(f"no profile found (tried {tried}); copy me.example.yaml to me.yaml and set entry_id")
