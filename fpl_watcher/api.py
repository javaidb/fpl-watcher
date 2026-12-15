"""HTTP access to the public FPL API (fantasy.premierleague.com/api/).

- No login: only endpoints anyone can read.
- At most `max_rps` requests per second; 429 and 5xx retried with backoff.
- bootstrap-static and fixtures are cached on disk for `cache_minutes`: they are large and
  change slowly, and every command needs them.
- What never changes (a finished gameweek's live data, past picks, player histories) is kept under
  cache/seasons/<2026-27>/, since gameweek numbers start again every season. When a new season
  appears in bootstrap-static, the earlier seasons' folders are removed.
"""
from __future__ import annotations

import json
import logging
import shutil
import time
from pathlib import Path

import requests

from . import __version__

log = logging.getLogger(__name__)

RETRY_STATUS = {429, 500, 502, 503, 504}


class FplError(Exception):
    pass


def season_of(bootstrap: dict) -> str | None:
    """'2026-27' from the season's first deadline, None if bootstrap has no gameweeks."""
    deadlines = [e.get("deadline_time") for e in bootstrap.get("events") or [] if e.get("deadline_time")]
    if not deadlines:
        return None
    year = int(min(deadlines)[:4])
    return f"{year}-{(year + 1) % 100:02d}"


LEGACY_DIRS = ("live", "picks", "players")      # before seasons: cache/live/gw01.json etc.


