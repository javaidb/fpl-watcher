"""The phone messages as pictures, in the colours of the FPL app. Each takes a snapshot and gives PNG bytes.

  render           gameweek: suggested transfers, where their score comes from, the XI and bench on a
                   pitch, then availability, the elite managers' view and chips
  render_leagues   league positions and the gaps around me, rivals, who else owns the planned players
  render_elites    the elite managers against my plan, what they buy and sell, their picks I don't have
CARDS maps a message key to its picture and caption. Drawn at twice the
size and scaled down, so edges are smooth. Shirts are plain ones in club colours, and the font is
Poppins (fonts/OFL.txt): the app's own kits, badges and font belong to the Premier League.
"""
from __future__ import annotations

import functools
import io
import statistics
import unicodedata
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .report import _deadline, _rank, elite_lines

W, S = 1080, 2                       # width in card units, and pixels drawn per unit
PAD = 36
PURPLE, GREEN, CYAN, PINK, WHITE = "#37003c", "#00ff87", "#04f5ff", "#e90052", "#ffffff"
PAGE, MUTED, RULE, TINT = "#f3eef5", "#75597a", "#e4dae7", "#f8f5f9"
GOOD, BAD, AMBER = "#00804a", "#c8003f", "#ffb800"
FONTS = Path(__file__).parent / "fonts"
POSITIONS = ("GKP", "DEF", "MID", "FWD")

# body, sleeves, stripes (or None)
KITS = {
    "ARS": ("#e20613", "#ffffff", None), "AVL": ("#7a003c", "#9bcbeb", None),
    "BHA": ("#0057b8", "#0057b8", "#ffffff"), "BOU": ("#da291c", "#111111", "#111111"),
    "BRE": ("#e30613", "#e30613", "#ffffff"), "BUR": ("#6c1d45", "#99d6ea", None),
    "CHE": ("#034694", "#034694", None), "COV": ("#7cc4ee", "#7cc4ee", None),
    "CRY": ("#1b458f", "#1b458f", "#c4122e"), "EVE": ("#003399", "#003399", None),
    "FUL": ("#ffffff", "#111111", None), "HUL": ("#f5a12d", "#111111", "#111111"),
    "IPS": ("#1f4fa3", "#ffffff", None), "LEE": ("#ffffff", "#ffffff", None),
    "LEI": ("#003090", "#003090", None), "LIV": ("#c8102e", "#c8102e", None),
    "MCI": ("#6cabdd", "#6cabdd", None), "MUN": ("#da291c", "#da291c", None),
    "NEW": ("#ffffff", "#111111", "#111111"), "NFO": ("#dd0000", "#dd0000", None),
    "SOU": ("#d71920", "#d71920", "#ffffff"), "SUN": ("#eb172b", "#eb172b", "#ffffff"),
    "TOT": ("#ffffff", "#132257", None), "WHU": ("#7a263a", "#1bb1e7", None),
    "WOL": ("#fdb913", "#fdb913", None),
}
KEEPER_KIT = ("#2fd07f", "#1da864", None)


@functools.lru_cache(maxsize=None)
def _font(size: int, weight: str) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONTS / f"Poppins-{weight}.ttf"), size * S)


@functools.lru_cache(maxsize=None)
def _has(ch: str) -> bool:
    f = _font(40, "Bold")
    return ch.isspace() or bytes(f.getmask(ch)) != bytes(f.getmask("￿"))


def clean(text) -> str:
    """Characters the font lacks lose their accent, or go."""
    out = []
    for ch in str(text):
        out += [c for c in ([ch] if _has(ch) else unicodedata.normalize("NFKD", ch)) if _has(c)]
    return "".join(out)


