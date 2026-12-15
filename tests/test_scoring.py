"""How a transfer is scored: one keeper unless rotating pays, money in the bank, elite backing,
cheap and elite-backed candidates, and each transfer having to clear its own cost."""
from fpl_watcher.config import SuggestSettings
from fpl_watcher.lineup import keeper_plan, squad_value
from fpl_watcher.suggest import reason
from fpl_watcher.transfers import Search, advise

from .test_transfers import GWS, world

S = SuggestSettings(decay=1.0, bench_weight=0.0, money_value=0.0, elite_weight=0.0, ft_value=2.5,
                    min_transfer_gain=1.0)


def gk_proj(a, b):
    return {1: {"by_gw": dict(enumerate(a, 1))}, 2: {"by_gw": dict(enumerate(b, 1))}}


def test_keeper_plan_one_keeper_unless_rotation_pays():
    pos = {1: "GKP", 2: "GKP"}
    # B is better every week: no rotation, B starts throughout
    p = keeper_plan([1, 2], pos, gk_proj([4, 4, 4], [5, 5, 5]), [1, 2, 3], 1.0, 2.0)
    assert not p.rotating and set(p.by_gw.values()) == {2} and p.rotation_gain == 0
    # they alternate, but rotating only adds 1 (< 2): one keeper
    p = keeper_plan([1, 2], pos, gk_proj([5, 4, 5], [4.5, 5, 4]), [1, 2, 3], 1.0, 2.0)
    assert not p.rotating and len(set(p.by_gw.values())) == 1 and p.rotation_gain == 1.0
    # a genuine rotation (adds 4): alternate
    p = keeper_plan([1, 2], pos, gk_proj([6, 2, 6], [2, 6, 2]), [1, 2, 3], 1.0, 2.0)
    assert p.rotating and p.by_gw == {1: 1, 2: 2, 3: 1} and p.rotation_gain == 4   # 18 v 14
    # None: the old behaviour, the better keeper every week
    assert keeper_plan([1, 2], pos, gk_proj([5, 4, 5], [4.5, 5, 4]), [1, 2, 3], 1.0, None).rotating


def test_second_playing_keeper_not_worth_buying():
    """Squad keepers: 1 starts (4 pts), 2 is a non-playing £4.0m backup. A playing keeper (100,
    5 pts, £5.0m) should replace the starter, not the cheap backup: same points, more money left."""
    squad, el, proj = world(extra=[(100, 1, 8, 50, 5.0, None)], squad_pts={1: 4.0, 2: 0.0})
    el[2]["now_cost"] = 40
    s = SuggestSettings(**{**S.__dict__, "money_value": 0.4})
    search = Search(squad, 0, {}, el, proj, GWS, s)
    best = search.best_singles(squad, 0, top=1)[0]
    assert (best.moves[0].out, best.moves[0].into) == (1, 100)


def test_cheap_and_elite_backed_candidates():
    extra = [(100 + i, 3, 8, 90, 8.0 - i * 0.1, None) for i in range(20)]       # 20 strong, pricey MIDs
    extra += [(200, 3, 8, 42, 0.5, None), (201, 3, 8, 60, 1.0, None)]           # a cheap one, an elite pick
    squad, el, proj = world(extra=extra)
    s = SuggestSettings(**{**S.__dict__, "candidates_per_position": 5, "value_candidates": 0, "cheap_candidates": 1})
    plain = Search(squad, 0, {}, el, proj, GWS, s)
    assert 200 in plain.candidates["MID"] and 201 not in plain.candidates["MID"]
    backed = Search(squad, 0, {}, el, proj, GWS, s, elite={201: 1.0}, elite_backed={201})
    assert 201 in backed.candidates["MID"]


