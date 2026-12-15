"""Gameweek numbers restart every season: permanent caches and snapshots are kept per season."""
import json

from fpl_watcher import runner
from fpl_watcher.api import FplClient, season_of
from fpl_watcher.config import Config


def boot(year):
    return {"events": [{"id": g, "deadline_time": f"{year}-08-{10 + g}T17:30:00Z"} for g in (1, 2)]}


class Session:
    def __init__(self, payload):
        self.headers, self.payload, self.urls = {}, payload, []

    def get(self, url, timeout):
        self.urls.append(url)
        payload = self.payload

        class R:
            status_code = 200
            headers = {}
            def json(self): return payload
        return R()


def client(tmp_path, year, payload=None):
    (tmp_path / "bootstrap-static.json").write_text(json.dumps(boot(year)), encoding="utf-8")
    return FplClient(cache_dir=tmp_path, max_rps=0, session=Session(payload or {"elements": []}))


def test_season_of():
    assert season_of(boot(2026)) == "2026-27"
    assert season_of(boot(2099)) == "2099-00"
    assert season_of({"events": []}) is None


def test_live_kept_per_season(tmp_path):
    c = client(tmp_path, 2026)
    c.event_live(1, final=True)
    assert (tmp_path / "seasons" / "2026-27" / "live" / "gw01.json").is_file()
    c.event_live(1, final=True)
    assert len(c.session.urls) == 1                      # final: from the cache

    nxt = client(tmp_path, 2027)                         # next August: GW1 is a different week
    nxt.event_live(1, final=True)
    assert len(nxt.session.urls) == 1
    assert (tmp_path / "seasons" / "2027-28" / "live" / "gw01.json").is_file()
    assert not (tmp_path / "seasons" / "2026-27").exists()


def test_flat_layout_removed(tmp_path):
    for d in ("live", "picks", "players"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "x.json").write_text("{}")
    c = client(tmp_path, 2026)
    c.past_picks(1, 3)
    assert not any((tmp_path / d).exists() for d in ("live", "picks", "players"))
    assert (tmp_path / "seasons" / "2026-27" / "picks" / "1-gw03.json").is_file()


def test_snapshots_of_earlier_seasons_archived(tmp_path):
    cfg = Config(data_dir=tmp_path)
    old = {"meta": {"gameweek": 38, "deadline": "2027-05-23T13:30:00Z"}}         # no meta.season: from the date
    same_name = {"meta": {"season": "2026-27", "gameweek": 1, "deadline": "2026-08-14T17:30:00Z"}}
    runner.save_snapshot(cfg, old)
    runner.save_snapshot(cfg, same_name)
    assert runner.latest_snapshot(cfg)["meta"]["gameweek"] == 38
    new = {"meta": {"season": "2027-28", "gameweek": 1, "deadline": "2027-08-13T17:30:00Z"}}
    runner.save_snapshot(cfg, new)
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*.json")) == [
        "snapshots/2026-27/gw01.json", "snapshots/2026-27/gw38.json", "snapshots/gw01.json"]
    assert runner.latest_snapshot(cfg)["meta"]["season"] == "2027-28"