class Canvas:
    """Pillow drawing in card units."""

    def __init__(self, height: int):
        self.img = Image.new("RGB", (W * S, height * S), PAGE)
        self.d = ImageDraw.Draw(self.img)

    def box(self, x, y, w, h, fill, r=0, outline=None):
        self.d.rounded_rectangle((x * S, y * S, (x + w) * S - 1, (y + h) * S - 1), r * S, fill=fill,
                                 outline=outline, width=2 * S if outline else 0)

    def poly(self, pts, fill, outline=None):
        self.d.polygon([(x * S, y * S) for x, y in pts], fill=fill)
        if outline:
            self.d.line([(x * S, y * S) for x, y in [*pts, pts[0]]], fill=outline, width=2 * S, joint="curve")

    def line(self, x1, y1, x2, y2, fill, width=2):
        self.d.line((x1 * S, y1 * S, x2 * S, y2 * S), fill=fill, width=int(width * S))

    def circle(self, x, y, r, fill=None, outline=None, width=3):
        self.d.ellipse(((x - r) * S, (y - r) * S, (x + r) * S, (y + r) * S), fill=fill, outline=outline,
                       width=width * S if outline else 0)

    def width(self, text, size, weight="Medium") -> float:
        return _font(size, weight).getlength(clean(text)) / S

    def text(self, x, y, text, size, fill=PURPLE, weight="Medium", align="l", most=None) -> float:
        """Text whose capitals are centred on y; shrunk, then cut, to fit `most`. Returns its width."""
        text = clean(text)
        if most:
            floor = max(18, int(size * 0.72))
            while size > floor and self.width(text, size, weight) > most:
                size -= 1
            if self.width(text, size, weight) > most:
                while text and self.width(text + "...", size, weight) > most:
                    text = text[:-1]
                text = text.rstrip() + "..."
        f = _font(size, weight)
        top, bottom = f.getbbox("H", anchor="ls")[1::2]
        self.d.text((x * S, y * S - (top + bottom) / 2), text, font=f, fill=fill, anchor=f"{align}s")
        return f.getlength(text) / S

    def wrap(self, text, size, most, weight="Medium") -> list[str]:
        lines = [""]
        for word in clean(text).split():
            trial = f"{lines[-1]} {word}".strip()
            if lines[-1] and self.width(trial, size, weight) > most:
                lines.append(word)
            else:
                lines[-1] = trial
        return lines

    def gradient(self, x, y, w, h, colours):
        strip = Image.new("RGB", (len(colours), 1))
        strip.putdata([tuple(int(c[i:i + 2], 16) for i in (1, 3, 5)) for c in colours])
        self.img.paste(strip.resize((w * S, h * S), Image.BILINEAR), (x * S, y * S))


# ---- pieces --------------------------------------------------------------------------------------

def _shirt(c: Canvas, cx, y, size, team, keeper=False):
    body, sleeve, stripe = KEEPER_KIT if keeper else KITS.get(team, ("#8d7a91", "#6c5870", None))
    u = size / 100
    at = lambda pts: [(cx + (px - 50) * u, y + py * u) for px, py in pts]
    edge = "#2a1030"
    c.poly(at([(27, 6), (2, 30), (16, 48), (30, 36)]), sleeve, edge)
    c.poly(at([(73, 6), (98, 30), (84, 48), (70, 36)]), sleeve, edge)
    torso = [(27, 6), (38, 4), (44, 12), (56, 12), (62, 4), (73, 6), (75, 92), (25, 92)]
    c.poly(at(torso), body)
    if stripe:
        for a in (31, 47, 63):
            c.poly(at([(a, 13), (a + 7, 13), (a + 7, 92), (a, 92)]), stripe)
    c.d.line([(x * S, yy * S) for x, yy in at([*torso, torso[0]])], fill=edge, width=2 * S, joint="curve")


def _pill(c: Canvas, x, y, text, size, fill, colour, align="l", h=None) -> float:
    """A rounded label centred on y; x is its left, middle or right edge. Returns its width."""
    h = h or size * 1.6
    w = max(c.width(text, size, "Bold") + size, h)
    left = {"l": x, "m": x - w / 2, "r": x - w}[align]
    c.box(left, y - h / 2, w, h, fill, h / 2)
    c.text(left + w / 2, y, text, size, colour, "Bold", "m")
    return w


def _section(c: Canvas, y, title, right=None) -> float:
    c.box(PAD, y + 8, 8, 34, PINK, 4)
    c.text(PAD + 22, y + 25, title, 36, PURPLE, "Bold")
    if right:
        c.text(W - PAD, y + 25, right, 27, MUTED, "SemiBold", "r")
    return y + 62


def _signed(v: float) -> str:
    v = round(v, 1)
    return "0.0" if v == 0 else f"{v:+.1f}"


def _fixture(snap: dict, team: str) -> str:
    gw = str(snap["meta"]["gameweek"])
    for t in snap.get("teams_fdr") or []:
        if t["team"] == team:
            fx = (t["fixtures"].get(gw) or [])
            return " + ".join(f"{f['opponent']} ({'H' if f['home'] else 'A'})" for f in fx) or "No game"
    return ""


# ---- sections ------------------------------------------------------------------------------------

def _banner(c: Canvas, title: str, label: str, value: str, stats: list[tuple[str, str]]) -> float:
    c.gradient(0, 0, W, 270, [PURPLE, PURPLE, "#5b0a78", "#963cff"])
    c.gradient(0, 270, W, 8, [GREEN, CYAN, "#963cff", PINK])
    c.text(PAD, 66, title, 64, WHITE, "Bold", most=660)
    c.text(W - PAD, 50, label, 24, GREEN, "Bold", "r")
    c.text(W - PAD, 88, value, 32, WHITE, "SemiBold", "r")
    gap, w = 14, (W - 2 * PAD - 14 * (len(stats) - 1)) / max(len(stats), 1)
    for i, (label, value) in enumerate(stats):
        x = PAD + i * (w + gap)
        c.box(x, 136, w, 106, "#4d1255", 16)
        c.text(x + w / 2, 170, value, 36, WHITE, "Bold", "m", w - 20)
        c.text(x + w / 2, 213, label, 24, "#d9c6dd", "Medium", "m", w - 16)
    return 306


