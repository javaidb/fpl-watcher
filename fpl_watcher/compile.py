"""Compile a gameweek snapshot: my squad, its fixtures and FDR, my leagues, my rivals.

Two steps, so the second can be tested without the network:
  gather(client, profile, ...)  -> raw API responses
  build_snapshot(raw, ...)      -> the snapshot (plain dicts, JSON-ready)

Public endpoints only, so the squad is the one picked at the last deadline: transfers made since
then are not visible, and free transfers are an estimate from the transfer history.
"""
from __future__ import annotations

import datetime as dt
import logging
from statistics import mean

from .api import FplClient, FplError, season_of
from .config import Profile, TeamSettings
from .teams import TeamModel, build_model, fixture_view, teams_section

log = logging.getLogger(__name__)

MAX_FREE_TRANSFERS = 5           # bank limit since 2024/25
FT_KEEPING_CHIPS = {"wildcard", "freehit"}   # free transfers are kept (not used, not gained)
CHIP_LABELS = {"wildcard": "Wildcard", "freehit": "Free Hit", "bboost": "Bench Boost",
               "3xc": "Triple Captain", "manager": "Assistant Manager"}
STATUS_LABELS = {"a": "available", "d": "doubtful", "i": "injured", "s": "suspended",
                 "u": "unavailable", "n": "not in squad"}


class CompileError(Exception):
    pass


# ---- gameweeks -----------------------------------------------------------------------------------

def target_gameweek(events: list[dict], gw: int | None = None) -> dict:
    """The gameweek to prepare for: the given one, else the next deadline."""
    by_id = {e["id"]: e for e in events}
    if gw is not None:
        if gw not in by_id:
            raise CompileError(f"no gameweek {gw} (season has {len(events)})")
        return by_id[gw]
    for e in events:
        if e.get("is_next"):
            return e
    raise CompileError("no upcoming gameweek: the season is over or hasn't been published")


# ---- fetching ------------------------------------------------------------------------------------

def gather(client: FplClient, profile: Profile, gw: int | None = None, refresh: bool = False,
           elites: list | tuple = ()) -> dict:
    boot = client.bootstrap(refresh=refresh)
    target = target_gameweek(boot["events"], gw)["id"]
    raw: dict = {
        "bootstrap": boot,
        "fixtures": client.fixtures(refresh=refresh),
        "target_gw": target,
        "entry": client.entry(profile.entry_id),
        "history": client.history(profile.entry_id),
        "picks": None,
        "picks_gw": None,
        "rivals": {},
        "leagues": {},
        "my_transfers": [],
        "live": {},
        "elites": {},
    }
    raw["live"] = gather_live(client, raw["fixtures"])
    raw["picks"], raw["picks_gw"] = _squad_picks(client, profile.entry_id, target, raw["entry"])
    try:
        raw["my_transfers"] = client.transfers(profile.entry_id)    # for selling prices
    except FplError as e:
        log.warning("transfer history: %s (selling prices will assume the start price)", e)

    for league_id in league_ids(profile, raw["entry"]):
        try:
            raw["leagues"][league_id] = client.league_standings(league_id)
        except FplError as e:
            log.warning("league %s: %s", league_id, e)

    for rival in profile.rivals:
        try:
            r_entry = client.entry(rival)
            r_picks, r_gw = _squad_picks(client, rival, target, r_entry)
            raw["rivals"][rival] = {"entry": r_entry, "picks": r_picks, "picks_gw": r_gw}
        except FplError as e:
            log.warning("rival %s: %s", rival, e)

    for m in elites:
        try:
            raw["elites"][m.id] = gather_elite(client, m, target)
        except FplError as e:
            log.warning("elite manager %s (%s): %s", m.name, m.id, e)
    return raw


