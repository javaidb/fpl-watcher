from fpl_watcher.config import SuggestSettings
from fpl_watcher.transfers import Search, advise, purchase_prices, selling_price

S = SuggestSettings(decay=1.0, bench_weight=0.0)
GWS = [1]


def world(extra=(), squad_pts=None):
    """A 15-man squad (ids 1-15) on teams 1-8, with every player worth 4 points at 5.0m;
    `extra` adds candidates: (id, type, team, cost, pts, chance)."""
    types = [1, 1] + [2] * 5 + [3] * 5 + [4] * 3
    elements, proj = {}, {}
    for i, t in enumerate(types, 1):
        pts = (squad_pts or {}).get(i, 4.0)
        elements[i] = {"id": i, "element_type": t, "team": 1 + i % 8, "now_cost": 50,
                       "chance_of_playing_next_round": None, "status": "a"}
        proj[i] = {"by_gw": {1: pts}, "horizon_value": pts}
    for pid, t, team, cost, pts, chance in extra:
        elements[pid] = {"id": pid, "element_type": t, "team": team, "now_cost": cost,
                         "chance_of_playing_next_round": chance, "status": "a"}
        proj[pid] = {"by_gw": {1: pts}, "horizon_value": pts}
    return list(range(1, 16)), elements, proj


def run(squad, elements, proj, bank, ft, s=S):
    search = Search(squad, bank, {}, elements, proj, GWS, s)
    return search, advise(search, ft)


def test_selling_price():
    assert selling_price(50, 55) == 52
    assert selling_price(50, 51) == 50
    assert selling_price(50, 47) == 47
    assert selling_price(50, 50) == 50


def test_purchase_prices():
    elements = {1: {"now_cost": 60, "cost_change_start": 5}, 2: {"now_cost": 70, "cost_change_start": 0},
                3: {"now_cost": 45, "cost_change_start": -5}}
    transfers = [{"element_in": 2, "element_in_cost": 65, "event": 3, "time": "a"},
                 {"element_in": 2, "element_in_cost": 68, "event": 7, "time": "b"},
                 {"element_in": 3, "element_in_cost": 40, "event": 9, "time": "c"}]    # free hit week
    assert purchase_prices([1, 2, 3], elements, transfers, {9}) == {1: 55, 2: 68, 3: 50}


def test_injured_starter_replaced():
    squad, el, proj = world(extra=[(100, 2, 8, 50, 6.0, None)], squad_pts={3: 0.0})
    _, adv = run(squad, el, proj, bank=0, ft=1)
    assert adv["choice"] == 1
    (move,) = adv["options"][1].moves
    assert (move.out, move.into) == (3, 100)


def test_budget_respected():
    squad, el, proj = world(extra=[(100, 2, 8, 80, 9.0, None)])
    _, adv = run(squad, el, proj, bank=20, ft=1)          # needs 30 more than a 5.0m sale
    assert adv["choice"] == 0 and 1 not in adv["options"]


def test_three_per_club():
    # team 2 already has players 1, 9 (1 % 8 + 1 = 2, 9 % 8 + 1 = 2): add a third, then try a fourth
    squad, el, proj = world()
    el[2]["team"] = 2                                     # 1, 2, 9 now on team 2
    el[100] = {"id": 100, "element_type": 3, "team": 2, "now_cost": 50, "chance_of_playing_next_round": None,
               "status": "a"}
    proj[100] = {"by_gw": {1: 9.0}, "horizon_value": 9.0}
    search, adv = run(squad, el, proj, bank=0, ft=1)
    (move,) = adv["options"][1].moves
    assert move.into == 100 and el[move.out]["team"] == 2     # only by selling a team-2 player


def test_low_chance_not_bought():
    squad, el, proj = world(extra=[(100, 2, 8, 50, 9.0, 25)])
    search, _ = run(squad, el, proj, bank=0, ft=1)
    assert 100 not in search.candidates.get("DEF", [])


def test_roll_when_gain_small():
    squad, el, proj = world(extra=[(100, 3, 8, 50, 4.5, None)])
    _, adv = run(squad, el, proj, bank=0, ft=1)
    assert adv["choice"] == 0 and adv["options"][0].next_ft == 2


def test_hit_only_when_worth_it():
    big = [(100, 3, 8, 50, 13.0, None), (101, 4, 7, 50, 13.0, None)]    # 2nd adds +9: +5 after the hit
    _, adv = run(*world(extra=big), bank=0, ft=1)
    assert adv["choice"] == 2 and adv["options"][2].hit == 4

    mid = [(100, 3, 8, 50, 10.0, None), (101, 4, 7, 50, 10.0, None)]    # 2nd adds +6: +2, short of the +4 bar
    _, adv = run(*world(extra=mid), bank=0, ft=1)
    assert adv["choice"] == 1

    small = [(100, 3, 8, 50, 7.0, None), (101, 4, 7, 50, 7.0, None)]
    _, adv = run(*world(extra=small), bank=0, ft=1)
    assert adv["choice"] == 1


def test_five_free_transfers_use_them():
    squad, el, proj = world(extra=[(100, 3, 8, 50, 4.5, None)])
    _, adv = run(squad, el, proj, bank=0, ft=5)
    assert adv["choice"] == 1                                 # rolling would waste one


def test_greedy_third_transfer():
    extra = [(100, 2, 8, 50, 9.0, None), (101, 3, 7, 50, 9.0, None), (102, 4, 6, 50, 9.0, None)]
    _, adv = run(*world(extra=extra), bank=0, ft=3)
    assert adv["choice"] == 3
    assert {m.into for m in adv["options"][3].moves} == {100, 101, 102}