def _header(c: Canvas, snap: dict, sg: dict, option: dict | None) -> float:
    m, meta = snap["manager"], snap["meta"]
    ft = sg["free_transfers"]
    stats = [("Free transfers", "Unlimited" if ft is None else str(ft)),
             ("Bank after" if option else "Bank", f"£{option['bank_after'] if option else m['bank']:.1f}m")]
    if m["last_gw"]:
        stats += [(f"GW{m['last_gw']} points", str(m["last_gw_points"])), ("Overall rank", _rank(m["overall_rank"]))]
    return _banner(c, f"Gameweek {meta['gameweek']}", "DEADLINE", _deadline(meta["deadline"]), stats)


def _transfer(c: Canvas, y, mv: dict) -> float:
    o, i = mv["out"], mv["in"]
    c.box(PAD, y, W - 2 * PAD, 140, WHITE, 20)
    half = (W - 2 * PAD) / 2
    for x, p, label, price, colour in ((PAD, o, "OUT", o["sell"], BAD), (PAD + half + 22, i, "IN", i["cost"], GOOD)):
        _shirt(c, x + 70, y + 24, 92, p["team"], p["position"] == "GKP")
        tx = x + 130
        c.text(tx, y + 30, label, 22, colour, "Bold")
        c.text(tx, y + 66, p["name"], 34, PURPLE, "Bold", most=x + half - tx - 40)
        c.text(tx, y + 108, f"{p['team']}  £{price:.1f}m  ", 25, MUTED)
        c.text(tx + c.width(f"{p['team']}  £{price:.1f}m   ", 25), y + 108, f"{p['next_gw']:.1f} pts", 25, PURPLE, "Bold")
    mid = W / 2
    c.circle(mid, y + 70, 27, GREEN)
    c.line(mid - 13, y + 70, mid + 10, y + 70, PURPLE, 5)
    c.poly([(mid + 3, y + 59), (mid + 15, y + 70), (mid + 3, y + 81)], PURPLE)
    return y + 154


def _breakdown(c: Canvas, y, option: dict, total: str) -> float:
    """Where the score comes from: a row per transfer, then the total."""
    steps = option.get("steps") or []
    hits = any(s["hit"] for s in steps)
    heads = ["Points", "Money", "Elites", "FT used"] + (["Hit"] if hits else []) + ["Net"]
    keys = ["points", "money", "elite", "ft"] + (["hit"] if hits else []) + ["net"]
    col = 112 if hits else 128
    right = W - PAD - 24
    xs = [right - col * (len(keys) - 1 - i) for i in range(len(keys))]
    most = xs[0] - 100 - PAD - 24
    height = 62 + 62 * len(steps) + 68
    c.box(PAD, y, W - 2 * PAD, height, WHITE, 20)
    c.box(PAD, y, W - 2 * PAD, 56, PURPLE, 20)
    c.box(PAD, y + 30, W - 2 * PAD, 26, PURPLE)
    c.text(PAD + 24, y + 28, "Buying", 25, WHITE, "SemiBold")
    for x, h in zip(xs, heads):
        c.text(x, y + 28, h, 25, GREEN if h == "Net" else WHITE, "SemiBold", "r")
    ry = y + 62
    for n, s in enumerate(steps):
        if n:
            c.line(PAD + 24, ry, right, ry, RULE)
        c.text(PAD + 24, ry + 31, s["in"], 28, PURPLE, "SemiBold", most=most)
        for x, k in zip(xs, keys):
            v = round(s[k], 1)
            c.text(x, ry + 31, _signed(v), 28, GOOD if v > 0 else BAD if v < 0 else MUTED,
                   "Bold" if k == "net" else "Medium", "r")
        ry += 62
    c.box(PAD + 10, ry, W - 2 * PAD - 20, 58, GREEN, 14)
    c.text(PAD + 24, ry + 29, total, 28, PURPLE, "Bold", most=most)
    for x, k in zip(xs, keys):
        c.text(x, ry + 29, _signed(sum(s[k] for s in steps)), 28, PURPLE, "Bold", "r")
    return y + height + 14


def _para(c: Canvas, y, text, size=25, fill=MUTED) -> float:
    for line in c.wrap(text, size, W - 2 * PAD - 12):
        c.text(PAD + 6, y + size * 0.7, line, size, fill)
        y += size * 1.45
    return y


