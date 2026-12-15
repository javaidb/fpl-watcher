"""Elite managers: settings, fetching (Free Hit), and the second opinion on my plan."""
import pytest

from fpl_watcher import digest
from fpl_watcher.compile import build_snapshot, gather_elite
from fpl_watcher.config import ConfigError, EliteManager, EliteSettings, SuggestSettings, parse_elites
from fpl_watcher.elites import net_moves
from fpl_watcher.report import render
from fpl_watcher.suggest import suggest

from .test_suggest import PROFILE, legal_squad


def test_parse_elites():
    s = parse_elites({"recent_gws": 2, "managers": [{"id": "53517", "name": "Ben"}, 252]})
    assert s.recent_gws == 2 and [(m.id, m.name) for m in s.managers] == [(53517, "Ben"), (252, "252")]
    with pytest.raises(ConfigError):
        parse_elites({"managers": [{"id": "x"}]})
    with pytest.raises(ConfigError):
        parse_elites({"recent_gws": 0})
    with pytest.raises(ConfigError):
        parse_elites({"nope": 1})


def test_net_moves():
    t = [{"element_in": 1, "element_out": 2, "event": 3}, {"element_in": 4, "element_out": 1, "event": 4},
         {"element_in": 5, "element_out": 6, "event": 1}]
    assert net_moves(t, {3, 4}) == ({4}, {2})              # 1 in and out again: cancels; GW1 outside


class Client:
    def __init__(self, fh_week=None):
        self.fh_week, self.calls = fh_week, []

    def history(self, mid): return {"current": [{"event": g} for g in (1, 2, 3, 4)], "chips": []}
    def transfers(self, mid): return [{"element_in": 9, "element_out": 1, "event": 4}]

    def picks(self, mid, gw):
        self.calls.append(gw)
        return {"active_chip": "freehit" if gw == self.fh_week else None,
                "picks": [{"element": gw * 100 + i, "is_captain": i == 1} for i in range(1, 16)]}


def test_gather_elite_free_hit():
    e = gather_elite(Client(), EliteManager(7, "Ace"), target=5)
    assert e["picks_gw"] == 4 and e["squad_gw"] == 4 and e["squad"] is e["picks"]
    e = gather_elite(Client(fh_week=4), EliteManager(7, "Ace"), target=5)
    assert e["picks_gw"] == 4 and e["squad_gw"] == 3       # captain from the Free Hit week, squad from before


def elite(name, owns, captain, transfers=(), chips=()):
    picks = {"active_chip": None, "entry_history": {"points": 50},
             "picks": [{"element": p, "is_captain": p == captain, "is_vice_captain": False} for p in owns]}
    return {"name": name, "history": {"current": [{"event": 4, "total_points": 300, "overall_rank": 1000}],
                                      "chips": list(chips)},
            "picks": picks, "picks_gw": 4, "squad": picks, "squad_gw": 4, "transfers": list(transfers)}


@pytest.fixture
def world(raw):
    legal_squad(raw)
    # my squad is players 1-15; 16 is a MID I don't have
    raw["elites"] = {
        1: elite("A", list(range(2, 16)) + [16], captain=2, transfers=[{"element_in": 16, "element_out": 1, "event": 4}]),
        2: elite("B", list(range(2, 16)) + [16], captain=2, transfers=[{"element_in": 16, "element_out": 1, "event": 3}]),
        3: elite("C", list(range(1, 16)), captain=5,
                 transfers=[{"element_in": 17, "element_out": 18, "event": 4}], chips=[{"name": "freehit", "event": 4}]),
    }
    return raw


def test_elites_in_suggestions(world):
    snap = build_snapshot(world, PROFILE, horizon=3)
    es = EliteSettings(managers=[], min_owners=2, min_net_buys=2)
    sg = suggest(world, snap, SuggestSettings(), elites=es)
    e = sg["elites"]
    assert e["count"] == 3 and e["window"] == [2, 4]
    assert e["captaincy"][0] == {"name": "Player2", "count": 2}
    # C's GW4 transfers were a Free Hit: not activity
    assert {x["name"]: x["count"] for x in e["activity"]["bought"]} == {"Player16": 2}
    assert {x["name"]: x["count"] for x in e["activity"]["sold"]} == {"Player1": 2}
    squad = {x["name"]: x for x in e["validation"]["squad"]}
    assert squad["Player1"]["owners"] == 1 and squad["Player1"]["sold"] == 2   # they're selling him
    assert [x["name"] for x in e["suggestions"]] == ["Player16"]                 # owned and bought by 2
    sug = e["suggestions"][0]
    assert sug["owners"] == 2 and sug["bought"] == 2 and sug["position"] == "MID"
    assert sug["swap"]["out"] in squad and isinstance(sug["swap"]["gain"], float)
    snap["suggestions"] = sg
    assert "== ELITE MANAGERS (3; transfers GW2–4) ==" in render(snap)
    msgs = {m["key"]: m for m in digest.messages(snap)}
    assert msgs["elites"]["title"] == "FPL elites before GW5"
    assert "Elites own: C " in msgs["gameweek"]["message"]


def test_no_elites(raw):
    legal_squad(raw)
    snap = build_snapshot(raw, PROFILE, horizon=3)
    sg = suggest(raw, snap, SuggestSettings())
    assert sg["elites"] is None
    snap["suggestions"] = sg
    assert [m["key"] for m in digest.messages(snap)] == ["gameweek", "leagues"]
