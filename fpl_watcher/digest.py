"""Phone-sized messages from a snapshot, and what changed in the advice since an earlier one.

A message is a dict {key, title, message, priority, tags}, ready for dashpi-ops' `notify`:
  gameweek  the deadline, transfers, captain, lineup and flags
  leagues   league positions and rivals
  elites    the elite managers against my plan, and their picks I don't have
  changes   (from changes()) the advice moved between the preview and the final check
runner.with_card adds to gameweek and changes {image, caption}: the picture's path and the short text
to send with it; `message` stays the full text, for when the picture can't be sent.
Each message body is kept under max_chars UTF-8 bytes: ntfy takes 4,096.
"""
from __future__ import annotations

from .report import _deadline, _rank, elite_lines

ORDINAL = {1: "st", 2: "nd", 3: "rd"}
POSITIONS = ("GKP", "DEF", "MID", "FWD")


def _ord(n) -> str:
    if not isinstance(n, int):
        return "?"
    suffix = "th" if 10 <= n % 100 <= 20 else ORDINAL.get(n % 10, "th")
    return f"{n:,}{suffix}"


def fit(text: str, max_bytes: int) -> str:
    """Cut at a line boundary so the UTF-8 text fits, marking the cut."""
    if len(text.encode()) <= max_bytes:
        return text
    lines, out, used = text.split("\n"), [], len(" …".encode()) + 1
    for line in lines:
        size = len(line.encode()) + 1
        if used + size > max_bytes:
            break
        out.append(line)
        used += size
    return "\n".join(out) + "\n…"


def _names(names: list[str], most: int = 6) -> str:
    return ", ".join(names[:most]) + (f" +{len(names) - most}" if len(names) > most else "")


def _chosen(sg: dict) -> dict | None:
    return next((o for o in sg.get("options") or [] if o["transfers"] == sg.get("choice")), None)


# ---- the gameweek message ------------------------------------------------------------------------