def gather_elite(client: FplClient, manager, target: int) -> dict:
    """One elite manager: the picks at the last deadline (their captain), the squad going into
    `target` (the one before a Free Hit), their transfers and chips. 3-4 requests."""
    history = client.history(manager.id)
    started = min((c["event"] for c in history.get("current") or []), default=1)
    last = target - 1
    picks = client.picks(manager.id, last) if last >= started else None
    squad, squad_gw = picks, last
    if picks and picks.get("active_chip") == "freehit" and last - 1 >= started:
        squad, squad_gw = client.picks(manager.id, last - 1), last - 1
    return {"name": manager.name, "history": history, "picks": picks, "picks_gw": last if picks else None,
            "squad": squad, "squad_gw": squad_gw if squad else None, "transfers": client.transfers(manager.id)}


def gather_live(client: FplClient, fixtures: list[dict]) -> dict[int, dict]:
    """Players' stats for every gameweek with a played match (team xG per match comes from
    these). Final gameweeks are cached for good, so after the first run this is cheap."""
    by_gw: dict[int, list[dict]] = {}
    for fx in fixtures:
        if fx.get("event"):
            by_gw.setdefault(fx["event"], []).append(fx)
    live = {}
    for gw, fxs in sorted(by_gw.items()):
        if not any(f.get("finished") or f.get("finished_provisional") for f in fxs):
            continue
        try:
            live[gw] = client.event_live(gw, final=all(f.get("finished") for f in fxs))
        except FplError as e:
            log.warning("GW%s live stats: %s (team xG for it falls back to goals)", gw, e)
    return live


def _squad_picks(client: FplClient, entry_id: int, target: int, entry: dict):
    """Picks of the squad going into `target`: the last deadline's, unless that was a Free Hit,
    whose squad reverts, so the one before it."""
    started = entry.get("started_event") or 1
    gw = target - 1
    if gw < started:
        return None, None                 # no deadline passed yet for this team
    picks = client.picks(entry_id, gw)
    if picks.get("active_chip") == "freehit" and gw - 1 >= started:
        return client.picks(entry_id, gw - 1), gw - 1
    return picks, gw


def league_ids(profile: Profile, entry: dict) -> list[int]:
    if profile.leagues:
        return [lg.id for lg in profile.leagues]
    # Every private classic league ('x'); the system ones (Overall, country, club ...) are huge
    classic = (entry.get("leagues") or {}).get("classic") or []
    return [lg["id"] for lg in classic if lg.get("league_type") == "x"]


# ---- pieces --------------------------------------------------------------------------------------

