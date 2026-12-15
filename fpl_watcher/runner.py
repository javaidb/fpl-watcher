"""`fpl-watcher run`: the hourly timer's job. Decides from the next deadline whether to act.

  more than preview_hours before the deadline   nothing (a cached bootstrap read, no compile)
  inside preview_hours, no summary yet          compile, save, queue the gameweek + leagues messages
  inside final_hours, not rechecked yet         compile again; queue an alert only if the advice moved
                                                (injury news, a price change, a new captain)
If the Pi was off for the preview window and the first run is already inside final_hours, the
summary goes out and counts as the recheck too. The state (data/state/schedule.json) remembers
what was done for which gameweek, so a rerun never repeats a message.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

from . import digest
from .api import FplClient
from .compile import CompileError, build_snapshot, gather, target_gameweek
from .config import Config, Profile
from .outbox import Outbox, locked, read_json, write_json
from .suggest import suggest
from .teams import build_model

log = logging.getLogger(__name__)


def make_client(cfg: Config) -> FplClient:
    return FplClient(cfg.api_base_url, max_rps=cfg.max_requests_per_second, timeout=cfg.api_timeout,
                     cache_dir=cfg.cache_dir, cache_minutes=cfg.cache_minutes)


def compile_snapshot(cfg: Config, profile: Profile, client: FplClient, gw: int | None = None,
                     refresh: bool = False, with_suggestions: bool = True) -> dict:
    raw = gather(client, profile, gw=gw, refresh=refresh, elites=cfg.elites.managers if with_suggestions else ())
    model, rows = build_model(raw, cfg.teams)
    snap = build_snapshot(raw, profile, horizon=cfg.horizon_gws, top_n=cfg.league_top_n, team_model=(model, rows))
    if with_suggestions:
        snap["suggestions"] = suggest(raw, snap, cfg.suggest, model, elites=cfg.elites)
    log.info("GW%s compiled with %d requests", snap["meta"]["gameweek"], client.requests_made)
    return snap


def snapshot_path(cfg: Config, gw: int) -> Path:
    return cfg.snapshot_dir / f"gw{gw:02d}.json"


def snapshot_season(snap: dict) -> str | None:
    """meta.season; older snapshots have none, so it comes from the deadline (seasons start in August)."""
    meta = snap.get("meta") or {}
    if meta.get("season"):
        return meta["season"]
    try:
        d = dt.datetime.fromisoformat(meta["deadline"].replace("Z", "+00:00"))
    except (KeyError, TypeError, AttributeError, ValueError):
        return None
    year = d.year if d.month >= 7 else d.year - 1
    return f"{year}-{(year + 1) % 100:02d}"


def archive_other_seasons(cfg: Config, season: str | None) -> list[Path]:
    """Move snapshots of earlier seasons into snapshots/<season>/, so gw01.json of a new season
    doesn't overwrite last season's and `show`/`digest` never take last season's gw38 for the latest."""
    moved = []
    if not season:
        return moved
    for path in sorted(cfg.snapshot_dir.glob("gw*.json")):
        try:
            other = snapshot_season(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
        if other and other != season:
            dest = cfg.snapshot_dir / other / path.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(path, dest)
            moved.append(dest)
    if moved:
        log.info("archived %d snapshot(s) of earlier seasons", len(moved))
    return moved


def save_snapshot(cfg: Config, snap: dict) -> Path:
    archive_other_seasons(cfg, snapshot_season(snap))
    path = snapshot_path(cfg, snap["meta"]["gameweek"])
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, snap)
    return path


def latest_snapshot(cfg: Config) -> dict | None:
    saved = sorted(cfg.snapshot_dir.glob("gw*.json"))
    return json.loads(saved[-1].read_text(encoding="utf-8")) if saved else None


def outbox(cfg: Config) -> Outbox:
    return Outbox(cfg.state_dir / "outbox.json", cfg.notify.max_attempts, cfg.notify.max_age_hours)


def _deadline(event: dict) -> dt.datetime:
    return dt.datetime.fromisoformat(event["deadline_time"].replace("Z", "+00:00"))


@dataclass
class Result:
    action: str                 # waiting | preview | final | unchanged | done | off-season
    gameweek: int | None = None
    deadline: str | None = None
    queued: list[int] | None = None
    next_check: str | None = None

    def line(self) -> str:
        gw = f"GW{self.gameweek} " if self.gameweek else ""
        extra = f", queued {self.queued}" if self.queued else ""
        nxt = f", next step at {self.next_check}" if self.next_check else ""
        return f"{gw}{self.action}{extra}{nxt}"


def run(cfg: Config, profile: Profile, client: FplClient, now: dt.datetime | None = None) -> Result:
    now = now or dt.datetime.now(dt.timezone.utc)
    s = cfg.notify
    events = client.bootstrap()["events"]
    try:
        event = target_gameweek(events)
    except CompileError:
        return Result("off-season")
    deadline = _deadline(event)
    if deadline <= now:                       # cached bootstrap from before the deadline
        events = client.bootstrap(refresh=True)["events"]
        try:
            event = target_gameweek(events)
        except CompileError:
            return Result("off-season")
        deadline = _deadline(event)
    gw = event["id"]
    preview_at = deadline - dt.timedelta(hours=s.preview_hours)
    final_at = deadline - dt.timedelta(hours=s.final_hours)
    result = lambda action, queued=None, nxt=None: Result(
        action, gw, deadline.isoformat(), queued, nxt.isoformat() if nxt else None)

    path = cfg.state_dir / "schedule.json"
    with locked(path):
        state = read_json(path, {})
        if state.get("gw") != gw:
            state = {"gw": gw}
        if now < preview_at:
            return result("waiting", nxt=preview_at)
        if "preview_at" not in state:
            snap = compile_snapshot(cfg, profile, client, refresh=True)
            save_snapshot(cfg, snap)
            ids = outbox(cfg).add(digest.messages(snap, s.max_chars), gw, "preview", now)
            state.update(preview_at=now.isoformat(timespec="seconds"), advice=digest.advice(snap))
            if now >= final_at:
                state["final_at"] = state["preview_at"]
            write_json(path, state)
            return result("preview", ids, None if now >= final_at else final_at)
        if "final_at" not in state:
            if now < final_at:
                return result("waiting", nxt=final_at)
            snap = compile_snapshot(cfg, profile, client, refresh=True)
            save_snapshot(cfg, snap)
            change = digest.changes(state.get("advice") or {}, snap, s.max_chars)
            ids = outbox(cfg).add([change], gw, "final", now) if change else []
            state.update(final_at=now.isoformat(timespec="seconds"), advice=digest.advice(snap))
            write_json(path, state)
            return result("final" if change else "unchanged", ids)
        return result("done")
