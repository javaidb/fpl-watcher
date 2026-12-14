"""Team form, strength ratings and match odds, from FPL's free match data.

Match-level first: one row per team per finished match (goals from fixtures/, xG summed from
the players' event/{gw}/live/ stats). Everything else is built from those rows:

  form     last 5 / 10 matches: results, points, goals and xG for and against
  ratings  attack and defence strength (1.0 = league average), adjusted for the opponents faced,
           recent matches weighted more, shrunk toward average early in the season
  odds     for any fixture: each side's expected goals, then (independent Poisson) the chance of
           a home win, draw, away win and each side's clean sheet

Provenance: a team's xG comes from the players it has now (a January signing's earlier xG counts
for his new club), and in a double gameweek the GW's xG is split across the two matches, so those
rows are marked xg_estimated.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .config import TeamSettings

MAX_GOALS = 10


def _f(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def played(fx: dict) -> bool:
    return bool(fx.get("finished") or fx.get("finished_provisional")) and fx.get("team_h_score") is not None


# ---- match rows ----------------------------------------------------------------------------------

def team_xg_by_gw(live: dict, player_team: dict[int, int]) -> dict[int, float]:
    """{team: xG} for one gameweek: the sum of its players' xG."""
    out: dict[int, float] = {}
    for el in live.get("elements") or []:
        st = el.get("stats") or {}
        team = player_team.get(el["id"])
        if team is None or not st.get("minutes"):
            continue
        out[team] = out.get(team, 0.0) + _f(st.get("expected_goals"))
    return out


def team_matches(fixtures: list[dict], live_by_gw: dict[int, dict], elements: list[dict]) -> list[dict]:
    player_team = {e["id"]: e["team"] for e in elements}
    done = sorted((fx for fx in fixtures if played(fx) and fx.get("event")),
                  key=lambda fx: (fx.get("kickoff_time") or "", fx["id"]))
    xg = {gw: team_xg_by_gw(live, player_team) for gw, live in live_by_gw.items()}

    # A team's matches per GW, to split a double gameweek's xG
    per_gw: dict[tuple[int, int], list[dict]] = {}
    for fx in done:
        for t in (fx["team_h"], fx["team_a"]):
            per_gw.setdefault((t, fx["event"]), []).append(fx)

    def share(team: int, fx: dict) -> tuple[float | None, bool]:
        gw_xg = xg.get(fx["event"], {}).get(team) if fx["event"] in xg else None
        if gw_xg is None:
            return None, False
        games = per_gw[(team, fx["event"])]
        if len(games) == 1:
            return gw_xg, False
        goals = lambda g: (g["team_h_score"] if g["team_h"] == team else g["team_a_score"]) + 0.5
        return gw_xg * goals(fx) / sum(goals(g) for g in games), True

    rows = []
    for fx in done:
        for home in (True, False):
            team, opp = (fx["team_h"], fx["team_a"]) if home else (fx["team_a"], fx["team_h"])
            gf, ga = (fx["team_h_score"], fx["team_a_score"]) if home else (fx["team_a_score"], fx["team_h_score"])
            xgf, est_f = share(team, fx)
            xga, est_a = share(opp, fx)
            rows.append({"fixture": fx["id"], "gw": fx["event"], "kickoff": fx.get("kickoff_time"),
                         "team": team, "opponent": opp, "home": home, "gf": gf, "ga": ga,
                         "xgf": None if xgf is None else round(xgf, 2),
                         "xga": None if xga is None else round(xga, 2),
                         "result": "W" if gf > ga else "D" if gf == ga else "L",
                         "xg_estimated": est_f or est_a})
    return rows


# ---- form ----------------------------------------------------------------------------------------

def form(rows: list[dict], n: int | None = None) -> dict:
    """Over a team's last n matches (all, if n is None); rows oldest first."""
    rs = rows[-n:] if n else rows
    if not rs:
        return {"matches": 0}
    k = len(rs)
    xg_rows = [r for r in rs if r["xgf"] is not None]
    pts = sum(3 if r["result"] == "W" else 1 if r["result"] == "D" else 0 for r in rs)
    return {
        "matches": k,
        "results": "".join(r["result"] for r in rs),
        "ppg": round(pts / k, 2),
        "gf": round(sum(r["gf"] for r in rs) / k, 2),
        "ga": round(sum(r["ga"] for r in rs) / k, 2),
        "xgf": round(sum(r["xgf"] for r in xg_rows) / len(xg_rows), 2) if xg_rows else None,
        "xga": round(sum(r["xga"] for r in xg_rows) / len(xg_rows), 2) if xg_rows else None,
    }


# ---- ratings and odds ----------------------------------------------------------------------------

@dataclass
class TeamModel:
    attack: dict[int, float]
    defence: dict[int, float]        # > 1 concedes more than average
    mu: float                        # league average goals per team per match (evidence units)
    home_edge: float                 # home side's goals x this, away side's / this
    matches: int

    def expected_goals(self, home: int, away: int) -> tuple[float, float]:
        lh = self.mu * self.attack.get(home, 1.0) * self.defence.get(away, 1.0) * self.home_edge
        la = self.mu * self.attack.get(away, 1.0) * self.defence.get(home, 1.0) / self.home_edge
        return lh, la

    def odds(self, home: int, away: int) -> dict:
        lh, la = self.expected_goals(home, away)
        return match_odds(lh, la)


def poisson(k: int, lam: float) -> float:
    return math.exp(-lam) * lam ** k / math.factorial(k)


