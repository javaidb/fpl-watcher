from pathlib import Path

import pytest

from fpl_watcher.config import ConfigError, Config, load_config, load_profile, parse_profile


def test_parse_profile_minimal():
    p = parse_profile({"entry_id": "123"})
    assert p.entry_id == 123 and p.leagues == [] and p.rivals == []


def test_parse_profile_full():
    p = parse_profile({"entry_id": 1, "leagues": [{"id": 5, "label": "Work"}, 6], "rivals": ["7"]})
    assert [(lg.id, lg.label) for lg in p.leagues] == [(5, "Work"), (6, None)]
    assert p.rivals == [7]


@pytest.mark.parametrize("raw", [{}, {"entry_id": "abc"}, {"entry_id": 1, "rivals": ["x"]}, None])
def test_parse_profile_bad(raw):
    with pytest.raises(ConfigError):
        parse_profile(raw)


def test_load_profile_missing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FPL_WATCHER_PROFILE", raising=False)
    # Only the relative default: the real /etc/fpl-watcher/me.yaml exists on the Pi
    monkeypatch.setattr("fpl_watcher.config.DEFAULT_PROFILE_PATHS", ["me.yaml"])
    with pytest.raises(ConfigError, match="me.example.yaml"):
        load_profile(Config())


def test_load_config_and_profile_paths(tmp_path, monkeypatch):
    monkeypatch.delenv("FPL_WATCHER_PROFILE", raising=False)
    (tmp_path / "config.yaml").write_text(
        "paths: {data_dir: d, profile: secret/me.yaml}\ncompile: {horizon_gws: 3}\n", encoding="utf-8")
    (tmp_path / "secret").mkdir()
    (tmp_path / "secret" / "me.yaml").write_text("entry_id: 42\n", encoding="utf-8")
    cfg = load_config(str(tmp_path / "config.yaml"))
    assert cfg.horizon_gws == 3 and cfg.snapshot_dir == tmp_path / "d" / "snapshots"
    assert load_profile(cfg).entry_id == 42


def test_load_config_missing_explicit(tmp_path):
    with pytest.raises(ConfigError):
        load_config(str(tmp_path / "nope.yaml"))


def test_suggest_settings(tmp_path):
    (tmp_path / "c.yaml").write_text("suggest: {max_transfers: 2, fdr_multipliers: {5: 0.5}}\n", encoding="utf-8")
    s = load_config(str(tmp_path / "c.yaml")).suggest
    assert s.max_transfers == 2 and s.fdr_multipliers[5] == 0.5 and s.fdr_multipliers[1] == 1.25
    (tmp_path / "bad.yaml").write_text("suggest: {nope: 1}\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="suggest.nope"):
        load_config(str(tmp_path / "bad.yaml"))


def test_example_config_loads():
    cfg = load_config(str(Path(__file__).resolve().parents[1] / "config.example.yaml"))
    assert cfg.suggest.max_transfers == 3 and cfg.horizon_gws == 5