def _f(value, default=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def team_fixtures(fixtures: list[dict], team_id: int, gws: list[int], teams: dict[int, dict],
                  model: TeamModel | None = None) -> dict[int, list]:
    """{gw: [fixture, ...]} for one team; [] is a blank, two entries a double. With a team model
    each fixture also gets its odds: win/draw/loss, clean sheet, expected goals for/against."""
    out: dict[int, list] = {g: [] for g in gws}
    for fx in fixtures:
        g = fx.get("event")
        if g not in out:
            continue
        if fx["team_h"] == team_id:
            opp, home, fdr = fx["team_a"], True, fx.get("team_h_difficulty")
        elif fx["team_a"] == team_id:
            opp, home, fdr = fx["team_h"], False, fx.get("team_a_difficulty")
        else:
            continue
        f = {"opponent": teams.get(opp, {}).get("short_name", str(opp)), "home": home,
             "fdr": fdr, "kickoff": fx.get("kickoff_time")}
        if model is not None:
            f.update({k: round(v, 2) for k, v in fixture_view(model, team_id, opp, home).items()})
        out[g].append(f)
    for g in out:
        out[g].sort(key=lambda x: x["kickoff"] or "")
    return out


def fdr_summary(by_gw: dict[int, list]) -> dict:
    fdrs = [fx["fdr"] for fxs in by_gw.values() for fx in fxs if fx["fdr"] is not None]
    return {
        "fixture_count": sum(len(v) for v in by_gw.values()),
        "avg_fdr": round(mean(fdrs), 2) if fdrs else None,
        "blanks": [g for g, v in by_gw.items() if not v],
        "doubles": [g for g, v in by_gw.items() if len(v) > 1],
        # With odds: the run's total expected goals for and clean-sheet chances
        "xg_for_total": round(sum(fx["xg_for"] for fxs in by_gw.values() for fx in fxs), 2)
                        if all("xg_for" in fx for fxs in by_gw.values() for fx in fxs) else None,
        "cs_total": round(sum(fx["cs"] for fxs in by_gw.values() for fx in fxs), 2)
                    if all("cs" in fx for fxs in by_gw.values() for fx in fxs) else None,
    }


def estimate_free_transfers(history: dict, started_event: int, target: int) -> int | None:
    """Free transfers available for `target`, from the public history. None: unlimited
    (the team's first deadline hasn't passed). Doesn't know about one-off top-ups FPL sometimes
    gives everyone; that's why the snapshot marks it an estimate."""
    if target <= started_event:
        return None
    rows = {h["event"]: h for h in history.get("current") or []}
    chips = {c["event"]: c["name"] for c in history.get("chips") or []}
    ft = 1                                            # after the first deadline
    for g in range(started_event + 1, target):
        if chips.get(g) in FT_KEEPING_CHIPS:
            continue
        made = (rows.get(g) or {}).get("event_transfers", 0) or 0
        ft = min(MAX_FREE_TRANSFERS, max(ft - made, 0) + 1)
    return ft


def chip_status(boot: dict, history: dict, target: int) -> dict:
    used = [{"name": c["name"], "label": CHIP_LABELS.get(c["name"], c["name"]), "gw": c["event"]}
            for c in history.get("chips") or []]
    available = []
    defs = boot.get("chips") or []
    # Since 2025/26 bootstrap lists each chip with the window it can be played in
    for d in defs:
        start, stop = d.get("start_event") or 1, d.get("stop_event") or 38
        if not start <= target <= stop:
            continue
        n_used = sum(1 for u in used if u["name"] == d["name"] and start <= u["gw"] <= stop)
        if n_used < (d.get("number") or 1):
            available.append({"name": d["name"], "label": CHIP_LABELS.get(d["name"], d["name"]),
                              "until_gw": stop})
    return {"used": used, "available": available if defs else None}


def _player(el: dict, teams: dict, types: dict, fixtures: list, gws: list[int], pick: dict | None = None,
            model: TeamModel | None = None) -> dict:
    by_gw = team_fixtures(fixtures, el["team"], gws, teams, model)
    p = {
        "id": el["id"],
        "name": el["web_name"],
        "team": teams.get(el["team"], {}).get("short_name"),
        "position": types.get(el["element_type"], {}).get("singular_name_short"),
        "price": el["now_cost"] / 10,
        "status": STATUS_LABELS.get(el.get("status"), el.get("status")),
        "chance_next": el.get("chance_of_playing_next_round"),
        "news": el.get("news") or "",
        "form": _f(el.get("form"), 0.0),
        "ep_next": _f(el.get("ep_next")),
        "points_per_game": _f(el.get("points_per_game"), 0.0),
        "total_points": el.get("total_points", 0),
        "minutes": el.get("minutes", 0),
        "selected_by": _f(el.get("selected_by_percent"), 0.0),
        "xg": _f(el.get("expected_goals")),
        "xa": _f(el.get("expected_assists")),
        "transfers_in_event": el.get("transfers_in_event", 0),
        "transfers_out_event": el.get("transfers_out_event", 0),
        "fixtures": {str(g): v for g, v in by_gw.items()},
        "fixture_summary": fdr_summary(by_gw),
    }
    if pick is not None:
        p.update({"slot": pick["position"], "starting": pick["position"] <= 11,
                  "captain": pick.get("is_captain", False), "vice_captain": pick.get("is_vice_captain", False)})
    return p


def _available(p: dict) -> bool:
    return p["status"] == "available" and (p["chance_next"] is None or p["chance_next"] >= 100)


def league_summary(standings: dict, my_entry: int, my_total: int, label: str | None, top_n: int,
                   classic_info: dict | None = None) -> dict:
    lg = standings.get("league") or {}
    results = (standings.get("standings") or {}).get("results") or []
    row = lambda r: {"entry": r["entry"], "team": r.get("entry_name"), "manager": r.get("player_name"),
                     "rank": r.get("rank"), "total": r.get("total"), "gw_points": r.get("event_total")}
    out = {
        "id": lg.get("id"),
        "name": label or lg.get("name"),
        "my_rank": (classic_info or {}).get("entry_rank"),
        "my_last_rank": (classic_info or {}).get("entry_last_rank"),
        "my_total": my_total,
        "top": [row(r) for r in results[:top_n]],
        "behind_leader": None, "above": None, "below": None,
    }
    if results:
        out["behind_leader"] = results[0]["total"] - my_total
    idx = next((i for i, r in enumerate(results) if r["entry"] == my_entry), None)
    if idx is not None:
        out["my_rank"] = results[idx].get("rank", out["my_rank"])
        if idx > 0:
            a = results[idx - 1]
            out["above"] = {**row(a), "gap": a["total"] - my_total}
        if idx + 1 < len(results):
            b = results[idx + 1]
            out["below"] = {**row(b), "gap": my_total - b["total"]}
    return out


# ---- the snapshot --------------------------------------------------------------------------------

def build_snapshot(raw: dict, profile: Profile, horizon: int = 5, top_n: int = 5,
                   now: dt.datetime | None = None, team_model: tuple[TeamModel, list[dict]] | None = None,
                   team_settings: TeamSettings | None = None) -> dict:
    boot, fixtures, entry, history = raw["bootstrap"], raw["fixtures"], raw["entry"], raw["history"]
    target = raw["target_gw"]
    events = {e["id"]: e for e in boot["events"]}
    gws = [g for g in range(target, target + horizon) if g in events]
    teams = {t["id"]: t for t in boot["teams"]}
    types = {t["id"]: t for t in boot["element_types"]}
    elements = {e["id"]: e for e in boot["elements"]}
    model, match_rows = team_model or build_model(raw, team_settings or TeamSettings())

    # Squad
    squad = []
    picks = raw.get("picks") or {}
    for pk in sorted(picks.get("picks") or [], key=lambda p: p["position"]):
        el = elements.get(pk["element"])
        if el is None:
            log.warning("player %s is no longer in the game", pk["element"])
            continue
        squad.append(_player(el, teams, types, fixtures, gws, pk, model))
    my_ids = {p["id"] for p in squad}

    # Manager
    started = entry.get("started_event") or 1
    rows = history.get("current") or []
    last = rows[-1] if rows else {}
    manager = {
        "entry_id": entry.get("id", profile.entry_id),
        "team_name": entry.get("name"),
        "manager": " ".join(x for x in (entry.get("player_first_name"), entry.get("player_last_name")) if x),
        "overall_rank": entry.get("summary_overall_rank"),
        "total_points": entry.get("summary_overall_points"),
        "last_gw": last.get("event"),
        "last_gw_points": last.get("points"),
        "last_gw_rank": last.get("rank"),
        "last_gw_transfer_cost": last.get("event_transfers_cost"),
        "bank": (entry.get("last_deadline_bank") if entry.get("last_deadline_bank") is not None
                 else last.get("bank", 0)) / 10,
        "squad_value": (entry.get("last_deadline_value") if entry.get("last_deadline_value") is not None
                        else last.get("value", 0)) / 10,
        "free_transfers": estimate_free_transfers(history, started, target),
        "free_transfers_estimated": True,
        "chips": chip_status(boot, history, target),
        "squad_from_gw": raw.get("picks_gw"),
        "last_chip": picks.get("active_chip"),
    }

    # Flags: facts the later suggestion step will act on, not suggestions
    starting = [p for p in squad if p.get("starting")]
    next_gw = str(target)
    ep_xi = sum((p["ep_next"] or 0) * (2 if p.get("captain") else 1) for p in starting)
    flags = {
        "unavailable": [{"name": p["name"], "status": p["status"], "chance_next": p["chance_next"],
                         "news": p["news"], "starting": p.get("starting")}
                        for p in squad if not _available(p)],
        "blank_next": [p["name"] for p in squad if not p["fixtures"].get(next_gw)],
        "double_next": [p["name"] for p in squad if len(p["fixtures"].get(next_gw, [])) > 1],
        "starting_xi_ep_next": round(ep_xi, 1),
        "bench_ep_next": round(sum(p["ep_next"] or 0 for p in squad if not p.get("starting")), 1),
        "team_counts": _team_counts(squad),
    }

    # Every team's run of fixtures, easiest first
    teams_fdr = []
    for tid, t in teams.items():
        by_gw = team_fixtures(fixtures, tid, gws, teams, model)
        teams_fdr.append({"team": t["short_name"], "name": t["name"],
                          "fixtures": {str(g): v for g, v in by_gw.items()}, **fdr_summary(by_gw)})
    teams_fdr.sort(key=lambda t: (t["avg_fdr"] is None, t["avg_fdr"] or 0, -t["fixture_count"]))

    # Leagues
    labels = {lg.id: lg.label for lg in profile.leagues}
    classic = {lg["id"]: lg for lg in (entry.get("leagues") or {}).get("classic") or []}
    leagues = [league_summary(st, profile.entry_id, manager["total_points"] or 0, labels.get(lid), top_n,
                              classic.get(lid))
               for lid, st in raw.get("leagues", {}).items()]

    # Rivals
    rivals = []
    for rid, r in raw.get("rivals", {}).items():
        r_entry, r_picks = r["entry"], r.get("picks") or {}
        r_ids = [pk["element"] for pk in r_picks.get("picks") or []]
        cap = next((pk["element"] for pk in r_picks.get("picks") or [] if pk.get("is_captain")), None)
        name = lambda i: elements[i]["web_name"] if i in elements else str(i)
        rivals.append({
            "entry_id": rid,
            "team_name": r_entry.get("name"),
            "total_points": r_entry.get("summary_overall_points"),
            "overall_rank": r_entry.get("summary_overall_rank"),
            "points_gap": (r_entry.get("summary_overall_points") or 0) - (manager["total_points"] or 0),
            "bank": (r_entry.get("last_deadline_bank") or 0) / 10,
            "captain": name(cap) if cap else None,
            "only_they_have": [name(i) for i in r_ids if i not in my_ids],
            "only_i_have": [p["name"] for p in squad if p["id"] not in set(r_ids)],
            "squad_from_gw": r.get("picks_gw"),
        })

    ev = events[target]
    return {
        "meta": {
            "generated_at": (now or dt.datetime.now(dt.timezone.utc)).isoformat(timespec="seconds"),
            "season": season_of(raw["bootstrap"]),
            "gameweek": target,
            "deadline": ev.get("deadline_time"),
            "horizon": gws,
            "source": "public FPL API: squad as at the last deadline",
        },
        "manager": manager,
        "squad": squad,
        "flags": flags,
        "teams_fdr": teams_fdr,
        "teams": teams_section(model, match_rows, teams),
        "team_model": {"matches": model.matches, "goals_per_team_match": round(model.mu, 2),
                       "home_edge": round(model.home_edge, 3),
                       "xg_estimated_rows": sum(1 for r in match_rows if r["xg_estimated"])},
        "leagues": leagues,
        "rivals": rivals,
    }


def _team_counts(squad: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for p in squad:
        counts[p["team"]] = counts.get(p["team"], 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))
