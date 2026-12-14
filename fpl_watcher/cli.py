"""Command line: fpl-watcher compile | show."""
from __future__ import annotations

import argparse
import json
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import __version__
from .api import FplClient, FplError
from .compile import CompileError, build_snapshot, gather
from .config import ConfigError, load_config, load_profile
from .report import render
from .suggest import suggest
from .teams import build_model

log = logging.getLogger("fpl_watcher")


def setup_logging(cfg, to_file: bool, verbose: bool) -> None:
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    if not verbose:
        console.setLevel(logging.WARNING)     # stdout carries the report
    root.addHandler(console)
    if to_file:
        try:
            cfg.log_dir.mkdir(parents=True, exist_ok=True)
            fh = RotatingFileHandler(cfg.log_dir / "fpl-watcher.log", maxBytes=1_000_000,
                                     backupCount=5, encoding="utf-8")
            fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
            root.addHandler(fh)
        except OSError as e:
            log.warning("log file unavailable (%s); logging to the console only", e)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def snapshot_path(cfg, gw: int) -> Path:
    return cfg.snapshot_dir / f"gw{gw:02d}.json"


def save_snapshot(cfg, snap: dict) -> Path:
    path = snapshot_path(cfg, snap["meta"]["gameweek"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(snap, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return path


def _print(text: str) -> None:
    # Always UTF-8 (£, accented names), also when piped on Windows, where the default is cp1252
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(text)


def cmd_compile(cfg, args) -> int:
    profile = load_profile(cfg, args.profile)
    client = FplClient(cfg.api_base_url, max_rps=cfg.max_requests_per_second, timeout=cfg.api_timeout,
                       cache_dir=cfg.cache_dir, cache_minutes=cfg.cache_minutes)
    raw = gather(client, profile, gw=args.gw, refresh=args.refresh)
    model, rows = build_model(raw, cfg.teams)
    snap = build_snapshot(raw, profile, horizon=cfg.horizon_gws, top_n=cfg.league_top_n, team_model=(model, rows))
    if not args.no_suggest:
        snap["suggestions"] = suggest(raw, snap, cfg.suggest, model)
    log.info("GW%s compiled with %d requests", snap["meta"]["gameweek"], client.requests_made)
    if not args.no_save:
        path = save_snapshot(cfg, snap)
        log.info("saved %s", path)
    _print(json.dumps(snap, indent=2, ensure_ascii=False) if args.json else render(snap))
    return 0


def cmd_show(cfg, args) -> int:
    if args.gw is not None:
        path = snapshot_path(cfg, args.gw)
    else:
        saved = sorted(cfg.snapshot_dir.glob("gw*.json"))
        if not saved:
            print(f"no snapshots in {cfg.snapshot_dir}; run `fpl-watcher compile`", file=sys.stderr)
            return 1
        path = saved[-1]
    if not path.is_file():
        print(f"no snapshot {path}", file=sys.stderr)
        return 1
    snap = json.loads(path.read_text(encoding="utf-8"))
    _print(json.dumps(snap, indent=2, ensure_ascii=False) if args.json else render(snap))
    return 0


def cmd_backtest(cfg, args) -> int:
    from . import backtest as bt

    profile = load_profile(cfg, args.profile)
    client = FplClient(cfg.api_base_url, max_rps=cfg.max_requests_per_second, timeout=cfg.api_timeout,
                       cache_dir=cfg.cache_dir, cache_minutes=cfg.cache_minutes)
    inp = bt.gather(client, profile.entry_id, refresh=args.refresh)
    done = bt.complete_gws(inp.fixtures, inp.live)
    if not done:
        print("no completed gameweeks to replay yet", file=sys.stderr)
        return 1
    first = args.first or max(2, (inp.entry.get("started_event") or 1) + 1)
    last = args.last or done[-1]
    gws = [g for g in done if first <= g <= last]
    if not gws:
        print(f"no completed gameweeks between {first} and {last}", file=sys.stderr)
        return 1
    result = bt.replay(inp, gws, cfg.suggest, cfg.teams, client=client, transfers=not args.no_transfers)
    log.info("backtest GW%s-%s: %d requests", gws[0], gws[-1], client.requests_made)
    path = cfg.data_dir / "backtest" / f"gw{gws[0]:02d}-gw{gws[-1]:02d}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    _print(json.dumps(result, indent=2, ensure_ascii=False) if args.json else bt.render(result))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fpl-watcher", description=__doc__)
    ap.add_argument("--version", action="version", version=__version__)
    ap.add_argument("-c", "--config", help="config.yaml (default: $FPL_WATCHER_CONFIG, /etc/fpl-watcher, ./)")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("compile", help="fetch and compile the snapshot for the next gameweek")
    c.add_argument("--gw", type=int, help="gameweek to prepare for (default: the next deadline)")
    c.add_argument("--profile", help="the personal file (default: $FPL_WATCHER_PROFILE, paths.profile, me.yaml)")
    c.add_argument("--json", action="store_true", help="print the snapshot JSON instead of the summary")
    c.add_argument("--no-save", action="store_true", help="don't write data/snapshots/gwNN.json")
    c.add_argument("--refresh", action="store_true", help="ignore the cached bootstrap and fixtures")
    c.add_argument("--no-suggest", action="store_true", help="compile the data only, no suggestions")
    c.set_defaults(func=cmd_compile)

    s = sub.add_parser("show", help="print a saved snapshot (default: the latest)")
    s.add_argument("--gw", type=int)
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_show)

    b = sub.add_parser("backtest", help="replay past deadlines and score the advice against what happened")
    b.add_argument("--from", dest="first", type=int, help="first gameweek to replay (default: your second)")
    b.add_argument("--to", dest="last", type=int, help="last gameweek (default: the latest complete one)")
    b.add_argument("--no-transfers", action="store_true", help="skip the transfer check (no price lookups)")
    b.add_argument("--profile")
    b.add_argument("--json", action="store_true")
    b.add_argument("--refresh", action="store_true")
    b.set_defaults(func=cmd_backtest)

    args = ap.parse_args(argv)
    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(f"config: {e}", file=sys.stderr)
        return 2
    setup_logging(cfg, to_file=args.cmd in ("compile", "backtest"), verbose=args.verbose)
    try:
        return args.func(cfg, args)
    except ConfigError as e:
        print(f"config: {e}", file=sys.stderr)
        return 2
    except (FplError, CompileError) as e:
        log.error("%s", e)
        return 1
