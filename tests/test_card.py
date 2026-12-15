"""The gameweek picture, the per-transfer score behind its table, and how it travels with a message."""
import copy
import io
import json
from pathlib import Path

import pytest
from PIL import Image

from fpl_watcher import card, digest, runner
from fpl_watcher.config import Config, SuggestSettings
from fpl_watcher.outbox import Outbox
from fpl_watcher.transfers import MAX_FREE_TRANSFERS, Move, Search

from .test_notify import snap, world  # noqa: F401  (fixtures)


def size(png):
    img = Image.open(io.BytesIO(png))
    assert img.format == "PNG"
    return img.size


def test_steps_sum_to_the_score():
    el = lambda pid, team, cost: {"id": pid, "element_type": 3, "team": team, "now_cost": cost}
    elements = {p: el(p, p, 50) for p in range(1, 6)} | {9: el(9, 9, 60)}
    proj = {p: {"by_gw": {1: float(p)}, "horizon_value": float(p)} for p in elements}
    s = SuggestSettings()
    search = Search([1, 2, 3], 20, {}, elements, proj, [1], s, elite={9: 0.5})
    moves = [Move(1, 4), Move(2, 9)]
    for ft in (0, 1, 2, 5, None):
        steps = search.steps(moves, ft)
        assert [st["move"].into for st in steps] == [9, 4]          # the most valuable first
        squad, bank = search.apply(search.squad, search.bank, moves)
        gain = search.value(squad, bank) - search.value(search.squad)
        hit = ft_lost = 0.0
        if ft is not None:
            carried = lambda k: min(MAX_FREE_TRANSFERS, max(ft - k, 0) + 1)
            hit, ft_lost = s.hit_cost * max(0, 2 - ft), s.ft_value * (carried(0) - carried(2))
        assert sum(st["net"] for st in steps) == pytest.approx(gain - hit - ft_lost)


def test_snapshot_steps_match_the_option(snap):
    for o in snap["suggestions"]["options"]:
        assert len(o["steps"]) == o["transfers"]
        for k in ("points", "money", "elite"):
            assert sum(s[k] for s in o["steps"]) == pytest.approx(o[k], abs=0.1)


def test_render_every_choice(snap):
    for choice in range(len(snap["suggestions"]["options"]) + 1):     # 0: roll
        snap["suggestions"]["choice"] = choice
        w, h = size(card.render(snap))
        assert w == card.W and h > 1500


def test_render_awkward_data(snap):
    sg = snap["suggestions"]
    for o in sg["options"]:
        o.pop("steps")                                               # a snapshot from before the table
    sg["free_transfers"] = None
    lu = sg["lineup"]
    lu["starting"][3].update(name="Bartholomew-Featherstonehaugh ⚽", team="XYZ")
    lu["captain"] = lu["vice"] = None
    snap["flags"]["unavailable"] = [{"name": f"P{i}", "status": "injured", "chance_next": None,
                                     "news": "word " * 60, "starting": False} for i in range(15)]
    snap["manager"]["last_gw"] = None
    snap["manager"]["chips"]["available"] = []
    size(card.render(snap))


def test_no_advice_no_card(snap, tmp_path):
    snap["suggestions"] = {"skipped": "no squad yet"}
    assert card.render(snap) is None
    msgs = digest.messages(snap)
    assert runner.with_card(Config(data_dir=tmp_path), snap, msgs) == msgs


def test_clean():
    assert card.clean("Ødegaard Groß £5.2m") == "Ødegaard Groß £5.2m"
    assert card.clean("Goals ⚽") == "Goals "


def test_card_goes_with_the_gameweek_message(snap, tmp_path):
    cfg = Config(data_dir=tmp_path)
    msgs = runner.with_card(cfg, snap, digest.messages(snap))
    gw, leagues = msgs
    assert Path(gw["image"]).is_absolute() and size(Path(gw["image"]).read_bytes())
    assert gw["caption"].startswith(snap["suggestions"]["verdict"]) and "Captain" in gw["caption"]
    assert "Transfers:" in gw["message"]                              # the text stays, as a fallback
    assert "image" not in leagues
    box = Outbox(tmp_path / "outbox.json")
    box.add(msgs, 5, "preview")
    first, second = box.pending()
    assert first["image"] == gw["image"] and first["caption"] == gw["caption"] and "image" not in second


def test_failed_drawing_sends_text(snap, tmp_path, monkeypatch):
    monkeypatch.setattr(card, "render", lambda s: 1 / 0)
    msgs = digest.messages(snap)
    assert runner.with_card(Config(data_dir=tmp_path), snap, msgs) == msgs


def test_run_queues_cards_and_keeps_a_few(world, snap):
    old = world.cfg.card_dir
    old.mkdir(parents=True)
    for g in range(1, 5):
        (old / f"gw{g:02d}.png").write_bytes(b"x")
    world.run(20)
    assert len(list(old.glob("gw*.png"))) == runner.KEEP_CARDS and (old / "gw05.png").exists()
    moved = copy.deepcopy(snap)
    lu = moved["suggestions"]["lineup"]
    lu["captain"], lu["vice"] = lu["vice"], lu["captain"]
    world.next_snap = moved
    world.run(1.5)
    last = runner.outbox(world.cfg).pending()[-1]
    assert last["image"].endswith("gw05.png") and last["caption"] == last["message"]
    json.dumps(last)
