import itertools
import math

import pytest

from fpl_watcher.config import TeamSettings
from fpl_watcher.teams import fit, fixture_view, form, match_odds, team_matches

S = TeamSettings(prior_matches=1.0)


def fx(fid, gw, h, a, hs, as_, ko=None, finished=True):
    return {"id": fid, "event": gw, "team_h": h, "team_a": a, "team_h_score": hs, "team_a_score": as_,
            "finished": finished, "kickoff_time": ko or f"2026-09-{gw:02d}T15:00:00Z"}


def round_robin(score):
    """4 teams play each other home and away; score(h, a) -> (home goals, away goals)."""
    out, fid, gw = [], 1, 1
    for h, a in itertools.permutations([1, 2, 3, 4], 2):
        out.append(fx(fid, gw, h, a, *score(h, a)))
        fid += 1
        gw += 1
    return out


def test_ratings_recover_strength_order():
    # team 1 scores 3 and concedes 0 against anyone; the others are level at 1-1
    fixtures = round_robin(lambda h, a: (3, 0) if h == 1 else (0, 3) if a == 1 else (1, 1))
    rows = team_matches(fixtures, {}, [])
    m = fit(rows, [1, 2, 3, 4], S)
    assert m.attack[1] > 1 > m.attack[2]
    assert m.defence[1] < 1 < m.defence[2]
    assert sum(m.attack.values()) / 4 == pytest.approx(1)
    assert sum(m.defence.values()) / 4 == pytest.approx(1)
    assert m.matches == 12


def test_recent_matches_count_more():
    # team 1 was poor early and strong lately; team 2 the reverse
    early = [fx(i, i, 1, 2, 0, 3) for i in range(1, 6)]
    late = [fx(i, i, 1, 2, 3, 0) for i in range(6, 9)]
    m = fit(team_matches(early + late, {}, []), [1, 2], TeamSettings(half_life=2, prior_matches=0.5))
    assert m.attack[1] > m.attack[2]


def test_no_matches_is_neutral():
    m = fit([], [1, 2], S)
    assert m.attack == {1: 1.0, 2: 1.0} and m.matches == 0


def test_odds_add_up_and_follow_strength():
    o = match_odds(2.0, 1.0)
    assert o["home_win"] + o["draw"] + o["away_win"] == pytest.approx(1)
    assert o["home_win"] > o["away_win"]
    assert o["home_cs"] == pytest.approx(math.exp(-1.0)) and o["away_cs"] == pytest.approx(math.exp(-2.0))
    assert match_odds(1.2, 1.2)["home_win"] == pytest.approx(match_odds(1.2, 1.2)["away_win"])


def test_fixture_view_is_each_sides_perspective():
    fixtures = round_robin(lambda h, a: (3, 0) if h == 1 else (0, 3) if a == 1 else (1, 1))
    m = fit(team_matches(fixtures, {}, []), [1, 2, 3, 4], S)
    home = fixture_view(m, 1, 2, True)
    away = fixture_view(m, 2, 1, False)
    assert home["win"] == pytest.approx(away["loss"]) and home["xg_for"] == away["xg_against"]
    assert home["win"] > 0.5 and home["cs"] > away["cs"]


def test_xg_from_live_and_double_gameweek_split():
    elements = [{"id": 10, "team": 1}, {"id": 20, "team": 2}, {"id": 30, "team": 3}]
    live = {1: {"elements": [
        {"id": 10, "stats": {"minutes": 90, "expected_goals": "1.50"}},
        {"id": 20, "stats": {"minutes": 180, "expected_goals": "2.00"}},     # team 2 plays twice
        {"id": 30, "stats": {"minutes": 90, "expected_goals": "0.40"}},
        {"id": 99, "stats": {"minutes": 90, "expected_goals": "5.00"}},      # unknown player
    ]}}
    fixtures = [fx(1, 1, 1, 2, 1, 1, ko="2026-09-01T15:00:00Z"), fx(2, 1, 2, 3, 2, 0, ko="2026-09-04T15:00:00Z")]
    rows = team_matches(fixtures, live, elements)
    t1 = next(r for r in rows if r["team"] == 1)
    assert t1["xgf"] == 1.5
    t2 = [r for r in rows if r["team"] == 2]
    # team 2's 2.00 GW xG split by goals + 0.5: 1.5 and 2.5 -> 0.75 and 1.25
    assert [r["xgf"] for r in t2] == [0.75, 1.25] and all(r["xg_estimated"] for r in t2)
    assert sum(r["xgf"] for r in t2) == pytest.approx(2.0)
    assert t1["xga"] == 0.75


def test_unplayed_matches_ignored():
    fixtures = [fx(1, 1, 1, 2, 2, 0), {**fx(2, 2, 2, 1, None, None), "finished": False}]
    assert len(team_matches(fixtures, {}, [])) == 2


def test_form():
    rows = [{"result": r, "gf": g, "ga": a, "xgf": 1.0, "xga": 0.5}
            for r, g, a in [("L", 0, 1), ("W", 2, 0), ("D", 1, 1), ("W", 3, 1)]]
    f = form(rows, 3)
    assert f["results"] == "WDW" and f["ppg"] == pytest.approx(7 / 3, abs=0.01) and f["gf"] == 2.0
    assert form([], 5) == {"matches": 0}
