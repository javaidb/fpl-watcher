"""The Pi side: phone messages, the outbox, and `run`'s schedule."""
import copy
import datetime as dt
import json

import pytest

from fpl_watcher import digest, runner
from fpl_watcher.cli import main
from fpl_watcher.compile import build_snapshot
from fpl_watcher.config import Config, League, Profile, SuggestSettings
from fpl_watcher.outbox import Outbox
from fpl_watcher.suggest import suggest

from .test_suggest import legal_squad

PROFILE = Profile(entry_id=111, leagues=[League(900)], rivals=[222])
UTC = dt.timezone.utc
DEADLINE = dt.datetime(2026, 12, 15, 11, tzinfo=UTC)          # conftest's GW5


@pytest.fixture
def snap(raw):
    legal_squad(raw)
    s = build_snapshot(raw, PROFILE, horizon=3)
    s["suggestions"] = suggest(raw, s, SuggestSettings())
    return s


# ---- digest --------------------------------------------------------------------------------------

def test_messages(snap):
    msgs = digest.messages(snap)
    assert [m["key"] for m in msgs] == ["gameweek", "leagues"]
    gw, lg = msgs
    assert gw["title"].startswith("FPL GW5 · deadline")
    assert "Transfers:" in gw["message"] and "Captain " in gw["message"] and "Bench:" in gw["message"]
    assert "⚠ Player3 doubtful 50%: Knock" in gw["message"] or "Player3" in json.dumps(
        snap["suggestions"]["options"])                     # flagged, unless sold in the advice
    assert "Mates: 2nd (↑1), 20 off the top" in lg["message"]
    assert "Leader: 20 pts ahead of you" in lg["message"]
    assert all(len(m["message"].encode()) <= 3800 for m in msgs)


def test_messages_without_suggestions(snap):
    snap["suggestions"] = {"skipped": "no squad yet"}
    assert "No suggestions: no squad yet" in digest.gameweek_message(snap)["message"]


def test_fit_cuts_at_a_line():
    text = "\n".join(f"line {i} ·" for i in range(500))
    cut = digest.fit(text, 300)
    assert len(cut.encode()) <= 300 and cut.endswith("\n…") and cut.split("\n")[-2].startswith("line")
    assert digest.fit("short", 300) == "short"


def test_changes(snap):
    before = digest.advice(snap)
    assert digest.changes(before, snap) is None
    later = copy.deepcopy(snap)
    lu = later["suggestions"]["lineup"]
    lu["captain"], lu["vice"] = lu["vice"], lu["captain"]
    later["flags"]["unavailable"].append({"name": "Player9", "status": "injured", "chance_next": 0,
                                          "news": "Hamstring", "starting": True})
    msg = digest.changes(before, later)
    assert msg["priority"] == 4 and msg["title"] == "FPL GW5: advice changed"
    assert f"Captain now {lu['captain']['name']} (was {lu['vice']['name']})" in msg["message"]
    assert "⚠ Player9 injured 0% (new): Hamstring" in msg["message"]
    # and back: the flag clears
    assert "✓ Player9 now fit" in digest.changes(digest.advice(later), snap)["message"]


# ---- outbox --------------------------------------------------------------------------------------

def test_outbox_send_retry_drop(tmp_path):
    box = Outbox(tmp_path / "outbox.json", max_attempts=2, max_age_hours=48)
    t0 = dt.datetime(2026, 12, 14, 11, tzinfo=UTC)
    msg = {"key": "gameweek", "title": "t", "message": "m", "priority": 3, "tags": ["soccer"]}
    a, b = box.add([msg, msg], gw=5, kind="preview", now=t0)
    assert [m["id"] for m in box.pending(now=t0)] == [a, b]
    assert box.ack(a, now=t0)["state"] == "sent"
    assert box.ack(a, now=t0)["state"] == "sent"            # a repeat ack changes nothing
    assert box.ack(b, ok=False, error="timeout", now=t0)["state"] == "pending"
    assert box.ack(b, ok=False, error="timeout", now=t0)["state"] == "dropped"
    assert box.pending(now=t0) == []
    with pytest.raises(KeyError):
        box.ack(99)


def test_outbox_expires_and_prunes(tmp_path):
    box = Outbox(tmp_path / "outbox.json", max_age_hours=48)
    t0 = dt.datetime(2026, 12, 1, tzinfo=UTC)
    (mid,) = box.add([{"key": "k", "title": "t", "message": "m", "priority": 3, "tags": []}], 5, "preview", t0)
    assert box.pending(now=t0 + dt.timedelta(hours=49)) == []
    assert box.all()[0]["state"] == "dropped"
    box.pending(now=t0 + dt.timedelta(days=11))             # closed over a week ago: gone
    assert box.all() == []