def gameweek_message(snap: dict) -> dict:
    m, meta, sg = snap["manager"], snap["meta"], snap.get("suggestions") or {}
    gw = meta["gameweek"]
    lines: list[str] = []
    out_names: set[str] = set()

    if sg and not sg.get("skipped"):
        ft = "unlimited" if sg["free_transfers"] is None else f"{sg['free_transfers']} FT"
        option = _chosen(sg)
        if option:
            hit = f", -{option['hit']:g} hit" if option["hit"] else ""
            parts = (f": points {option['points']:+.1f}, money {option['money']:+.1f}"
                     + (f", elites {option['elite']:+.1f}" if option.get("elite") else "")) if "points" in option else " pts"
            lines.append(f"Transfers: {sg['verdict']} ({ft}, +{option['gain']:g}{parts}{hit})")
            for mv in option["moves"]:
                o, i = mv["out"], mv["in"]
                out_names.add(o["name"])
                lines.append(f"  {o['name']} → {i['name']} ({i['team']} £{i['cost']:.1f}m)"
                             f"  {o['next_gw']:.1f}→{i['next_gw']:.1f}")
            lines.append(f"  Bank after £{option['bank_after']:.1f}m")
        else:
            lines.append(f"Transfers: {sg['verdict']} ({ft})")
            best = (sg.get("options") or [None])[0]
            if best and best["moves"]:
                mv = best["moves"][0]
                lines.append(f"  Best single: {mv['out']['name']} → {mv['in']['name']} (+{best['gain']:g})")
        if sg.get("why"):
            lines.append(f"  Why: {sg['why']}")

        kp = sg.get("keepers") or {}
        if kp.get("rotating"):
            lines.append("Keepers rotate: " + ", ".join(f"GW{g} {k}" for g, k in kp["by_gw"].items()))
        lu = sg["lineup"]
        cap, vice = lu.get("captain"), lu.get("vice")
        if cap:
            lines.append(f"Captain {cap['name']} {cap['next_gw']:.1f}"
                         + (f" · vice {vice['name']} {vice['next_gw']:.1f}" if vice else "")
                         + (" (change)" if lu.get("captain_changed") else ""))
        by_pos: dict[str, list[str]] = {}
        for p in lu["starting"]:
            by_pos.setdefault(p["position"], []).append(p["name"])
        shape = "-".join(str(len(by_pos.get(k, []))) for k in POSITIONS[1:])
        lines.append(f"XI {shape}, projected {lu['projected_points']:g} pts:")
        for pos in POSITIONS:
            if by_pos.get(pos):
                lines.append(f"  {pos[:3]} {', '.join(by_pos[pos])}")
        gk = [p["name"] for p in lu["bench"] if p["position"] == "GKP"]
        rest = [p["name"] for p in lu["bench"] if p["position"] != "GKP"]
        lines.append("Bench: " + ", ".join([f"GK {n}" for n in gk] + [f"{i}. {n}" for i, n in enumerate(rest, 1)]))
    elif sg.get("skipped"):
        lines.append(f"No suggestions: {sg['skipped']}")

    flagged = [u for u in snap["flags"]["unavailable"] if u["name"] not in out_names]
    for u in flagged:
        chance = f" {u['chance_next']}%" if u["chance_next"] is not None else ""
        news = f": {u['news']}" if u["news"] else ""
        lines.append(f"⚠ {u['name']} {u['status']}{chance}{news}")
    if snap["flags"]["blank_next"]:
        lines.append(f"Blank: {', '.join(snap['flags']['blank_next'])}")
    if snap["flags"]["double_next"]:
        lines.append(f"Double: {', '.join(snap['flags']['double_next'])}")

    el = sg.get("elites") if sg else None
    if el and el["validation"]["captain"]:
        n, v = el["count"], el["validation"]
        bits = [f"C {v['captain']['name']} {v['captain']['captained']}/{n}"]
        bits += [f"{x['name']} {x['owners']}/{n}" for x in v["transfers_in"]]
        lines.append("Elites own: " + " · ".join(bits))

    chips = m["chips"]["available"]
    if chips:
        until = chips[0].get("until_gw")
        lines.append("Chips: " + ", ".join(c["label"] for c in chips) + (f" (until GW{until})" if until else ""))
    if m["last_gw"]:
        lines.append(f"GW{m['last_gw']}: {m['last_gw_points']} pts · overall {_rank(m['overall_rank'])}")
    if m["free_transfers_estimated"] and m["free_transfers"] is not None:
        lines.append(f"(Squad as at GW{m['squad_from_gw']}: transfers made since don't show)")

    return {"key": "gameweek", "title": f"FPL GW{gw} · deadline {_deadline(meta['deadline'])}",
            "message": "\n".join(lines), "priority": 3, "tags": ["soccer"]}


# ---- the leagues message -------------------------------------------------------------------------

def leagues_message(snap: dict) -> dict | None:
    lines: list[str] = []
    for lg in snap["leagues"]:
        move = ""
        if lg["my_rank"] and lg["my_last_rank"]:
            d = lg["my_last_rank"] - lg["my_rank"]
            move = " (=)" if not d else f" (↑{d})" if d > 0 else f" (↓{-d})"
        gap = lg["behind_leader"]
        if gap is None:
            where = ""
        elif gap <= 0:
            lead = (lg.get("below") or {}).get("gap")
            where = f", leading by {lead}" if lead is not None else ", leading"
        else:
            where = f", {gap} off the top"
        lines.append(f"{lg['name']}: {_ord(lg['my_rank'])}{move}{where}")
    if snap["rivals"]:
        lines.append("Rivals:")
        for r in snap["rivals"]:
            gap = r["points_gap"]
            standing = f"{gap} pts ahead of you" if gap > 0 else f"{-gap} pts behind you" if gap < 0 else "level"
            cap = f" · C {r['captain']}" if r["captain"] else ""
            lines.append(f"  {r['team_name']}: {standing}{cap}")
            if r["only_they_have"]:
                lines.append(f"    only them: {_names(r['only_they_have'])}")
    notes = (snap.get("suggestions") or {}).get("rival_notes") or []
    for n in notes:
        if n["owned_by"]:
            lines.append(f"{n['player']} ({n['role']}): owned by {_names(n['owned_by'], 4)}")
    if not lines:
        return None
    return {"key": "leagues", "title": f"FPL leagues before GW{snap['meta']['gameweek']}",
            "message": "\n".join(lines), "priority": 2, "tags": ["trophy"]}