def _player(c: Canvas, cx, y, p: dict, snap: dict, cell: float, badge=None, new=False, flag=None):
    w = min(cell - 12, 190)
    _shirt(c, cx, y, 104, p["team"], p["position"] == "GKP")
    if badge:
        c.circle(cx + 56, y + 20, 21, "#111111", WHITE)
        c.text(cx + 56, y + 20, badge, 24, WHITE, "Bold", "m")
    if new:
        _pill(c, cx - 56, y + 20, "NEW", 19, GREEN, PURPLE, "m", 32)
    if flag:
        red = flag["chance_next"] == 0
        c.poly([(cx + 58, y + 52), (cx + 80, y + 90), (cx + 36, y + 90)], PINK if red else AMBER, WHITE)
        c.text(cx + 58, y + 77, "!", 24, WHITE if red else PURPLE, "Bold", "m")
    c.box(cx - w / 2, y + 102, w, 74, PURPLE, 10)
    c.box(cx - w / 2, y + 102, w, 38, WHITE, 10)
    c.box(cx - w / 2, y + 126, w, 14, WHITE)
    c.text(cx, y + 121, p["name"], 25, PURPLE, "Bold", "m", w - 12)
    fx, pts = _fixture(snap, p["team"]), f"{p['next_gw']:.1f}"
    room = w - 24 - c.width(pts, 25, "Bold") - 8
    c.text(cx - w / 2 + 12, y + 158, fx, 22, WHITE, "Medium", most=room)
    c.text(cx + w / 2 - 12, y + 158, pts, 25, GREEN, "Bold", "r")


def _pitch(c: Canvas, y, snap: dict, sg: dict, new_ids: set) -> float:
    lu = sg["lineup"]
    rows = [[p for p in lu["starting"] if p["position"] == pos] for pos in POSITIONS]
    rows = [r for r in rows if r]
    flags = {u["name"]: u for u in snap["flags"]["unavailable"]}
    cap, vice = (lu.get("captain") or {}).get("id"), (lu.get("vice") or {}).get("id")
    row_h, x0, w = 204, PAD, W - 2 * PAD
    h = row_h * len(rows) + 34
    for i in range(8):                                   # mown stripes
        c.box(x0, y + i * h / 8, w, h / 8 + 1, "#05a35a" if i % 2 else "#079c57")
    white = "#63c596"
    c.box(x0 + 14, y + 14, w - 28, h + 40, None, 0, white)
    c.box(W / 2 - 230, y + 14, 460, 130, None, 0, white)
    c.box(W / 2 - 105, y + 14, 210, 52, None, 0, white)
    c.circle(W / 2, y + h, 120, None, white, 2)

    def put(p, cx, yy, cell):
        _player(c, cx, yy, p, snap, cell, "C" if p["id"] == cap else "V" if p["id"] == vice else None,
                p["id"] in new_ids, flags.get(p["name"]))

    for r, players in enumerate(rows):
        cell = (w - 20) / max(len(players), 4.6)
        for i, p in enumerate(players):
            put(p, W / 2 + (i - (len(players) - 1) / 2) * cell, y + 24 + r * row_h, cell)
    y += h
    c.box(x0, y, w, 246, "#b9ecd2")
    cell, n = w / max(len(lu["bench"]), 1), 0
    for i, p in enumerate(lu["bench"]):
        if p["position"] == "GKP":
            label = "GKP"
        else:
            n += 1
            label = f"{n}. {p['position']}"
        cx = x0 + (i + 0.5) * cell
        c.text(cx, y + 26, label, 24, PURPLE, "Bold", "m")
        put(p, cx, y + 52, cell)
    return y + 246 + 30


def _elites(c: Canvas, y, e: dict, activity=False) -> float:
    """How many of them captain or own each player in my plan; with activity, also who is trading him."""
    v = e["validation"]

    def how(x):
        if not activity or not (x["bought"] or x["sold"]):
            return ""
        return f"{x['bought']} bought  " if x["bought"] >= x["sold"] else f"{x['sold']} sold  "

    rows = [(f"{v['captain']['name']} (C)", v["captain"]["captained"], "captained by")] if v["captain"] else []
    rows += [(x["name"], x["owners"], how(x) + "owned by") for x in v["transfers_in"]]
    rows += [(f"{x['name']} (out)", x["owners"], how(x) + "owned by") for x in v.get("transfers_out") or []]
    return _bars(c, y, rows, e["count"], 250 if activity else 330)


def _bars(c: Canvas, y, rows: list[tuple[str, int, str]], n: int, bw=330) -> float:
    c.box(PAD, y, W - 2 * PAD, 20 + 54 * len(rows), WHITE, 20)
    for i, (name, k, how) in enumerate(rows):
        cy = y + 37 + 54 * i
        c.text(PAD + 24, cy, name, 27, PURPLE, "SemiBold", most=340)
        bx = PAD + 390
        c.box(bx, cy - 10, bw, 20, RULE, 10)
        if k:
            c.box(bx, cy - 10, max(bw * k / n, 20), 20, "#963cff", 10)
        c.text(W - PAD - 24, cy, f"{how} {k}/{n}", 25, MUTED, "Medium", "r")
    return y + 20 + 54 * len(rows) + 30


