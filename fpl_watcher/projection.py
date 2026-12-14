"""Expected points per player per gameweek: a simple, explainable heuristic.

per appearance  = blend of form, points per game and an xG/xA estimate; form and points per game
                  are pulled toward the position's average while the sample is small
per fixture     = (per appearance + fixture adjustment) x minutes factor x availability
                  ratings: the adjustment follows FPL scoring: the player's goal/assist points
                  scale with his team's expected goals, plus clean-sheet points x the change in
                  clean-sheet chance, minus the goals-conceded penalty, all against an average
                  fixture. fdr: a multiplier from FPL's difficulty and home/away instead.
per gameweek    = sum over that GW's fixtures (blank 0, double twice); the next GW is then
                  blended with FPL's own ep_next
horizon value   = sum of decay^i x GW i
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .config import SuggestSettings
from .teams import TeamModel, fixture_view

POSITIONS = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}
GOAL_POINTS = {"GKP": 6, "DEF": 6, "MID": 5, "FWD": 4}
CLEAN_SHEET_POINTS = {"GKP": 4, "DEF": 4, "MID": 1, "FWD": 0}


def _f(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def team_matches_played(fixtures: list[dict]) -> dict[int, int]:
    played: dict[int, int] = {}
    for fx in fixtures:
        if fx.get("finished") or fx.get("finished_provisional"):
            for t in (fx["team_h"], fx["team_a"]):
                played[t] = played.get(t, 0) + 1
    return played


def team_schedule(fixtures: list[dict], gws: list[int], model: TeamModel | None = None) -> dict[int, dict[int, list[dict]]]:
    """{team: {gw: [fixture, ...]}} for the horizon. A fixture: fdr, home, and with a team model
    its expected goals for (lam) and clean-sheet chance (cs)."""
    out: dict[int, dict[int, list]] = {}
    wanted = set(gws)
    for fx in fixtures:
        g = fx.get("event")
        if g not in wanted:
            continue
        for team, opp, home, fdr in ((fx["team_h"], fx["team_a"], True, fx.get("team_h_difficulty")),
                                     (fx["team_a"], fx["team_h"], False, fx.get("team_a_difficulty"))):
            f = {"fdr": fdr or 3, "home": home}
            if model is not None:
                v = fixture_view(model, team, opp, home)
                f.update(lam=v["xg_for"], lam_against=v["xg_against"], cs=v["cs"])
            out.setdefault(team, {}).setdefault(g, []).append(f)
    return out


@dataclass
class Norms:
    """The average fixture: expected goals for and against, and clean-sheet chance."""
    lam: float
    cs: float
    lam_against: float | None = None


def attack_rate(el: dict, pos: str) -> float:
    """Goal and assist points per 90 from xG and xA: the part of a player's score that follows
    how many goals his team is expected to score."""
    return GOAL_POINTS[pos] * (_f(el.get("expected_goals_per_90")) or 0) + 3 * (_f(el.get("expected_assists_per_90")) or 0)


def fixture_adjustment(fx: dict, el: dict, pos: str, s: SuggestSettings, norms: Norms) -> float:
    """Points per appearance this fixture adds or takes away against an average one (ratings)."""
    attack = attack_rate(el, pos) * (fx["lam"] / norms.lam - 1)
    clean_sheet = CLEAN_SHEET_POINTS[pos] * (fx["cs"] - norms.cs)
    conceded = 0.0
    if pos in ("GKP", "DEF") and norms.lam_against is not None:
        conceded = -0.5 * (fx["lam_against"] - norms.lam_against)      # -1 per 2 goals conceded
    return s.fixture_strength * (attack + clean_sheet + conceded)


def fixture_multiplier(fx: dict, pos: str, s: SuggestSettings, norms: Norms | None = None) -> float:
    """The fdr model's multiplier (FPL difficulty and home/away)."""
    return s.fdr_multipliers.get(fx["fdr"], 1.0) * (s.home if fx["home"] else s.away)


def league_norms(schedule: dict[int, dict[int, list[dict]]], model: TeamModel) -> Norms:
    """The average fixture over the horizon, so an average fixture adjusts nothing."""
    fxs = [f for by_gw in schedule.values() for fs in by_gw.values() for f in fs if "lam" in f]
    if not fxs:
        return Norms(lam=model.mu, cs=math.exp(-model.mu), lam_against=model.mu)
    n = len(fxs)
    return Norms(lam=sum(f["lam"] for f in fxs) / n, cs=sum(f["cs"] for f in fxs) / n,
                 lam_against=sum(f["lam_against"] for f in fxs) / n)