class FplClient:
    def __init__(self, base_url: str = "https://fantasy.premierleague.com/api/", max_rps: float = 1.0,
                 timeout: float = 30.0, cache_dir: Path | None = None, cache_minutes: float = 30.0,
                 max_tries: int = 4, backoff_base: float = 2.0, session=None, sleep=time.sleep,
                 clock=time.monotonic):
        self.base_url = base_url.rstrip("/") + "/"
        self.min_interval = 1.0 / max_rps if max_rps > 0 else 0.0
        self.timeout = timeout
        self.cache_dir = cache_dir
        self.cache_seconds = cache_minutes * 60
        self.max_tries = max_tries
        self.backoff_base = backoff_base
        self.sleep = sleep
        self.clock = clock
        self._last = float("-inf")
        self._season: str | None = None
        self.requests_made = 0
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": f"fpl-watcher/{__version__}",
                                     "Accept": "application/json"})

    # ---- transport ------------------------------------------------------------------------------

    def _throttle(self):
        wait = self._last + self.min_interval - self.clock()
        if wait > 0:
            self.sleep(wait)
        self._last = self.clock()

    def get_json(self, path: str):
        url = self.base_url + path.lstrip("/")
        for attempt in range(1, self.max_tries + 1):
            self._throttle()
            self.requests_made += 1
            try:
                resp = self.session.get(url, timeout=self.timeout)
            except requests.RequestException as e:
                if attempt == self.max_tries:
                    raise FplError(f"GET {url}: {e}") from e
                delay = self.backoff_base ** attempt
                log.warning("GET %s failed (%s); retry %d in %.0fs", url, e, attempt, delay)
                self.sleep(delay)
                continue
            if resp.status_code == 200:
                try:
                    return resp.json()
                except ValueError as e:
                    # During updates FPL serves an HTML "the game is being updated" page
                    raise FplError(f"GET {url}: not JSON (is the game being updated?)") from e
            if resp.status_code in RETRY_STATUS and attempt < self.max_tries:
                delay = self.backoff_base ** attempt
                retry_after = resp.headers.get("Retry-After", "")
                if retry_after.isdigit():
                    delay = max(delay, float(retry_after))
                log.warning("GET %s -> %d; retry %d in %.0fs", url, resp.status_code, attempt, delay)
                self.sleep(delay)
                continue
            raise FplError(f"GET {url} -> HTTP {resp.status_code}")
        raise FplError(f"GET {url}: gave up")  # pragma: no cover

    def _cached(self, name: str, path: str, refresh: bool):
        file = self.cache_dir / f"{name}.json" if self.cache_dir else None
        if file and not refresh and file.is_file() and time.time() - file.stat().st_mtime < self.cache_seconds:
            try:
                return json.loads(file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                log.debug("cache %s unreadable; fetching", file)
        data = self.get_json(path)
        if file:
            try:
                file.parent.mkdir(parents=True, exist_ok=True)
                tmp = file.with_suffix(".tmp")
                tmp.write_text(json.dumps(data), encoding="utf-8")
                tmp.replace(file)
            except OSError as e:
                log.warning("could not cache %s (%s)", name, e)
        return data

    # ---- seasons --------------------------------------------------------------------------------

    @property
    def season(self) -> str:
        """The current season, from bootstrap-static. The first time it is asked for, folders of
        other seasons (and the pre-season flat layout) are removed."""
        if self._season is None:
            self._season = season_of(self.bootstrap()) or "unknown"
            self._prune()
        return self._season

    def _prune(self) -> None:
        if not self.cache_dir:
            return
        old = [self.cache_dir / d for d in LEGACY_DIRS]
        seasons = self.cache_dir / "seasons"
        if seasons.is_dir():
            old += [d for d in seasons.iterdir() if d.is_dir() and d.name != self._season]
        for d in old:
            if d.is_dir():
                log.info("removing %s: not season %s", d, self._season)
                shutil.rmtree(d, ignore_errors=True)

    def _season_file(self, sub: str, name: str) -> Path | None:
        return self.cache_dir / "seasons" / self.season / sub / f"{name}.json" if self.cache_dir else None

    # ---- endpoints ------------------------------------------------------------------------------

    def bootstrap(self, refresh: bool = False) -> dict:
        return self._cached("bootstrap-static", "bootstrap-static/", refresh)

    def fixtures(self, refresh: bool = False) -> list:
        return self._cached("fixtures", "fixtures/", refresh)

    def event_live(self, gw: int, final: bool) -> dict:
        """Every player's stats for one gameweek. Once a GW is final (all its matches confirmed)
        it never changes, so it is kept for good; until then it's cached like bootstrap."""
        file = self._season_file("live", f"gw{gw:02d}")
        if file and file.is_file():
            try:
                stored = json.loads(file.read_text(encoding="utf-8"))
                fresh = time.time() - file.stat().st_mtime < self.cache_seconds
                if stored.get("final") or fresh:
                    return stored["data"]
            except (OSError, ValueError, KeyError):
                log.debug("cache %s unreadable; fetching", file)
        data = self.get_json(f"event/{gw}/live/")
        if file:
            try:
                file.parent.mkdir(parents=True, exist_ok=True)
                tmp = file.with_suffix(".tmp")
                tmp.write_text(json.dumps({"final": final, "data": data}), encoding="utf-8")
                tmp.replace(file)
            except OSError as e:
                log.warning("could not cache live GW%s (%s)", gw, e)
        return data

    def _stored(self, sub: str, name: str, fetch, keep) -> dict:
        """A JSON file under cache/seasons/<season>/<sub>/ kept as long as keep(data) says it's still good."""
        file = self._season_file(sub, name)
        if file and file.is_file():
            try:
                data = json.loads(file.read_text(encoding="utf-8"))
                if keep(data, file):
                    return data
            except (OSError, ValueError):
                log.debug("cache %s unreadable; fetching", file)
        data = fetch()
        if file:
            try:
                file.parent.mkdir(parents=True, exist_ok=True)
                tmp = file.with_suffix(".tmp")
                tmp.write_text(json.dumps(data), encoding="utf-8")
                tmp.replace(file)
            except OSError as e:
                log.warning("could not cache %s/%s (%s)", sub, name, e)
        return data

    def past_picks(self, entry_id: int, gw: int) -> dict:
        """Picks for a gameweek whose deadline has passed: they never change, so kept for good."""
        return self._stored("picks", f"{entry_id}-gw{gw:02d}", lambda: self.picks(entry_id, gw),
                            lambda data, file: True)

    def element_summary(self, element_id: int, need_round: int = 0) -> dict:
        """A player's match-by-match history (with his price each round). The cached copy is used
        while it covers need_round."""
        def covers(data, file):
            rounds = [h.get("round") or 0 for h in data.get("history") or []]
            # A player who hasn't featured lately has no recent rows: a day-old copy is fine too
            return (bool(rounds) and max(rounds) >= need_round) or time.time() - file.stat().st_mtime < 86400
        return self._stored("players", str(element_id), lambda: self.get_json(f"element-summary/{element_id}/"),
                            covers)

    def entry(self, entry_id: int) -> dict:
        return self.get_json(f"entry/{entry_id}/")

    def history(self, entry_id: int) -> dict:
        return self.get_json(f"entry/{entry_id}/history/")

    def transfers(self, entry_id: int) -> list:
        return self.get_json(f"entry/{entry_id}/transfers/")

    def picks(self, entry_id: int, gw: int) -> dict:
        return self.get_json(f"entry/{entry_id}/event/{gw}/picks/")

    def league_standings(self, league_id: int, page: int = 1) -> dict:
        return self.get_json(f"leagues-classic/{league_id}/standings/?page_standings={page}")
