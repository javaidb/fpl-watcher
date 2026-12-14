"""HTTP access to the public FPL API (fantasy.premierleague.com/api/).

- No login: only endpoints anyone can read.
- At most `max_rps` requests per second; 429 and 5xx retried with backoff.
- bootstrap-static and fixtures are cached on disk for `cache_minutes`: they are large and
  change slowly, and every command needs them.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import requests

from . import __version__

log = logging.getLogger(__name__)

RETRY_STATUS = {429, 500, 502, 503, 504}


class FplError(Exception):
    pass


class FplClient:
    def __init__(self, base_url: str = "https://fantasy.premierleague.com/api/", max_rps: float = 1.0,
                 timeout: float = 30.0, cache_dir: Path | None = None, cache_minutes: float = 30.0,
                 max_tries: int = 4, backoff_base: float = 2.0, session=None, sleep=time.sleep,
                 clock=time.monotonic):
        self.base_url = base_url.rstrip("/") + "/"
        self.min_interval = 1.0 / max_rps if max_rps > 0 else 0.0
        self.timeout = timeout
        self.cache_dir = cache_dir
        self.cache_seconds = cache_minutes * 60
        self.max_tries = max_tries
        self.backoff_base = backoff_base
        self.sleep = sleep
        self.clock = clock
        self._last = float("-inf")
        self.requests_made = 0
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": f"fpl-watcher/{__version__}",
                                     "Accept": "application/json"})

    # ---- transport ------------------------------------------------------------------------------

    def _throttle(self):
        wait = self._last + self.min_interval - self.clock()
        if wait > 0:
            self.sleep(wait)
        self._last = self.clock()

    def get_json(self, path: str):
        url = self.base_url + path.lstrip("/")
        for attempt in range(1, self.max_tries + 1):
            self._throttle()
            self.requests_made += 1
            try:
                resp = self.session.get(url, timeout=self.timeout)
            except requests.RequestException as e:
                if attempt == self.max_tries:
                    raise FplError(f"GET {url}: {e}") from e
                delay = self.backoff_base ** attempt
                log.warning("GET %s failed (%s); retry %d in %.0fs", url, e, attempt, delay)
                self.sleep(delay)
                continue
            if resp.status_code == 200:
                try:
                    return resp.json()
                except ValueError as e:
                    # During updates FPL serves an HTML "the game is being updated" page
                    raise FplError(f"GET {url}: not JSON (is the game being updated?)") from e
            if resp.status_code in RETRY_STATUS and attempt < self.max_tries:
                delay = self.backoff_base ** attempt
                retry_after = resp.headers.get("Retry-After", "")
                if retry_after.isdigit():
                    delay = max(delay, float(retry_after))
                log.warning("GET %s -> %d; retry %d in %.0fs", url, resp.status_code, attempt, delay)
                self.sleep(delay)
                continue
            raise FplError(f"GET {url} -> HTTP {resp.status_code}")
        raise FplError(f"GET {url}: gave up")  # pragma: no cover

    def _cached(self, name: str, path: str, refresh: bool):
        file = self.cache_dir / f"{name}.json" if self.cache_dir else None
        if file and not refresh and file.is_file() and time.time() - file.stat().st_mtime < self.cache_seconds:
            try:
                return json.loads(file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                log.debug("cache %s unreadable; fetching", file)
        data = self.get_json(path)
        if file:
            try:
                file.parent.mkdir(parents=True, exist_ok=True)
                tmp = file.with_suffix(".tmp")
                tmp.write_text(json.dumps(data), encoding="utf-8")
                tmp.replace(file)
            except OSError as e:
                log.warning("could not cache %s (%s)", name, e)
        return data

    # ---- endpoints ------------------------------------------------------------------------------

    def bootstrap(self, refresh: bool = False) -> dict:
        return self._cached("bootstrap-static", "bootstrap-static/", refresh)

    def fixtures(self, refresh: bool = False) -> list:
        return self._cached("fixtures", "fixtures/", refresh)

    def event_live(self, gw: int, final: bool) -> dict:
        """Every player's stats for one gameweek. Once a GW is final (all its matches confirmed)
        it never changes, so it is kept for good; until then it's cached like bootstrap."""
        file = self.cache_dir / "live" / f"gw{gw:02d}.json" if self.cache_dir else None
        if file and file.is_file():
            try:
                stored = json.loads(file.read_text(encoding="utf-8"))
                fresh = time.time() - file.stat().st_mtime < self.cache_seconds
                if stored.get("final") or fresh:
                    return stored["data"]
            except (OSError, ValueError, KeyError):
                log.debug("cache %s unreadable; fetching", file)
        data = self.get_json(f"event/{gw}/live/")
        if file:
            try:
                file.parent.mkdir(parents=True, exist_ok=True)
                tmp = file.with_suffix(".tmp")
                tmp.write_text(json.dumps({"final": final, "data": data}), encoding="utf-8")
                tmp.replace(file)
            except OSError as e:
                log.warning("could not cache live GW%s (%s)", gw, e)
        return data

    def entry(self, entry_id: int) -> dict:
        return self.get_json(f"entry/{entry_id}/")

    def history(self, entry_id: int) -> dict:
        return self.get_json(f"entry/{entry_id}/history/")

    def transfers(self, entry_id: int) -> list:
        return self.get_json(f"entry/{entry_id}/transfers/")

    def picks(self, entry_id: int, gw: int) -> dict:
        return self.get_json(f"entry/{entry_id}/event/{gw}/picks/")

    def league_standings(self, league_id: int, page: int = 1) -> dict:
        return self.get_json(f"leagues-classic/{league_id}/standings/?page_standings={page}")