def _availability(c: Canvas, y, flagged: list[dict]) -> float:
    for u in flagged:
        lines = c.wrap(u["news"] or u["status"].capitalize(), 25, W - 2 * PAD - 180)
        h = 62 + 36 * len(lines)
        c.box(PAD, y, W - 2 * PAD, h, WHITE, 20)
        chance = u["chance_next"]
        red = chance == 0 or (chance is None and u["status"] != "doubtful")
        _pill(c, PAD + 76, y + h / 2, f"{chance}%" if chance is not None else "!", 28,
              PINK if red else AMBER, WHITE if red else PURPLE, "m", 50)
        c.text(PAD + 148, y + 30, u["name"], 29, PURPLE, "Bold")
        for i, line in enumerate(lines):
            c.text(PAD + 148, y + 66 + 36 * i, line, 25, MUTED)
        y += h + 12
    return y + 18


def _table(c: Canvas, y, heads: list[str], widths: list[int], rows: list[list]) -> float:
    """First column left-aligned, the rest right-aligned. A cell is text or (text, colour)."""
    h = 66 + 58 * len(rows)
    c.box(PAD, y, W - 2 * PAD, h, WHITE, 20)
    c.box(PAD, y, W - 2 * PAD, 56, PURPLE, 20)
    c.box(PAD, y + 30, W - 2 * PAD, 26, PURPLE)
    left, edges = PAD + 24, []
    for w in widths:
        edges.append((edges[-1] if edges else left) + w)
    for r, row in enumerate([heads, *rows]):
        cy = y + 28 if r == 0 else y + 60 + 58 * r - 29
        if r > 1:
            c.line(left, cy - 29, W - PAD - 24, cy - 29, RULE)
        for i, cell in enumerate(row):
            text, colour = cell if isinstance(cell, tuple) else (cell, PURPLE)
            c.text(left if i == 0 else edges[i], cy, text, 24 if r == 0 else 26, WHITE if r == 0 else colour,
                   "SemiBold" if r == 0 or i == 0 else "Medium", "l" if i == 0 else "r", widths[i] - 14)
    return y + h + 14


def _labelled(c: Canvas, x, y, label, text, most, colour=MUTED) -> float:
    """A bold label, then its text wrapped under it."""
    c.text(x, y + 14, label, 22, colour, "Bold")
    y += 36
    for line in c.wrap(text, 26, most):
        c.text(x, y + 16, line, 26, PURPLE)
        y += 36
    return y


def _finish(c: Canvas, y) -> bytes:
    h = int(y + 26)
    img = c.img.crop((0, 0, W * S, h * S)).resize((W, h), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _ordinal(n) -> str:
    if not isinstance(n, int):
        return "?"
    return f"{n:,}" + ("th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th"))


# ---- leagues -------------------------------------------------------------------------------------

def _league(c: Canvas, y, lg: dict) -> float:
    c.box(PAD, y, W - 2 * PAD, 118, WHITE, 20)
    rank, last, gap = lg["my_rank"], lg["my_last_rank"], lg["behind_leader"]
    top = gap is not None and gap <= 0
    c.box(PAD + 16, y + 16, 136, 86, GREEN if top else PURPLE, 14)
    c.text(PAD + 84, y + 59, _ordinal(rank), 36, PURPLE if top else WHITE, "Bold", "m", 120)
    x, d = PAD + 192, (last - rank) if rank and last else 0
    if d:                                                 # places moved since last gameweek
        s = 1 if d > 0 else -1
        c.poly([(x - 14, y + 46 + 9 * s), (x + 14, y + 46 + 9 * s), (x, y + 46 - 11 * s)], GOOD if d > 0 else BAD)
        c.text(x, y + 82, f"{abs(d):,}", 24, GOOD if d > 0 else BAD, "Bold", "m", 60)
    else:
        c.box(x - 12, y + 56, 24, 6, "#b9a5bd", 3)
    tx, above, below = PAD + 232, lg.get("above"), lg.get("below")
    right = "Leading" if top else f"{gap:,} off top" if gap is not None else ""
    room = W - PAD - 24 - tx
    c.text(W - PAD - 24, y + 38, right, 26, GOOD if top else PURPLE, "Bold", "r")
    c.text(tx, y + 38, lg["name"], 31, PURPLE, "Bold", most=room - c.width(right, 26, "Bold") - 20)
    near = []
    if above:
        near.append(f"{above['gap']} behind {clean(above['team']).strip() or 'the next team'}" if above["gap"]
                    else f"level with {clean(above['team']).strip() or 'the next team'}")
    if below:
        near.append(f"{below['gap']} clear" if below["gap"] else "level below")
    c.text(tx, y + 82, "  ·  ".join(near), 25, MUTED, most=room)
    return y + 130