def test_elite_backing_moves_the_choice():
    # two equal buys; the elites own 101
    squad, el, proj = world(extra=[(100, 2, 8, 50, 6.0, None), (101, 2, 8, 50, 6.0, None)], squad_pts={3: 0.0})
    s = SuggestSettings(**{**S.__dict__, "elite_weight": 3.0})
    search = Search(squad, 0, {}, el, proj, GWS, s, elite={101: 0.8}, elite_backed={101})
    adv = advise(search, 1)
    o = adv["options"][adv["choice"]]
    assert [m.into for m in o.moves] == [101] and round(o.elite, 1) == 2.4


def test_each_transfer_must_clear_its_cost():
    # three upgrades: +6, +3 and +2.9 on a single GW; 3 FT
    extra = [(100, 2, 8, 50, 10.0, None), (101, 3, 8, 50, 7.0, None), (102, 4, 8, 50, 6.9, None)]
    squad, el, proj = world(extra=extra)
    search = Search(squad, 0, {}, el, proj, GWS, S)
    adv = advise(search, 3)
    # 1st: +6 v 2.5 kept -> yes; 2nd: +3 v 2.5 -> +0.5 net, below 1 -> stop at 1
    assert adv["choice"] == 1 and adv["eligible"] == {0, 1}
    why = reason(adv, S, adv["choice"])
    assert "another transfer adds +3.0 against the free transfer it uses, worth 2.5" in why and "+1" in why
    # with nothing to gain, roll and say so
    squad, el, proj = world()
    adv = advise(Search(squad, 0, {}, el, proj, GWS, S), 1)
    assert adv["choice"] == 0 and reason(adv, S, 0).startswith(("a first transfer", "no further"))


def test_money_counts_in_value():
    squad, el, proj = world()
    s = SuggestSettings(**{**S.__dict__, "money_value": 0.5})
    search = Search(squad, 20, {}, el, proj, GWS, s)
    pts, money, elite = search.parts(squad, 20)
    assert money == 1.0 and elite == 0 and pts == squad_value(squad, search.positions, proj, GWS, 1.0, 0.0, 2.0, s.keeper_bench_weight)


def test_captain_bonus_picks_elite_choice():
    from fpl_watcher.lineup import best_xi
    players = [(1, "GKP", 4.0)] + [(i, "DEF", 4.0) for i in range(2, 6)] + \
              [(i, "MID", 4.0) for i in range(6, 10)] + [(10, "FWD", 6.0), (11, "FWD", 5.5)]
    xi = best_xi(players)
    assert (xi.captain, xi.vice) == (10, 11)
    xi = best_xi(players, captain_bonus={11: 3.0})                 # all the elites captained 11
    assert (xi.captain, xi.vice) == (11, 10) and xi.points == round(sum(p[2] for p in players) + 5.5, 2)


def test_a_hit_must_clear_its_own_bar():
    big = [(100, 3, 8, 50, 10.0, None), (101, 4, 7, 50, 10.0, None)]   # 2nd adds +6: +2 after the hit
    squad, el, proj = world(extra=big)
    s = SuggestSettings(**{**S.__dict__, "min_hit_gain": 4.0})
    adv = advise(Search(squad, 0, {}, el, proj, GWS, s), 1)
    assert adv["choice"] == 1
    assert "a -4 hit" in reason(adv, s, 1) and "short of the +4 a hit must clear" in reason(adv, s, 1)
    s = SuggestSettings(**{**S.__dict__, "min_hit_gain": 1.0})
    assert advise(Search(squad, 0, {}, el, proj, GWS, s), 1)["choice"] == 2


def test_backup_keeper_weighted_apart():
    squad, el, proj = world()
    pos = {i: {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}[el[i]["element_type"]] for i in squad}
    # XI 11 x 4 + captain 4 = 48; bench: keeper 4, three outfielders 12
    assert squad_value(squad, pos, proj, GWS, 1.0, 0.5) == 48 + 0.5 * 16
    assert squad_value(squad, pos, proj, GWS, 1.0, 0.5, keeper_bench_weight=0.0) == 48 + 0.5 * 12
