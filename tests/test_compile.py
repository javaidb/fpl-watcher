import pytest

from fpl_watcher.compile import (CompileError, build_snapshot, estimate_free_transfers, gather,
                                 league_ids, target_gameweek, team_fixtures)
from fpl_watcher.config import League, Profile
from fpl_watcher.report import render

from .conftest import TEAMS

PROFILE = Profile(entry_id=111, leagues=[League(900, "Mates league")], rivals=[222])


def test_target_gameweek(raw):
    events = raw["bootstrap"]["events"]
    assert target_gameweek(events)["id"] == 5
    assert target_gameweek(events, 7)["id"] == 7
    with pytest.raises(CompileError):
        target_gameweek(events, 40)
    with pytest.raises(CompileError):
        target_gameweek([{**e, "is_next": False} for e in events])


def test_team_fixtures_double_and_blank(raw):
    teams = {t["id"]: t for t in TEAMS}
    alp = team_fixtures(raw["fixtures"], 1, [5, 6, 7], teams)
    assert [(f["opponent"], f["home"], f["fdr"]) for f in alp[5]] == [("BRA", True, 2), ("CHA", False, 3)]
    assert alp[7] == [{"opponent": "DEL", "home": False, "fdr": 2, "kickoff": "2026-12-20T15:00:00Z"}]
    dele = team_fixtures(raw["fixtures"], 4, [5, 6, 7], teams)
    assert dele[5] == []                                  # blank
    assert dele[6][0]["fdr"] == 2 and dele[6][0]["home"] is False


@pytest.mark.parametrize("history,started,target,expected", [
    ({"current": [], "chips": []}, 1, 1, None),           # before the first deadline: unlimited
    ({"current": [], "chips": []}, 1, 2, 1),
    # rolled GW2 and GW3 (no transfers): 1 -> 2 -> 3 for GW4
    ({"current": [{"event": e, "event_transfers": 0} for e in (1, 2, 3)], "chips": []}, 1, 4, 3),
    # banking caps at 5
    ({"current": [{"event": e, "event_transfers": 0} for e in range(1, 12)], "chips": []}, 1, 12, 5),
    # a hit: 1 FT, made 3 -> next week back to 1
    ({"current": [{"event": 1, "event_transfers": 0}, {"event": 2, "event_transfers": 3}], "chips": []}, 1, 3, 1),
    # wildcard week neither uses nor adds: 2 for GW3, WC in GW3 -> still 2 for GW4
    ({"current": [{"event": e, "event_transfers": 0 if e < 3 else 9} for e in (1, 2, 3)],
      "chips": [{"name": "wildcard", "event": 3}]}, 1, 4, 2),
    # joined late in GW5: first deadline GW5, 1 FT for GW6
    ({"current": [{"event": 5, "event_transfers": 0}], "chips": []}, 5, 6, 1),
])
def test_free_transfer_estimate(history, started, target, expected):
    assert estimate_free_transfers(history, started, target) == expected


def test_league_ids_defaults_to_private_leagues(raw):
    assert league_ids(Profile(entry_id=111), raw["entry"]) == [900]
    assert league_ids(PROFILE, raw["entry"]) == [900]


def test_build_snapshot(raw):
    snap = build_snapshot(raw, PROFILE, horizon=3)
    assert snap["meta"]["gameweek"] == 5 and snap["meta"]["horizon"] == [5, 6, 7]

    m = snap["manager"]
    assert m["bank"] == 1.2 and m["squad_value"] == 100.5
    # GW2 +1 ->2, GW3 wildcard keeps 2, GW4 made 3 -> max(2-3,0)+1 = 1
    assert m["free_transfers"] == 1 and m["free_transfers_estimated"]
    assert [c["name"] for c in m["chips"]["available"]] == ["bboost"]   # first-half WC used in GW3
    assert m["last_gw_points"] == 70 and m["last_gw_transfer_cost"] == 4

    squad = snap["squad"]
    assert len(squad) == 15 and sum(p["starting"] for p in squad) == 11
    cap = next(p for p in squad if p["captain"])
    assert cap["id"] == 5 and cap["price"] == 5.5 and cap["ep_next"] == 4.0

    flags = snap["flags"]
    assert flags["unavailable"] == [{"name": "Player3", "status": "doubtful", "chance_next": 50,
                                     "news": "Knock", "starting": True}]
    # team 4 (DEL) blanks GW5: players with id % 4 == 3, plus Player3 (moved to DEL)
    assert "Player3" in flags["blank_next"] and "Player7" in flags["blank_next"]
    assert "Player4" in flags["double_next"]              # id 4 -> team 1 (ALP)
    assert flags["starting_xi_ep_next"] == 48.0           # 11 x 4.0 + captain 4.0
    assert flags["bench_ep_next"] == 16.0

    assert snap["teams_fdr"][0]["team"] in {"ALP", "DEL"}
    assert next(t for t in snap["teams_fdr"] if t["team"] == "DEL")["blanks"] == [5]

    (lg,) = snap["leagues"]
    assert lg["name"] == "Mates league" and lg["my_rank"] == 2 and lg["my_last_rank"] == 3
    assert lg["behind_leader"] == 20 and lg["above"]["gap"] == 20 and lg["below"]["gap"] == 5

    (rv,) = snap["rivals"]
    assert rv["points_gap"] == 20 and rv["captain"] == "Player1"
    assert rv["only_they_have"] == ["Player19", "Player20"] and rv["only_i_have"] == ["Player14", "Player15"]


def test_render_runs(raw):
    text = render(build_snapshot(raw, PROFILE, horizon=3))
    assert "GW5" in text and "My Team" in text and "Mates league: 2 (+1), 20 behind the leader" in text
    assert "doubtful 50%" in text


class FakeClient:
    def __init__(self, raw, fh_last=False):
        self.raw, self.fh_last, self.calls = raw, fh_last, []

    def bootstrap(self, refresh=False): return self.raw["bootstrap"]
    def fixtures(self, refresh=False): return self.raw["fixtures"]
    def entry(self, eid): return self.raw["entry"] if eid == 111 else self.raw["rivals"][eid]["entry"]
    def history(self, eid): return self.raw["history"]
    def league_standings(self, lid): return self.raw["leagues"][lid]
    def transfers(self, eid): return self.raw.get("my_transfers", [])
    def event_live(self, gw, final): return {"elements": []}

    def picks(self, eid, gw):
        self.calls.append((eid, gw))
        p = dict(self.raw["picks"])
        if self.fh_last and gw == 4:
            p["active_chip"] = "freehit"
        return p


def test_gather_uses_pre_free_hit_squad(raw):
    client = FakeClient(raw, fh_last=True)
    got = gather(client, Profile(entry_id=111), gw=5)
    assert got["picks_gw"] == 3 and (111, 3) in client.calls
    assert list(got["leagues"]) == [900]


def test_gather_before_first_deadline(raw):
    got = gather(FakeClient(raw), Profile(entry_id=111), gw=1)
    assert got["picks"] is None
    snap = build_snapshot(got, Profile(entry_id=111))
    assert snap["squad"] == [] and snap["manager"]["free_transfers"] is None
    render(snap)
