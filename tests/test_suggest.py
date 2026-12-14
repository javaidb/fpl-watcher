from fpl_watcher.compile import build_snapshot
from fpl_watcher.config import League, Profile, SuggestSettings
from fpl_watcher.report import render
from fpl_watcher.suggest import suggest

PROFILE = Profile(entry_id=111, leagues=[League(900)], rivals=[222])


def legal_squad(raw):
    """conftest's squad is 2 GK + 13 MID; make it a real 2-5-5-3."""
    types = {i: t for i, t in zip(range(1, 16), [1, 1] + [2] * 5 + [3] * 5 + [4] * 3)}
    for el in raw["bootstrap"]["elements"]:
        el["element_type"] = types.get(el["id"], el["element_type"])


def test_suggest_end_to_end(raw):
    legal_squad(raw)
    snap = build_snapshot(raw, PROFILE, horizon=3)
    sg = suggest(raw, snap, SuggestSettings())
    assert sg["verdict"] and sg["choice"] in {0, 1, 2, 3}
    lu = sg["lineup"]
    assert len(lu["starting"]) == 11 and len(lu["bench"]) == 4
    assert lu["captain"]["name"] in {p["name"] for p in lu["starting"]}
    # player 5 was bought for 5.0m and is now 5.5m: sells for 5.2m
    assert sg["selling_prices"]["Player5"] == 5.2
    # owned since the start: start price 5.3m, now 5.5m -> 5.4m
    assert sg["selling_prices"]["Player1"] == 5.4
    # rival 222 owns 1-13, 19, 20; the captain note says whether they own the captain
    cap_note = next(n for n in sg["rival_notes"] if n["role"] == "captain")
    owns = lu["captain"]["id"] in set(range(1, 14)) | {19, 20}
    assert cap_note["owned_by" if owns else "not_owned_by"] == ["Leader"]
    snap["suggestions"] = sg
    text = render(snap)
    assert "== SUGGESTIONS ==" in text and "Captain" in text
    assert "Team form" in text and "Best runs to attack" in text
    assert len(snap["teams"]) == 4 and snap["team_model"]["matches"] == 4
    fx5 = snap["squad"][0]["fixtures"]["5"][0]
    assert 0 < fx5["win"] < 1 and 0 < fx5["cs"] < 1


def test_suggest_without_squad(raw):
    raw["picks"] = None
    snap = build_snapshot(raw, PROFILE, horizon=3)
    assert suggest(raw, snap, SuggestSettings()) == {"skipped": "no squad yet (first deadline not passed)"}