def _rival(c: Canvas, y, r: dict) -> float:
    most, x = W - 2 * PAD - 48, PAD + 24
    lists = [("ONLY THEY HAVE", r["only_they_have"], BAD), ("ONLY YOU HAVE", r["only_i_have"], GOOD)]
    lists = [(a, ",  ".join(names), k) for a, names, k in lists if names]
    h = 122 + sum(36 + 36 * len(c.wrap(t, 26, most)) + 12 for _, t, _ in lists)
    c.box(PAD, y, W - 2 * PAD, h, WHITE, 20)
    gap = r["points_gap"]
    text = f"{gap} ahead" if gap > 0 else f"{-gap} behind" if gap < 0 else "Level"
    pill = _pill(c, W - PAD - 24, y + 42, text, 26, PINK if gap > 0 else GREEN, WHITE if gap > 0 else PURPLE, "r", 48)
    c.text(x, y + 42, clean(r["team_name"]).strip() or "Rival", 32, PURPLE, "Bold", most=most - pill - 20)
    bits = [f"Captain {r['captain']}"] if r["captain"] else []
    bits += [f"{r['total_points']:,} points"] if r.get("total_points") else []
    c.text(x, y + 84, "  ·  ".join(bits), 25, MUTED, most=most)
    ry = y + 118
    for label, names, colour in lists:
        ry = _labelled(c, x, ry, label, names, most, colour) + 12
    return y + h + 14


def render_leagues(snap: dict) -> bytes | None:
    leagues, rivals = snap["leagues"], snap["rivals"]
    if not leagues and not rivals:
        return None
    m, meta = snap["manager"], snap["meta"]
    notes = (snap.get("suggestions") or {}).get("rival_notes") or []
    c = Canvas(900 + 130 * len(leagues) + 620 * len(rivals) + 60 * len(notes))
    stats = [("Total points", f"{m['total_points'] or 0:,}")]
    if m["last_gw"]:
        stats = [(f"GW{m['last_gw']} points", str(m["last_gw_points"])), *stats, ("Overall rank", _rank(m["overall_rank"]))]
    y = _banner(c, "Your leagues", "BEFORE", f"Gameweek {meta['gameweek']}", stats)
    if leagues:
        y = _section(c, y, "Standings", f"after GW{m['last_gw']}" if m["last_gw"] else None)
        for lg in leagues:
            y = _league(c, y, lg)
        y += 14
    if rivals:
        if notes:
            y = _section(c, y, "Rivals who own your plan")
            role = {"captain": " (C)"}
            y = _bars(c, y, [(n["player"] + role.get(n["role"], ""), len(n["owned_by"]), "owned by") for n in notes],
                      len(rivals))
        y = _section(c, y, "Rivals", "against your current squad")
        for r in sorted(rivals, key=lambda r: -r["points_gap"]):
            y = _rival(c, y, r)
    return _finish(c, y)


def caption_leagues(snap: dict) -> str:
    """The closest fights: each league's position and gap."""
    lines = []
    for lg in snap["leagues"][:8]:
        gap = lg["behind_leader"]
        where = "" if gap is None else ", leading" if gap <= 0 else f", {gap} off the top"
        lines.append(f"{lg['name']}: {_ordinal(lg['my_rank'])}{where}")
    return "\n".join(lines) or "Your rivals before the deadline"


# ---- elites --------------------------------------------------------------------------------------

def _activity(c: Canvas, y, act: dict) -> float:
    bought, sold = act["bought"][:6], act["sold"][:6]
    w, n = (W - 2 * PAD - 16) / 2, max(len(bought), len(sold), 1)
    for x, title, rows, colour, ink in ((PAD, "Buying", bought, GREEN, PURPLE), (PAD + w + 16, "Selling", sold, PINK, WHITE)):
        c.box(x, y, w, 76 + 52 * n, WHITE, 20)
        c.text(x + 24, y + 36, title, 28, GOOD if title == "Buying" else BAD, "Bold")
        for i, r in enumerate(rows):
            cy = y + 88 + 52 * i
            c.text(x + 24, cy, r["name"], 27, PURPLE, "SemiBold", most=w - 130)
            _pill(c, x + w - 24, cy, str(r["count"]), 24, colour, ink, "r", 40)
        if not rows:
            c.text(x + 24, y + 88, "Nobody", 27, MUTED)
    return y + 76 + 52 * n + 30


