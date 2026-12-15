import datetime as dt

from fpl_watcher.config import EliteSettings
from fpl_watcher.elite_history import analyse, manager_strategy, render, tally_as_of

ELEMENTS = {i: {"id": i, "web_name": f"P{i}", "element_type": 1 if i in (1, 2) else 3, "now_cost": 50,
                "cost_change_start": 0, "minutes": 900} for i in range(1, 30)}


def picks(ids, cap, chip=None, bank=5):
    return {"active_chip": chip, "entry_history": {"bank": bank},
            "picks": [{"element": e, "position": n, "is_captain": e == cap, "is_vice_captain": False}
                      for n, e in enumerate(ids, 1)]}


SQUAD = list(range(1, 16))


def record():
    """GW1-6. GW3: one transfer (4 -> 20); GW4: Free Hit; GW5: rolled; GW6: two (5 -> 21, 6 -> 22), one a -4."""
    current = [{"event": g, "total_points": 50 * g, "overall_rank": 1000, "bank": 5, "points_on_bench": 2,
                "event_transfers": t, "event_transfers_cost": c}
               for g, t, c in [(1, 0, 0), (2, 0, 0), (3, 1, 0), (4, 0, 0), (5, 0, 0), (6, 2, 4)]]
    transfers = [{"element_in": 20, "element_out": 4, "event": 3, "element_in_cost": 50, "time": "2026-08-27T18:00:00Z"},
                 {"element_in": 21, "element_out": 5, "event": 6, "element_in_cost": 50, "time": "2026-09-18T12:00:00Z"},
                 {"element_in": 22, "element_out": 6, "event": 6, "element_in_cost": 50, "time": "2026-09-18T12:00:00Z"},
                 {"element_in": 25, "element_out": 7, "event": 4, "element_in_cost": 50, "time": "2026-09-04T12:00:00Z"}]
    after3 = [20 if i == 4 else i for i in SQUAD]
    p = {1: picks(SQUAD, 8), 2: picks(SQUAD, 8), 3: picks(after3, 8),
         4: picks([25 if i == 7 else i for i in after3], 9, chip="freehit"), 5: picks(after3, 8)}
    return {"name": "A", "history": {"current": current, "chips": [{"name": "freehit", "event": 4}], "past": []},
            "transfers": transfers, "picks": p}


POINTS = {g: {i: 2 for i in range(1, 30)} for g in range(1, 9)}
for g in (3, 4, 5):
    POINTS[g][20] = 6                    # the GW3 buy: +4 a week over the 3 GWs = +12
DEADLINES = {g: dt.datetime(2026, 8, 15, 10, tzinfo=dt.timezone.utc) + dt.timedelta(weeks=g - 1) for g in range(1, 9)}


def test_tally_as_of_uses_squad_before_free_hit():
    t = tally_as_of({7: record()}, 5, EliteSettings(recent_gws=3), ELEMENTS)
    assert t.n == 1
    assert t.owners[20] == 1 and t.owners[25] == 0          # GW3 squad, not the Free Hit one
    assert t.bought[20] == 1 and t.bought[25] == 0          # Free Hit moves don't count
    assert t.captains[9] == 1                                # captain at GW4
    # before GW3's deadline the GW3 buy isn't known
    assert tally_as_of({7: record()}, 3, EliteSettings(), ELEMENTS).owners[20] == 0


def test_manager_strategy():
    m = manager_strategy(record(), POINTS, list(range(1, 9)), ELEMENTS, DEADLINES)
    assert m["weeks"] == 4                                  # GW2, 3, 5, 6 (GW1 first, GW4 Free Hit)
    assert m["transfers"] == 3 and m["rolled"] == 2 and m["hits"] == 4 and m["hit_weeks"] == 1
    assert m["ft_when_moving"] == 2.5                       # 2 FT at GW3, 3 at GW6
    assert m["outcome"]["transfers"] == 3 and m["outcome"]["net"] == 12 and m["outcome"]["after_hits"] == 8
    assert m["outcome"]["positive_share"] == 0.33
    assert m["timing"]["median_hours_before"] == 22.0       # 40 h, 22 h, 22 h (the Free Hit one left out)
    assert m["bank"]["median"] == 0.5 and m["captain"]["weeks"] == 5


def test_model_comparison():
    ranks = {3: {20: 2}, 6: {21: 9, 22: 1}}
    alts = {3: {3: [(60, 3), (50, 9)]}, 6: {3: [(50, 6)]}}      # GW3: the top pick cost more, so the 2nd
    m = manager_strategy(record(), POINTS, list(range(1, 9)), ELEMENTS, DEADLINES, ranks, alts)
    assert m["model"]["median_rank"] == 2 and m["model"]["top5_share"] == 0.67
    assert m["model"]["compared"] == 3 and m["model"]["vs_our_pick"] == round(((18 - 9) + 0 + 0) / 3, 2)


def test_analyse_and_render():
    a = analyse({7: record(), 8: record()}, record(), POINTS, list(range(1, 9)), ELEMENTS, DEADLINES)
    assert a["median"]["per_week"] == 0.75 and a["gameweeks"] == [1, 8]
    assert a["chips"] == [{"name": "freehit", "gw": 4, "count": 2}]
    text = render(a)
    assert "transfers a week" in text and "freehit GW4×2" in text and "you" in text