def elites_message(snap: dict) -> dict | None:
    e = (snap.get("suggestions") or {}).get("elites")
    if not e:
        return None
    parts = elite_lines(e)
    lines = parts["check"] + parts["selling"] + parts["trend"]
    if parts["picks"]:
        lines += ["Their picks you don't have:"] + [f"  {x}" for x in parts["picks"]]
    return {"key": "elites", "title": f"FPL elites before GW{snap['meta']['gameweek']}",
            "message": "\n".join(lines), "priority": 2, "tags": ["star"]}


def messages(snap: dict, max_chars: int = 3800) -> list[dict]:
    out = [gameweek_message(snap), leagues_message(snap), elites_message(snap)]
    return [{**m, "message": fit(m["message"], max_chars)} for m in out if m]


# ---- what changed --------------------------------------------------------------------------------

def advice(snap: dict) -> dict:
    """The parts of a snapshot's advice worth a late alert if they move."""
    sg = snap.get("suggestions") or {}
    option = _chosen(sg) if sg and not sg.get("skipped") else None
    lu = sg.get("lineup") or {}
    return {
        "moves": [[mv["out"]["name"], mv["in"]["name"]] for mv in (option or {}).get("moves", [])],
        "captain": (lu.get("captain") or {}).get("name"),
        "vice": (lu.get("vice") or {}).get("name"),
        "xi": sorted(p["name"] for p in lu.get("starting") or []),
        "flags": {u["name"]: [u["status"], u["chance_next"]] for u in snap["flags"]["unavailable"]},
    }


def changes(before: dict, snap: dict, max_chars: int = 3800) -> dict | None:
    """A message listing what moved since `before` (an advice() dict), or None if nothing did."""
    now = advice(snap)
    lines: list[str] = []
    for name, (status, chance) in now["flags"].items():
        old = before.get("flags", {}).get(name)
        if old != [status, chance]:
            was = f" (was {old[1]}%)" if old and old[1] is not None else " (new)" if not old else ""
            news = next((u["news"] for u in snap["flags"]["unavailable"] if u["name"] == name), "")
            lines.append(f"⚠ {name} {status}" + (f" {chance}%" if chance is not None else "") + was
                         + (f": {news}" if news else ""))
    for name in before.get("flags", {}):
        if name not in now["flags"]:
            lines.append(f"✓ {name} now fit")
    if now["moves"] != before.get("moves"):
        fmt = lambda ms: ", ".join(f"{a} → {b}" for a, b in ms) or "roll (no transfers)"
        lines.append(f"Transfers now: {fmt(now['moves'])}")
        lines.append(f"  (was {fmt(before.get('moves') or [])})")
    if now["captain"] != before.get("captain"):
        lines.append(f"Captain now {now['captain']} (was {before.get('captain')})")
    elif now["vice"] != before.get("vice"):
        lines.append(f"Vice now {now['vice']} (was {before.get('vice')})")
    came = sorted(set(now["xi"]) - set(before.get("xi") or []))
    went = sorted(set(before.get("xi") or []) - set(now["xi"]))
    if came or went:
        lines.append("XI: " + ", ".join([f"+{n}" for n in came] + [f"-{n}" for n in went]))
    if not lines:
        return None
    meta = snap["meta"]
    lines.append(f"Deadline {_deadline(meta['deadline'])}")
    return {"key": "changes", "title": f"FPL GW{meta['gameweek']}: advice changed",
            "message": fit("\n".join(lines), max_chars), "priority": 4, "tags": ["warning"]}