def _pick(c: Canvas, y, p: dict, n: int) -> float:
    c.box(PAD, y, W - 2 * PAD, 140, WHITE, 20)
    _shirt(c, PAD + 70, y + 24, 92, p["team"], p["position"] == "GKP")
    x, mid, right = PAD + 130, PAD + 600, W - PAD - 24
    c.text(x, y + 32, p["name"], 32, PURPLE, "Bold", most=mid - x - 20)
    c.text(x, y + 72, f"{p['team']} {p['position']}  £{p['cost']:.1f}m  {p['next_gw']:.1f} pts", 25, MUTED, most=mid - x - 20)
    own = [f"Owned by {p['owners']}/{n}"] + ([f"{p['bought']} bought"] if p["bought"] else []) \
        + ([f"{p['sold']} sold"] if p["sold"] else [])
    c.text(x, y + 110, ",  ".join(own), 25, PURPLE, "SemiBold", most=mid - x - 20)
    sw = p["swap"]
    if sw:
        up = sw["gain"] > 0
        pill = _pill(c, right, y + 32, _signed(sw["gain"]), 27, GREEN if up else RULE, PURPLE, "r", 46)
        c.text(right - pill - 14, y + 32, f"for {sw['out']}", 26, PURPLE, "SemiBold", "r", right - pill - 14 - mid)
        for i, (label, key) in enumerate((("Points", "points"), ("Money", "money"), ("Elites", "elite"))):
            cx = right - 120 * (2 - i)
            v = round(sw.get(key) or 0, 1)
            c.text(cx, y + 76, label, 22, MUTED, "Medium", "r")
            c.text(cx, y + 110, _signed(v), 26, GOOD if v > 0 else BAD if v < 0 else MUTED, "SemiBold", "r")
    else:
        c.text(right, y + 50, "No swap fits", 26, MUTED, "SemiBold", "r")
        c.text(right, y + 90, "budget or 3 per club", 24, MUTED, "Medium", "r")
    if p["flag"]:
        c.poly([(PAD + 112, y + 72), (PAD + 134, y + 110), (PAD + 90, y + 110)], AMBER, WHITE)
        c.text(PAD + 112, y + 97, "!", 24, PURPLE, "Bold", "m")
    return y + 152


def render_elites(snap: dict) -> bytes | None:
    e = (snap.get("suggestions") or {}).get("elites")
    if not e:
        return None
    m, n, v, managers = snap["manager"], e["count"], e["validation"], e["managers"]
    c = Canvas(2600 + 160 * len(e["suggestions"]) + 60 * len(managers))
    stats = []
    pts = [x["gw_points"] for x in managers if x.get("gw_points") is not None]
    ranks = [x["rank"] for x in managers if x.get("rank")]
    if pts and m["last_gw"]:
        stats += [(f"Their GW{m['last_gw']} avg", f"{statistics.mean(pts):.0f}"), (f"Your GW{m['last_gw']}", str(m["last_gw_points"]))]
    if ranks:
        stats += [("Their median rank", _rank(int(statistics.median(ranks)))), ("Your rank", _rank(m["overall_rank"]))]
    y = _banner(c, "Elite managers", "BEFORE", f"Gameweek {snap['meta']['gameweek']}", stats)

    if v["captain"] or v["transfers_in"]:
        y = _elites(c, _section(c, y, "Your plan against theirs"), e, activity=True)
    selling = [f"{x['name']} (sold by {x['sold']}, owned by {x['owners']}/{n})" for x in v["squad"] if x["sold"]]
    alone = [x["name"] for x in v["squad"] if not x["owners"]]
    parts = [(a, ",  ".join(t), k) for a, t, k in (("YOU KEEP, THEY'RE SELLING", selling, BAD),
                                                   ("ONLY YOU HAVE", alone, PURPLE)) if t]
    if parts:
        y -= 16
        most = W - 2 * PAD - 48
        h = 20 + sum(48 + 36 * len(c.wrap(t, 26, most)) for _, t, _ in parts)
        c.box(PAD, y, W - 2 * PAD, h, WHITE, 20)
        ry = y + 18
        for label, text, colour in parts:
            ry = _labelled(c, PAD + 24, ry, label, text, most, colour) + 12
        y += h + 30

    w = e.get("window")
    y = _activity(c, _section(c, y, "Their transfers", f"GW{w[0]} to GW{w[1]}" if w else None), e["activity"])
    if e["suggestions"]:
        y = _section(c, y, "Their picks you don't have", "best swap, after your transfers")
        for p in e["suggestions"]:
            y = _pick(c, y, p, n)
        y = _para(c, y, "The score is before the free transfer or hit a swap would cost.") + 24
    if managers:
        y = _section(c, y, "The managers")
        rows = []
        for x in managers:
            gain = x.get("transfer_gain")
            rows.append([x["name"] + (f" [{x['chip']}]" if x.get("chip") else ""), str(x["gw_points"]), _rank(x["rank"]),
                         x["captain"] or "-",
                         ("-", MUTED) if gain is None else (_signed(gain), GOOD if gain > 0 else BAD if gain < 0 else MUTED),
                         "-" if x.get("weight") is None else f"{x['weight']:.2f}"])
        y = _table(c, y, ["Manager", f"GW{managers[0]['gw']}", "Rank", "Captain", "Per transfer", "Weight"],
                   [262, 90, 150, 170, 170, 118], rows)
        y = _para(c, y, "Per transfer is the points each of their transfers has gained this season. "
                        "Weight is how much their view counts in your advice; 1 is average.")
    return _finish(c, y)


