"""Messages waiting for the phone. fpl-watcher never talks to ntfy: dashpi-ops does.

`fpl-watcher run` adds messages here. dashpi-fpl (in dashpi-ops) asks for the pending ones with
`fpl-watcher pending --json`, sends each through `notify`, then reports back with
`fpl-watcher ack ID` (or `ack ID --failed "error"`). A failed message is offered again until it
has failed max_attempts times or is max_age_hours old; delivered and dropped ones are kept a week
for `fpl-watcher status`.

One JSON file, rewritten whole under a lock (the timer and a phone command can overlap).
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
from pathlib import Path

KEEP_DAYS = 7


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).isoformat(timespec="seconds")


def _parse(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s)


@contextlib.contextmanager
def locked(path: Path):
    """An exclusive lock on path.lock (POSIX; on Windows, for development, no lock)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "a") as f:
        try:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX)
        except ImportError:
            pass
        yield


def write_json(path: Path, data) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


class Outbox:
    def __init__(self, path: Path, max_attempts: int = 5, max_age_hours: float = 48.0):
        self.path = Path(path)
        self.max_attempts = max_attempts
        self.max_age = dt.timedelta(hours=max_age_hours)

    def _load(self) -> dict:
        return read_json(self.path, {"next_id": 1, "messages": []})

    def _expire(self, data: dict, now: dt.datetime) -> None:
        keep = []
        for m in data["messages"]:
            created = _parse(m["created"])
            if m["state"] == "pending" and now - created > self.max_age:
                m["state"], m["closed"] = "dropped", _iso(now)
                m["last_error"] = (m.get("last_error") or "") + " (too old)"
            if m["state"] != "pending" and now - _parse(m["closed"]) > dt.timedelta(days=KEEP_DAYS):
                continue
            keep.append(m)
        data["messages"] = keep

    def add(self, msgs: list[dict], gw: int, kind: str, now: dt.datetime | None = None) -> list[int]:
        now = now or _now()
        with locked(self.path):
            data = self._load()
            self._expire(data, now)
            ids = []
            for m in msgs:
                mid = data["next_id"]
                data["next_id"] += 1
                data["messages"].append({
                    "id": mid, "gw": gw, "kind": kind, "key": m["key"], "title": m["title"],
                    "message": m["message"], "priority": m["priority"], "tags": m["tags"],
                    "created": _iso(now), "state": "pending", "attempts": 0, "last_error": None,
                    "closed": None,
                    **{k: m[k] for k in ("image", "caption") if m.get(k)}})
                ids.append(mid)
            write_json(self.path, data)
        return ids

    def pending(self, limit: int = 10, now: dt.datetime | None = None) -> list[dict]:
        now = now or _now()
        with locked(self.path):
            data = self._load()
            self._expire(data, now)
            write_json(self.path, data)
        return [m for m in data["messages"] if m["state"] == "pending"][:limit]

    def ack(self, mid: int, ok: bool = True, error: str | None = None, now: dt.datetime | None = None) -> dict:
        now = now or _now()
        with locked(self.path):
            data = self._load()
            m = next((m for m in data["messages"] if m["id"] == mid), None)
            if m is None:
                raise KeyError(mid)
            if m["state"] == "pending":
                m["attempts"] += 1
                if ok:
                    m["state"], m["closed"] = "sent", _iso(now)
                else:
                    m["last_error"] = (error or "failed")[:300]
                    if m["attempts"] >= self.max_attempts:
                        m["state"], m["closed"] = "dropped", _iso(now)
            write_json(self.path, data)
        return m

    def all(self) -> list[dict]:
        return self._load()["messages"]
