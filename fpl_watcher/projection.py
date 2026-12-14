"""Expected points per player per gameweek: a simple, explainable heuristic.

per appearance  = blend of form, points per game and an xG/xA estimate
per fixture     = per appearance x minutes factor x availability x fixture multiplier
                  (ratings: from the team model's expected goals and clean-sheet chance;
                   fdr: FPL's difficulty and home/away)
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
                f.update(lam=v["xg_for"], cs=v["cs"])
            out.setdefault(team, {}).setdefault(g, []).append(f)
    return out


@dataclass
class Norms:
    """League averages the ratings multipliers are relative to."""
    lam: float
    cs: float


def fixture_multiplier(fx: dict, pos: str, s: SuggestSettings, norms: Norms | None) -> float:
    if s.fixture_model == "ratings" and norms is not None and "lam" in fx:
        a, c = s.attack_share.get(pos, 0.5), s.cs_share.get(pos, 0.0)
        return a * fx["lam"] / norms.lam + c * fx["cs"] / norms.cs + (1 - a - c)
    return s.fdr_multipliers.get(fx["fdr"], 1.0) * (s.home if fx["home"] else s.away)


def league_norms(schedule: dict[int, dict[int, list[dict]]], model: TeamModel) -> Norms:
    """Average expected goals and clean-sheet chance over the horizon's fixtures, so that an
    average fixture has a multiplier of 1."""
    fxs = [f for by_gw in schedule.values() for fs in by_gw.values() for f in fs if "lam" in f]
    if not fxs:
        return Norms(lam=model.mu, cs=math.exp(-model.mu))
    return Norms(lam=sum(f["lam"] for f in fxs) / len(fxs), cs=sum(f["cs"] for f in fxs) / len(fxs))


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


def per_appearance(el: dict, pos: str, s: SuggestSettings) -> float:
    parts = [(s.weight_form, _f(el.get("form"))), (s.weight_ppg, _f(el.get("points_per_game"))),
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
                   s: SuggestSettings, norms: Norms | None = None) -> dict:
    pos = POSITIONS.get(el["element_type"])
    if pos is None:
        return {"by_gw": {g: 0.0 for g in gws}, "horizon_value": 0.0}
    base = per_appearance(el, pos, s) * minutes_factor(el, team_played)
    by_gw = {}
    for i, g in enumerate(gws):
        avail = availability(el, i, s)
        pts = sum(base * avail * fixture_multiplier(fx, pos, s, norms) for fx in schedule.get(g, []))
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
    return {el["id"]: project_player(el, sched.get(el["team"], {}), gws, played.get(el["team"], 0), s, norms)
            for el in elements}