def position_priors(elements: list[dict]) -> dict[str, dict[str, float]]:
    """Average points per game and form by position, among regular players (5+ starts)."""
    acc: dict[str, list[tuple[float, float]]] = {}
    for el in elements:
        pos = POSITIONS.get(el.get("element_type"))
        if pos and (el.get("starts") or 0) >= 5:
            acc.setdefault(pos, []).append((_f(el.get("points_per_game")) or 0.0, _f(el.get("form")) or 0.0))
    return {pos: {"ppg": sum(a for a, _ in v) / len(v), "form": sum(b for _, b in v) / len(v)}
            for pos, v in acc.items() if v}


def xg_points(el: dict, pos: str) -> float | None:
    """Underlying points per 90: xG, xA, clean-sheet chance from expected goals conceded,
    saves (keepers, 1 point per 3) and bonus per start."""
    xg, xa = _f(el.get("expected_goals_per_90")), _f(el.get("expected_assists_per_90"))
    if xg is None and xa is None:
        return None
    pts = 2 + GOAL_POINTS[pos] * (xg or 0) + 3 * (xa or 0)
    xgc = _f(el.get("expected_goals_conceded_per_90"))
    if xgc is not None and CLEAN_SHEET_POINTS[pos]:
        pts += CLEAN_SHEET_POINTS[pos] * math.exp(-xgc)
    if pos == "GKP":
        pts += (_f(el.get("saves_per_90")) or 0) / 3
    starts = el.get("starts") or 0
    if starts:
        pts += (el.get("bonus") or 0) / starts
    return pts


def shrink(value: float | None, n: float, prior: float | None, k: float) -> float | None:
    """value measured over n matches, pulled toward prior as if k more matches were at the prior."""
    if value is None or prior is None or k <= 0:
        return value
    return (value * n + prior * k) / (n + k)


def per_appearance(el: dict, pos: str, s: SuggestSettings, priors: dict | None = None) -> float:
    games = (el.get("minutes") or 0) / 90
    prior = (priors or {}).get(pos, {})
    form = shrink(_f(el.get("form")), min(games, 4), prior.get("form"), s.shrink_form)
    ppg = shrink(_f(el.get("points_per_game")), games, prior.get("ppg"), s.shrink_ppg)
    parts = [(s.weight_form, form), (s.weight_ppg, ppg),
             (s.weight_xg, xg_points(el, pos) if (el.get("minutes") or 0) >= 90 else None)]
    parts = [(w, v) for w, v in parts if v is not None and w > 0]
    total_w = sum(w for w, _ in parts)
    return sum(w * v for w, v in parts) / total_w if total_w else 0.0


def minutes_factor(el: dict, team_played: int) -> float:
    """Share of the team's matches this player started. A new signing with no team games yet: 1."""
    if team_played <= 0:
        return 1.0
    starts = el.get("starts")
    if starts is None:                       # older data: estimate starts from minutes
        starts = (el.get("minutes") or 0) / 80
    return max(0.0, min(1.0, starts / team_played))


def availability(el: dict, offset: int, s: SuggestSettings) -> float:
    chance = el.get("chance_of_playing_next_round")
    if chance is None:
        return 1.0 if el.get("status", "a") == "a" else 0.0
    return min(1.0, chance / 100 + s.recovery_per_gw * offset)


def project_player(el: dict, schedule: dict[int, list], gws: list[int], team_played: int,
                   s: SuggestSettings, norms: Norms | None = None, priors: dict | None = None) -> dict:
    pos = POSITIONS.get(el["element_type"])
    if pos is None:
        return {"by_gw": {g: 0.0 for g in gws}, "horizon_value": 0.0}
    app = per_appearance(el, pos, s, priors)
    mins = minutes_factor(el, team_played)

    def fixture_points(fx: dict) -> float:
        if s.fixture_model == "ratings" and norms is not None and "lam" in fx:
            return max(0.0, app + fixture_adjustment(fx, el, pos, s, norms)) * mins
        return app * mins * fixture_multiplier(fx, pos, s)

    by_gw = {}
    for i, g in enumerate(gws):
        avail = availability(el, i, s)
        pts = sum(fixture_points(fx) * avail for fx in schedule.get(g, []))
        if i == 0 and s.ep_next_weight > 0:
            ep = _f(el.get("ep_next"))
            if ep is not None:
                pts = (1 - s.ep_next_weight) * pts + s.ep_next_weight * ep
        by_gw[g] = round(pts, 2)
    value = sum(s.decay ** i * by_gw[g] for i, g in enumerate(gws))
    return {"by_gw": by_gw, "horizon_value": round(value, 2)}


def project_all(elements: list[dict], fixtures: list[dict], gws: list[int], s: SuggestSettings,
                model: TeamModel | None = None) -> dict[int, dict]:
    use = model if s.fixture_model == "ratings" else None
    played = team_matches_played(fixtures)
    sched = team_schedule(fixtures, gws, use)
    norms = league_norms(sched, use) if use else None
    priors = position_priors(elements)
    return {el["id"]: project_player(el, sched.get(el["team"], {}), gws, played.get(el["team"], 0), s, norms, priors)
            for el in elements}
