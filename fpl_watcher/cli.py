"""Command line: fpl-watcher compile | show | backtest | run | digest | card | pending | ack | status."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import __version__
from . import digest, runner
from .api import FplError
from .compile import CompileError, target_gameweek
from .config import ConfigError, load_config, load_profile
from .outbox import read_json
from .report import render
from .runner import latest_snapshot, make_client, save_snapshot, snapshot_path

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


def _print(text: str) -> None:
    # Always UTF-8 (£, accented names), also when piped on Windows, where the default is cp1252
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(text)


def cmd_compile(cfg, args) -> int:
    profile = load_profile(cfg, args.profile)
    snap = runner.compile_snapshot(cfg, profile, make_client(cfg), gw=args.gw, refresh=args.refresh,
                                   with_suggestions=not args.no_suggest)
    if not args.no_save:
        log.info("saved %s", save_snapshot(cfg, snap))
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
    client = make_client(cfg)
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
    path = cfg.data_dir / "backtest" / f"{client.season}-gw{gws[0]:02d}-gw{gws[-1]:02d}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    _print(json.dumps(result, indent=2, ensure_ascii=False) if args.json else bt.render(result))
    return 0


def cmd_elite_study(cfg, args) -> int:
    """Backfill the elite managers' season and analyse how they use transfers; replay the backtest
    with and without their signal to see what elite_weight is worth."""
    from . import backtest as bt
    from . import elite_history as eh

    if not cfg.elites.managers:
        print("no elite managers in the config (elites: managers:)", file=sys.stderr)
        return 1
    profile = load_profile(cfg, args.profile)
    client = make_client(cfg)
    inp = bt.gather(client, profile.entry_id, refresh=args.refresh)
    done = bt.complete_gws(inp.fixtures, inp.live)
    if not done:
        print("no completed gameweeks yet", file=sys.stderr)
        return 1
    records = eh.gather_history(client, cfg.elites.managers, done)
    first = max(2, (inp.entry.get("started_event") or 1) + 1)
    gws = [g for g in done if g >= first]
    model: dict = {}
    without = bt.replay(inp, gws, cfg.suggest, cfg.teams, client=client, model_out=model)
    weighted = bt.replay(inp, gws, cfg.suggest, cfg.teams, client=client, elites=records, es=cfg.elites)
    by_id = {e["id"]: e for e in inp.bootstrap["elements"]}
    deadlines = {ev["id"]: dt.datetime.fromisoformat(ev["deadline_time"].replace("Z", "+00:00"))
                 for ev in inp.bootstrap["events"]}
    points = {g: bt.actual_points(inp.live[g]) for g in done}
    you = eh.record_for(profile.entry_id, "you", inp.history, inp.transfers, inp.picks)
    study = eh.analyse(records, you, points, done, by_id, deadlines,
                       ranks={g: m["ranks"] for g, m in model.items()},
                       best_alt={g: m["alts"] for g, m in model.items()})
    study["advice"] = eh.advice_habits(weighted["weeks"])
    study["backtest"] = {"without_elites": without["summary"].get("transfers"),
                         "with_elites": weighted["summary"].get("transfers"),
                         "elite_weight": cfg.suggest.elite_weight,
                         "weeks": [{"gw": a["gw"], "without": (a.get("transfers") or {}).get("ours"),
                                    "with": (b.get("transfers") or {}).get("ours")}
                                   for a, b in zip(without["weeks"], weighted["weeks"])]}
    log.info("elite study: %d requests", client.requests_made)
    path = cfg.data_dir / "backtest" / f"{client.season}-elites.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(study, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    _print(json.dumps(study, indent=2, ensure_ascii=False, default=str) if args.json else eh.render(study))
    return 0


def cmd_run(cfg, args) -> int:
    profile = load_profile(cfg, args.profile)
    now = dt.datetime.fromisoformat(args.now) if args.now else None
    if now and now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)
    result = runner.run(cfg, profile, make_client(cfg), now=now)
    log.info("run: %s", result.line())
    _print(json.dumps(result.__dict__) if args.json else result.line())
    return 0


def cmd_digest(cfg, args) -> int:
    """The phone summary now: from the saved snapshot if it is for the next deadline and fresh, else compiled."""
    client = make_client(cfg)
    snap = None if args.refresh else latest_snapshot(cfg)
    if snap is not None:
        try:
            gw = target_gameweek(client.bootstrap()["events"])["id"]
        except CompileError:
            gw = snap["meta"]["gameweek"]                 # off-season: the last one is all there is
        made = dt.datetime.fromisoformat(snap["meta"]["generated_at"])
        age = dt.datetime.now(dt.timezone.utc) - made
        if snap["meta"]["gameweek"] != gw or age > dt.timedelta(hours=args.max_age_hours):
            snap = None
    if snap is None:
        snap = runner.compile_snapshot(cfg, load_profile(cfg, args.profile), client, refresh=args.refresh)
        save_snapshot(cfg, snap)
    msgs = digest.messages(snap, cfg.notify.max_chars)
    if args.part:
        msgs = [m for m in msgs if m["key"] == args.part]
    if args.json:
        msgs = runner.with_cards(cfg, snap, msgs)
        _print(json.dumps({"generated_at": snap["meta"]["generated_at"], "messages": msgs}, ensure_ascii=False))
    else:
        _print("\n\n".join(f"[{m['title']}]\n{m['message']}" for m in msgs))
    return 0


def cmd_card(cfg, args) -> int:
    """Draw one of the latest snapshot's pictures and print where it is."""
    snap = latest_snapshot(cfg)
    path = runner.save_card(cfg, snap, args.part) if snap else None
    if path is None:
        print("no snapshot with anything to draw; run `fpl-watcher compile`", file=sys.stderr)
        return 1
    _print(str(path))
    return 0