def match_odds(lh: float, la: float) -> dict:
    ph = [poisson(k, lh) for k in range(MAX_GOALS + 1)]
    pa = [poisson(k, la) for k in range(MAX_GOALS + 1)]
    win = sum(ph[i] * pa[j] for i in range(MAX_GOALS + 1) for j in range(i))
    draw = sum(ph[i] * pa[i] for i in range(MAX_GOALS + 1))
    loss = sum(ph[i] * pa[j] for i in range(MAX_GOALS + 1) for j in range(i + 1, MAX_GOALS + 1))
    total = win + draw + loss
    return {"xg_home": round(lh, 2), "xg_away": round(la, 2),
            "home_win": win / total, "draw": draw / total, "away_win": loss / total,
            "home_cs": math.exp(-la), "away_cs": math.exp(-lh)}


def evidence(r: dict, s: TeamSettings, side: str) -> float:
    goals, xg = (r["gf"], r["xgf"]) if side == "for" else (r["ga"], r["xga"])
    return goals if xg is None else s.xg_weight * xg + (1 - s.xg_weight) * goals


def fit(rows: list[dict], team_ids: list[int], s: TeamSettings) -> TeamModel:
    if not rows:
        return TeamModel({t: 1.0 for t in team_ids}, {t: 1.0 for t in team_ids}, 1.35, 1.1, 0)
    # Recency: each team's own matches, newest age 0
    by_team: dict[int, list[dict]] = {}
    for r in rows:
        by_team.setdefault(r["team"], []).append(r)
    weighted = []
    for t, rs in by_team.items():
        for age, r in enumerate(reversed(rs)):
            weighted.append((r, 0.5 ** (age / s.half_life)))

    home_for = [evidence(r, s, "for") for r in rows if r["home"]]
    away_for = [evidence(r, s, "for") for r in rows if not r["home"]]
    mu = sum(home_for + away_for) / len(rows)
    home_edge = math.sqrt((sum(home_for) / len(home_for)) / (sum(away_for) / len(away_for))) \
        if home_for and away_for and sum(away_for) > 0 else 1.1

    att = {t: 1.0 for t in team_ids}
    dfn = {t: 1.0 for t in team_ids}
    prior = s.prior_matches * mu
    for _ in range(s.iterations):
        num_a = {t: prior for t in team_ids}; den_a = {t: prior for t in team_ids}
        num_d = {t: prior for t in team_ids}; den_d = {t: prior for t in team_ids}
        for r, w in weighted:
            t, o = r["team"], r["opponent"]
            venue = home_edge if r["home"] else 1 / home_edge
            num_a[t] += w * evidence(r, s, "for")
            den_a[t] += w * mu * dfn.get(o, 1.0) * venue
            num_d[t] += w * evidence(r, s, "against")
            den_d[t] += w * mu * att.get(o, 1.0) / venue
        att = {t: num_a[t] / den_a[t] for t in team_ids}
        dfn = {t: num_d[t] / den_d[t] for t in team_ids}
        ma, md = sum(att.values()) / len(att), sum(dfn.values()) / len(dfn)
        att = {t: v / ma for t, v in att.items()}
        dfn = {t: v / md for t, v in dfn.items()}
    return TeamModel(att, dfn, mu, home_edge, len(rows) // 2)


# ---- the snapshot section ------------------------------------------------------------------------

def build_model(raw: dict, s: TeamSettings) -> tuple[TeamModel, list[dict]]:
    boot = raw["bootstrap"]
    rows = team_matches(raw["fixtures"], raw.get("live") or {}, boot["elements"])
    return fit(rows, [t["id"] for t in boot["teams"]], s), rows


def teams_section(model: TeamModel, rows: list[dict], teams: dict[int, dict]) -> list[dict]:
    out = []
    for tid, t in teams.items():
        rs = [r for r in rows if r["team"] == tid]
        season, last5 = form(rs), form(rs, 5)
        trend = None
        if last5.get("xgf") is not None and season.get("xgf") is not None and season["matches"] >= 8:
            delta = (last5["xgf"] - last5["xga"]) - (season["xgf"] - season["xga"])
            trend = "rising" if delta > 0.3 else "falling" if delta < -0.3 else "steady"
        out.append({
            "team": t["short_name"], "name": t["name"],
            "attack": round(model.attack.get(tid, 1.0), 2), "defence": round(model.defence.get(tid, 1.0), 2),
            "form5": last5, "form10": form(rs, 10), "season": season,
            "home": form([r for r in rs if r["home"]]), "away": form([r for r in rs if not r["home"]]),
            "trend": trend,
            "xg_estimated_matches": sum(1 for r in rs if r["xg_estimated"]),
        })
    out.sort(key=lambda x: -(x["attack"] / x["defence"]))
    return out


def fixture_view(model: TeamModel, team: int, opp: int, home: bool) -> dict:
    """One team's view of a fixture: its expected goals for/against, win/draw/loss and clean sheet."""
    o = model.odds(team, opp) if home else model.odds(opp, team)
    if home:
        return {"xg_for": o["xg_home"], "xg_against": o["xg_away"], "win": o["home_win"], "draw": o["draw"],
                "loss": o["away_win"], "cs": o["home_cs"]}
    return {"xg_for": o["xg_away"], "xg_against": o["xg_home"], "win": o["away_win"], "draw": o["draw"],
            "loss": o["home_win"], "cs": o["away_cs"]}
