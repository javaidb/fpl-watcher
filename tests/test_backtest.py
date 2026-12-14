import pytest

from fpl_watcher import backtest as bt
from fpl_watcher.config import SuggestSettings, TeamSettings

TYPES = [1, 1] + [2] * 5 + [3] * 5 + [4] * 3          # a legal 15: ids 1-15
TEAMS = [{"id": t, "name": f"Team {t}", "short_name": f"T{t}"} for t in range(1, 9)]


def element(pid, etype, team, cost=50):
    return {"id": pid, "web_name": f"P{pid}", "element_type": etype, "team": team, "now_cost": cost,
            "status": "a", "chance_of_playing_next_round": None, "can_select": True}


def stat(pid, mins, pts, xg="0.10", starts=1):
    return {"id": pid, "stats": {"minutes": mins, "starts": starts if mins else 0, "total_points": pts,
                                 "bonus": 0, "saves": 0, "expected_goals": xg, "expected_assists": "0.10",
                                 "expected_goals_conceded": "1.00"}}


def world(n_gws=5):
    elements = [element(i, t, 1 + (i % 8)) for i, t in enumerate(TYPES, 1)]
    elements += [element(100 + i, t, 1 + (i % 8)) for i, t in enumerate([2, 3, 4], 1)]   # spares to buy
    fixtures, fid = [], 1
    for g in range(1, n_gws + 3):
        for h, a in ((1, 2), (3, 4), (5, 6), (7, 8)):
            done = g <= n_gws
            fixtures.append({"id": fid, "event": g, "team_h": h if g % 2 else a, "team_a": a if g % 2 else h,
                             "team_h_difficulty": 3, "team_a_difficulty": 3, "kickoff_time": f"2026-08-{g:02d}T15:00:00Z",
                             "finished": done, "finished_provisional": done,
                             "team_h_score": 2 if done else None, "team_a_score": 1 if done else None})
            fid += 1
    # Player 5 scores 2 a week until GW3, then 10 a week; the spares score 8 a week throughout
    live = {}
    for g in range(1, n_gws + 1):
        els = [stat(e["id"], 90, (10 if g >= 3 else 2) if e["id"] == 5 else 8 if e["id"] > 100 else 3)
               for e in elements]
        live[g] = {"elements": els}
    boot = {"elements": elements, "teams": TEAMS, "events": [{"id": g} for g in range(1, n_gws + 3)],
            "element_types": [{"id": i, "singular_name_short": s} for i, s in enumerate(["GKP", "DEF", "MID", "FWD"], 1)]}
    picks = {g: {"active_chip": None, "entry_history": {"bank": 30},
                 "picks": [{"element": i, "position": i, "is_captain": i == 8, "is_vice_captain": i == 9}
                           for i in range(1, 16)]} for g in range(1, n_gws + 1)}
    history = {"current": [{"event": g, "event_transfers": 0, "event_transfers_cost": 0} for g in range(1, n_gws + 1)],
               "chips": []}
    return bt.Inputs(boot, fixtures, live, {"started_event": 1}, history, [], picks)


def test_fixtures_as_of_hides_the_future():
    inp = world()
    fx = bt.fixtures_as_of(inp.fixtures, 3)
    assert all(not f["finished"] and f["team_h_score"] is None for f in fx if f["event"] >= 3)
    assert all(f["finished"] for f in fx if f["event"] < 3)


def test_elements_as_of_uses_only_earlier_gameweeks():
    inp = world()
    p5 = {e["id"]: e for e in bt.elements_as_of(inp.bootstrap["elements"], inp.live, inp.fixtures, 3)}[5]
    assert p5["total_points"] == 4 and p5["minutes"] == 180 and p5["points_per_game"] == 2.0
    assert p5["form"] == 2.0                                  # 4 points over 2 team matches
    assert p5["expected_goals_per_90"] == pytest.approx(0.1)
    assert p5["chance_of_playing_next_round"] is None and p5["ep_next"] is None
    later = {e["id"]: e for e in bt.elements_as_of(inp.bootstrap["elements"], inp.live, inp.fixtures, 5)}[5]
    assert later["total_points"] == 24                        # 2 + 2 + 10 + 10


def test_accuracy_metrics():
    pred, actual = {1: 1.0, 2: 2.0, 3: 3.0}, {1: 1, 2: 2, 3: 6}
    a = bt.accuracy(pred, actual, [1, 2, 3], top=1, regulars={1: "DEF", 3: "FWD"})
    assert a["mae"] == 1.0 and a["bias"] == -1.0 and a["spearman"] == pytest.approx(1.0)
    assert a["top1_actual"] == 6
    assert a["by_position"] == {"DEF": {"n": 1, "bias": 0.0}, "FWD": {"n": 1, "bias": -3.0}}


def test_squad_going_into_after_free_hit():
    picks = {3: {"active_chip": None, "entry_history": {"bank": 5}, "picks": [{"element": 1}]},
             4: {"active_chip": "freehit", "entry_history": {"bank": 9}, "picks": [{"element": 2}]}}
    assert bt.squad_going_into(picks, 5) == ([1], 5)
    assert bt.squad_going_into(picks, 4) == ([1], 5)
    assert bt.squad_going_into({}, 2) == ([], None)


def test_price_at():
    summary = {"history": [{"round": 1, "value": 50}, {"round": 3, "value": 52}, {"round": 6, "value": 55}]}
    assert bt.price_at(summary, 4) == 52 and bt.price_at(summary, 6) == 55 and bt.price_at(summary, 1) == 50
    assert bt.price_at({"history": []}, 3) is None


def test_complete_gws():
    inp = world(n_gws=4)
    assert bt.complete_gws(inp.fixtures, inp.live) == [1, 2, 3, 4]


class Prices:
    def element_summary(self, pid, need_round=0):
        return {"history": [{"round": 1, "value": 50}]}


def test_replay_end_to_end():
    inp = world()
    result = bt.replay(inp, [3, 4, 5], SuggestSettings(), TeamSettings(), client=Prices())
    weeks = {w["gw"]: w for w in result["weeks"]}
    assert set(weeks[4]["accuracy"]) == set(bt.VARIANTS)
    # Player 5 jumped to 10 a week from GW3: by GW5 he's the clear captain pick and scores 10
    assert weeks[5]["captain"]["ours"] == "P5" and weeks[5]["captain"]["ours_pts"] == 10
    assert weeks[5]["captain"]["yours"] == "P8" and weeks[5]["captain"]["yours_pts"] == 3
    # The spares outscore the squad's 3-point players, so the advice buys them
    tr = weeks[3]["transfers"]
    assert tr["ours"]["moves"] and tr["yours"]["moves"] == [] and tr["yours"]["net"] == 0
    s = result["summary"]
    assert s["captain"]["weeks"] == 3 and s["transfers"]["weeks"] == 3
    assert "Backtest GW3–5" in bt.render(result)


def test_replay_without_transfers():
    result = bt.replay(world(), [3], SuggestSettings(), TeamSettings(), transfers=False)
    assert "transfers" not in result["weeks"][0] and "transfers" not in result["summary"]