def cmd_pending(cfg, args) -> int:
    msgs = runner.outbox(cfg).pending(args.limit)
    if args.json:
        _print(json.dumps({"messages": msgs}, ensure_ascii=False))
    else:
        _print("\n".join(f"{m['id']}  {m['title']}  (tries {m['attempts']})" for m in msgs) or "nothing pending")
    return 0


def cmd_ack(cfg, args) -> int:
    try:
        m = runner.outbox(cfg).ack(args.id, ok=args.failed is None, error=args.failed)
    except KeyError:
        print(f"no message {args.id}", file=sys.stderr)
        return 1
    print(f"{m['id']} {m['state']}")
    return 0


def cmd_status(cfg, args) -> int:
    state = read_json(cfg.state_dir / "schedule.json", {})
    snap = latest_snapshot(cfg)
    msgs = runner.outbox(cfg).all()
    out = {"schedule": state.get("gw") and {k: v for k, v in state.items() if k != "advice"},
           "latest_snapshot": snap and {"gameweek": snap["meta"]["gameweek"],
                                        "generated_at": snap["meta"]["generated_at"]},
           "outbox": {st: sum(m["state"] == st for m in msgs) for st in ("pending", "sent", "dropped")},
           "recent": [{k: m[k] for k in ("id", "gw", "kind", "title", "state", "attempts", "last_error", "created")}
                      for m in msgs[-10:]]}
    if args.json:
        _print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0
    lines = []
    sch = out["schedule"]
    lines.append(f"GW{sch['gw']}: summary {sch.get('preview_at') or 'not yet'}, recheck {sch.get('final_at') or 'not yet'}"
                 if sch else "No gameweek handled yet")
    ls = out["latest_snapshot"]
    lines.append(f"Latest snapshot GW{ls['gameweek']} at {ls['generated_at']}" if ls else "No snapshot yet")
    lines.append("Outbox: " + ", ".join(f"{v} {k}" for k, v in out["outbox"].items()))
    for m in out["recent"]:
        err = f"  ({m['last_error']})" if m["last_error"] else ""
        lines.append(f"  {m['id']} GW{m['gw']} {m['kind']:<7} {m['state']:<7} {m['title']}{err}")
    _print("\n".join(lines))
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

    es = sub.add_parser("elite-study", help="backfill the elite managers' season and analyse their transfers")
    es.add_argument("--profile")
    es.add_argument("--refresh", action="store_true", help="refetch bootstrap and fixtures")
    es.add_argument("--json", action="store_true")
    es.set_defaults(func=cmd_elite_study)
    r = sub.add_parser("run", help="the timer's job: summary before the deadline, alert if the advice changes")
    r.add_argument("--profile")
    r.add_argument("--json", action="store_true")
    r.add_argument("--now", help=argparse.SUPPRESS)          # testing: pretend it is this ISO time
    r.set_defaults(func=cmd_run)

    d = sub.add_parser("digest", help="the phone summary now (compiles if the saved one is stale)")
    d.add_argument("--profile")
    d.add_argument("--refresh", action="store_true", help="always compile afresh")
    d.add_argument("--max-age-hours", type=float, default=6.0, help="recompile if the snapshot is older (default 6)")
    d.add_argument("--part", choices=["gameweek", "leagues", "elites"], help="only this message")
    d.add_argument("--json", action="store_true")
    d.set_defaults(func=cmd_digest)

    cd = sub.add_parser("card", help="draw the latest snapshot as the phone's picture; prints its path")
    cd.add_argument("--part", choices=["gameweek", "leagues", "elites"], default="gameweek")
    cd.set_defaults(func=cmd_card)

    p = sub.add_parser("pending", help="messages waiting for dashpi-ops to send")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_pending)

    a = sub.add_parser("ack", help="report a message as sent (or --failed)")
    a.add_argument("id", type=int)
    a.add_argument("--failed", metavar="ERROR", help="it could not be sent; offered again later")
    a.set_defaults(func=cmd_ack)

    st = sub.add_parser("status", help="what was sent for which gameweek, and the outbox")
    st.add_argument("--json", action="store_true")
    st.set_defaults(func=cmd_status)

    args = ap.parse_args(argv)
    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(f"config: {e}", file=sys.stderr)
        return 2
    setup_logging(cfg, to_file=args.cmd in ("compile", "backtest", "run", "digest"), verbose=args.verbose)
    try:
        return args.func(cfg, args)
    except ConfigError as e:
        print(f"config: {e}", file=sys.stderr)
        return 2
    except (FplError, CompileError) as e:
        log.error("%s", e)
        return 1