# ---- run -----------------------------------------------------------------------------------------

class Boot:
    def __init__(self, raw): self.raw = raw
    def bootstrap(self, refresh=False): return self.raw["bootstrap"]


@pytest.fixture
def world(raw, snap, tmp_path, monkeypatch):
    cfg = Config(data_dir=tmp_path)
    compiled = []

    def fake_compile(cfg_, profile, client, gw=None, refresh=False, with_suggestions=True):
        compiled.append(refresh)
        return copy.deepcopy(world.next_snap)

    class W:
        pass
    world = W()
    world.cfg, world.client, world.compiled, world.next_snap = cfg, Boot(raw), compiled, snap
    world.run = lambda hours_before: runner.run(cfg, PROFILE, world.client,
                                                now=DEADLINE - dt.timedelta(hours=hours_before))
    monkeypatch.setattr(runner, "compile_snapshot", fake_compile)
    return world


def test_run_schedule(world, snap):
    r = world.run(30)
    assert r.action == "waiting" and r.gameweek == 5 and r.next_check == "2026-12-14T11:00:00+00:00"
    assert world.compiled == []

    r = world.run(20)
    assert r.action == "preview" and r.queued == [1, 2] and world.compiled == [True]
    assert (world.cfg.snapshot_dir / "gw05.json").is_file()
    assert world.run(19).action == "waiting"                # no repeat

    r = world.run(1.5)
    assert r.action == "unchanged" and r.queued == []
    assert world.run(1).action == "done"
    assert len(world.compiled) == 2
    assert [m["kind"] for m in runner.outbox(world.cfg).pending()] == ["preview", "preview"]


def test_run_final_alert_when_advice_moves(world, snap):
    world.run(20)
    moved = copy.deepcopy(snap)
    lu = moved["suggestions"]["lineup"]
    lu["captain"], lu["vice"] = lu["vice"], lu["captain"]
    world.next_snap = moved
    r = world.run(1.5)
    assert r.action == "final" and r.queued == [3]
    last = runner.outbox(world.cfg).pending()[-1]
    assert last["kind"] == "final" and "Captain now" in last["message"]


def test_run_late_start_sends_summary_once(world):
    r = world.run(1)                                         # Pi was off through the 24 h window
    assert r.action == "preview" and r.next_check is None
    assert world.run(0.5).action == "done"


def test_run_new_gameweek_resets(world, raw):
    world.run(20)
    for e in raw["bootstrap"]["events"]:
        e["is_next"] = e["id"] == 6
    raw["bootstrap"]["events"][5]["deadline_time"] = "2026-12-22T11:00:00Z"
    r = runner.run(world.cfg, PROFILE, world.client, now=dt.datetime(2026, 12, 21, 12, tzinfo=UTC))
    assert r.action == "preview" and r.gameweek == 6


def test_run_off_season(world, raw):
    for e in raw["bootstrap"]["events"]:
        e["is_next"] = False
    assert world.run(20).action == "off-season"


# ---- cli -----------------------------------------------------------------------------------------

def test_cli_pending_and_ack(tmp_path, capsys):
    (tmp_path / "c.yaml").write_text(f"paths: {{data_dir: '{tmp_path.as_posix()}/d'}}\n", encoding="utf-8")
    cfg_args = ["-c", str(tmp_path / "c.yaml")]
    box = Outbox(tmp_path / "d" / "state" / "outbox.json")
    box.add([{"key": "k", "title": "FPL GW5 · x", "message": "m", "priority": 3, "tags": ["soccer"]}], 5, "preview")
    assert main(cfg_args + ["pending", "--json"]) == 0
    got = json.loads(capsys.readouterr().out)["messages"]
    assert [(m["id"], m["title"]) for m in got] == [(1, "FPL GW5 · x")]
    assert main(cfg_args + ["ack", "1", "--failed", "boom"]) == 0 and "1 pending" in capsys.readouterr().out
    assert main(cfg_args + ["ack", "1"]) == 0 and "1 sent" in capsys.readouterr().out
    assert main(cfg_args + ["ack", "7"]) == 1
    assert main(cfg_args + ["status"]) == 0 and "1 sent" in capsys.readouterr().out