def caption_elites(snap: dict) -> str:
    e = snap["suggestions"]["elites"]
    parts = elite_lines(e)
    return "\n".join(parts["check"][:2] + parts["trend"]) or f"{e['count']} elite managers"


# ---- the gameweek card ------------------------------------------------------------------------------------

def render(snap: dict) -> bytes | None:
    """The PNG, or None when there is no advice to draw (no squad yet, or compiled without it)."""
    sg = snap.get("suggestions") or {}
    if not sg.get("lineup"):
        return None
    option = next((o for o in sg["options"] if o["transfers"] == sg["choice"]), None)
    moves = option["moves"] if option else []
    out_names = {mv["out"]["name"] for mv in moves}
    flagged = [u for u in snap["flags"]["unavailable"] if u["name"] not in out_names]
    c = Canvas(3000 + 220 * len(moves) + 260 * len(flagged))

    y = _header(c, snap, sg, option)
    shown = option or next(iter(sg["options"]), None)
    if option:
        y = _section(c, y, "Suggested transfers", "points: next gameweek")
        order = {(s["out"], s["in"]): i for i, s in enumerate(option.get("steps") or [])}    # as in the table
        for mv in sorted(moves, key=lambda mv: order.get((mv["out"]["name"], mv["in"]["name"]), 0)):
            y = _transfer(c, y, mv)
    else:
        y = _section(c, y, "Suggested transfers")
        c.box(PAD, y, W - 2 * PAD, 92, GREEN, 20)
        c.text(W / 2, y + 46, sg["verdict"], 34, PURPLE, "Bold", "m", W - 2 * PAD - 40)
        y += 106
    if shown and shown.get("steps"):
        y = _section(c, y + 12, "Where the score comes from" if option else "The best transfer it turned down")
        if not option:
            y = _transfer(c, y, shown["moves"][0])
        y = _breakdown(c, y, shown, "Total")
        y = _para(c, y, "Points are your whole squad's gain over the next "
                        f"{len(snap['meta']['horizon'])} gameweeks, nearer ones counting more. "
                        "FT used is what keeping the free transfer was worth.")
    if sg.get("why") and not option:
        y = _para(c, y + 6, f"Why: {sg['why']}")

    lu = sg["lineup"]
    shape = "-".join(str(sum(p["position"] == k for p in lu["starting"])) for k in POSITIONS[1:])
    y = _section(c, y + 24, f"Starting XI  {shape}", f"{lu['projected_points']:.1f} projected pts")
    y = _pitch(c, y, snap, sg, {mv["in"]["id"] for mv in moves})

    if flagged:
        y = _availability(c, _section(c, y, "Fitness"), flagged)
    e = sg.get("elites")
    if e and e["validation"]["captain"]:
        y = _elites(c, _section(c, y, "Elite managers"), e)

    chips = snap["manager"]["chips"]["available"]
    if chips:
        until = chips[0].get("until_gw")
        y = _section(c, y, "Chips left", f"use by GW{until}" if until else None)
        x = PAD
        for chip in chips:
            x += _pill(c, x, y + 28, chip["label"], 27, PURPLE, WHITE, h=54) + 14
        y += 84
    notes = []
    kp = sg.get("keepers") or {}
    if kp.get("rotating"):
        notes.append("Keepers rotate: " + ", ".join(f"GW{g} {k}" for g, k in kp["by_gw"].items()) + ".")
    for key, label in (("blank_next", "No game this gameweek"), ("double_next", "Two games this gameweek")):
        if snap["flags"][key]:
            notes.append(f"{label}: {', '.join(snap['flags'][key])}.")
    m = snap["manager"]
    if m["free_transfers_estimated"] and m["free_transfers"] is not None:
        notes.append(f"Squad as at GW{m['squad_from_gw']}: transfers made since don't show.")
    for note in notes:
        y = _para(c, y, note)

    return _finish(c, y)


def caption(snap: dict) -> str:
    """The few lines of text sent with the picture: what to do, readable from the notification."""
    sg = snap["suggestions"]
    option = next((o for o in sg["options"] if o["transfers"] == sg["choice"]), None)
    lines = [sg["verdict"]]
    lines += [f"{mv['out']['name']} → {mv['in']['name']}" for mv in (option or {}).get("moves", [])]
    cap, vice = sg["lineup"].get("captain"), sg["lineup"].get("vice")
    if cap:
        lines.append(f"Captain {cap['name']}" + (f", vice {vice['name']}" if vice else ""))
    return "\n".join(lines)


CARDS = {"gameweek": (render, caption), "leagues": (render_leagues, caption_leagues),
         "elites": (render_elites, caption_elites)}
