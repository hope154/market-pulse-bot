"""Рівні й ліквідність для будь-якої пари: зони накопичення (профіль об'єму), пули ліквідності
(невзяті максимуми/мінімуми, де стоять стопи), ключові рівні (вчорашній/тижневий діапазон),
стіни в біржовій книзі ордерів (крипта), очікуваний діапазон (ATR) і сценарії з урахуванням новин.

Це аналіз рівнів і сценаріїв, а не торгові сигнали."""

import html
import io
import json
import math
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import numpy as np
import requests
from PIL import Image, ImageDraw

import insights
import quotes

UA = insights.UA
BERLIN = insights.BERLIN

ALIASES = {
    "BTC": "BTC-USD", "BITCOIN": "BTC-USD", "БІТКОЇН": "BTC-USD", "ETH": "ETH-USD", "SOL": "SOL-USD", "XRP": "XRP-USD",
    "BNB": "BNB-USD", "DOGE": "DOGE-USD", "ADA": "ADA-USD", "TON": "TON11419-USD", "AVAX": "AVAX-USD", "LINK": "LINK-USD",
    "GOLD": "GC=F", "XAU": "GC=F", "XAUUSD": "GC=F", "ЗОЛОТО": "GC=F", "SILVER": "SI=F", "XAGUSD": "SI=F",
    "OIL": "CL=F", "НАФТА": "CL=F", "WTI": "CL=F", "BRENT": "BZ=F",
    "NQ": "NQ=F", "NASDAQ": "NQ=F", "NAS100": "NQ=F", "US100": "NQ=F", "MNQ": "NQ=F",
    "ES": "ES=F", "SPX": "ES=F", "SP500": "ES=F", "US500": "ES=F", "MES": "ES=F", "DOW": "YM=F", "US30": "YM=F",
    "DXY": "DX-Y.NYB", "DAX": "^GDAXI", "GER40": "^GDAXI",
}
FX = {"EUR", "USD", "GBP", "JPY", "CHF", "AUD", "NZD", "CAD", "PLN", "UAH", "SEK", "NOK", "TRY", "CNH", "MXN"}


def log(msg: str):
    print(msg, file=sys.stderr)


def resolve(text: str) -> str | None:
    t = re.sub(r"[\s/_-]", "", (text or "").upper())
    if not t:
        return None
    if t in ALIASES:
        return ALIASES[t]
    for q in ("USDT", "USDC", "USD"):
        if t.endswith(q) and t[: -len(q)] in ALIASES and ALIASES[t[: -len(q)]].endswith("-USD"):
            return ALIASES[t[: -len(q)]]
    if len(t) == 6 and t[:3] in FX and t[3:] in FX:
        return f"{t}=X"
    if t.endswith(("USDT", "USDC")) and 2 <= len(t) - 4 <= 6:
        return f"{t[:-4]}-USD"
    if re.fullmatch(r"[A-Z]{1,5}(\.[A-Z])?|[A-Z0-9]{1,6}=F|\^[A-Z0-9]{2,8}|[A-Z]{2,6}-USD", t):
        return t
    return None


def label(sym: str) -> str:
    if sym.endswith("=X"):
        return f"{sym[:3]}/{sym[3:6]}"
    return quotes.label(sym, "uk")


# ---------------------------------------------------------------- дані
def ohlcv(sym: str, interval: str = "60m", rng: str = "1mo") -> dict:
    r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
                     params={"range": rng, "interval": interval, "includePrePost": "false"}, headers=UA, timeout=20)
    res = r.json()["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    rows = [(t, o, h, lo, c, v or 0) for t, o, h, lo, c, v in
            zip(res["timestamp"], q["open"], q["high"], q["low"], q["close"], q.get("volume") or [0] * len(q["close"]))
            if None not in (o, h, lo, c)]
    a = np.array(rows, dtype=float)
    return {"t": a[:, 0], "o": a[:, 1], "h": a[:, 2], "l": a[:, 3], "c": a[:, 4], "v": a[:, 5],
            "price": float(res["meta"].get("regularMarketPrice") or a[-1, 4])}


def resample(d: dict, hours: int) -> dict:
    """Години -> свічки по `hours` годин (за UTC-межами)."""
    keys = (d["t"] // (hours * 3600)).astype(int)
    out = {k: [] for k in ("t", "o", "h", "l", "c", "v")}
    for k in np.unique(keys):
        m = keys == k
        out["t"].append(d["t"][m][0])
        out["o"].append(d["o"][m][0])
        out["h"].append(d["h"][m].max())
        out["l"].append(d["l"][m].min())
        out["c"].append(d["c"][m][-1])
        out["v"].append(d["v"][m].sum())
    return {k: np.array(v) for k, v in out.items()} | {"price": d["price"]}


def atr(d: dict, n: int = 14) -> float:
    h, lo, c = d["h"], d["l"], d["c"]
    tr = np.maximum(h[1:] - lo[1:], np.maximum(abs(h[1:] - c[:-1]), abs(lo[1:] - c[:-1])))
    return float(tr[-n:].mean()) if len(tr) else 0.0


# ---------------------------------------------------------------- зони накопичення: профіль об'єму
def volume_profile(d: dict, bins: int = 70) -> dict:
    lo, hi = float(d["l"].min()), float(d["h"].max())
    edges = np.linspace(lo, hi, bins + 1)
    prof = np.zeros(bins)
    use_vol = bool(d["v"].sum() > 0)
    for h, low, v in zip(d["h"], d["l"], d["v"]):
        a = max(0, int(np.searchsorted(edges, low) - 1))
        b = max(a, min(bins - 1, int(np.searchsorted(edges, h) - 1)))
        w = (v if use_vol else 1.0) / (b - a + 1)  # без об'єму (форекс) — час біля ціни
        prof[a:b + 1] += w
    poc_i = int(prof.argmax())
    # зона вартості: 70% об'єму навколо POC
    order = np.argsort(prof)[::-1]
    acc, area = 0.0, set()
    for i in order:
        area.add(int(i))
        acc += prof[i]
        if acc >= prof.sum() * 0.7:
            break
    va = (edges[min(area)], edges[max(area) + 1])
    # вузли високого об'єму (HVN): локальні максимуми вище 75-го перцентиля, злиті в зони
    thr = np.percentile(prof, 75)
    zones, cur = [], None
    for i, x in enumerate(prof):
        if x >= thr:
            cur = [i, i] if cur is None else [cur[0], i]
        elif cur:
            zones.append(cur)
            cur = None
    if cur:
        zones.append(cur)
    hvn = []
    for a, b in zones:
        hvn.append({"lo": float(edges[a]), "hi": float(edges[b + 1]), "w": float(prof[a:b + 1].sum() / prof.sum())})
    hvn.sort(key=lambda z: -z["w"])
    return {"poc": float((edges[poc_i] + edges[poc_i + 1]) / 2), "va": (float(va[0]), float(va[1])),
            "hvn": hvn[:4], "by_vol": use_vol}


# ---------------------------------------------------------------- пули ліквідності: невзяті екстремуми
def swings(d: dict, k: int = 3) -> tuple[list, list]:
    h, lo = d["h"], d["l"]
    highs, lows = [], []
    for i in range(k, len(h) - k):
        if h[i] == h[i - k:i + k + 1].max():
            highs.append((i, float(h[i])))
        if lo[i] == lo[i - k:i + k + 1].min():
            lows.append((i, float(lo[i])))
    return highs, lows


def liquidity_pools(d: dict, a: float) -> dict:
    """Максимуми, вище яких ціна ще не торгувалась (там стопи шортів і ордери на пробій), і навпаки для мінімумів.
    Близькі екстремуми (в межах 0.25 ATR) зливаються — «рівні вершини/дна» = сильніший пул."""
    highs, lows = swings(d, 3)
    price = d["price"]
    h, lo = d["h"], d["l"]

    def untaken(points, above):
        out = []
        for i, p in points:
            later = h[i + 1:] if above else lo[i + 1:]
            if len(later) and ((later.max() > p) if above else (later.min() < p)):
                continue
            if (above and p > price) or (not above and p < price):
                out.append(p)
        out.sort(reverse=not above)
        clusters = []
        for p in sorted(out):
            if clusters and abs(p - clusters[-1][-1]) <= 0.25 * a:
                clusters[-1].append(p)
            else:
                clusters.append([p])
        res = [{"price": (max(c) if above else min(c)), "touches": len(c)} for c in clusters]
        res.sort(key=lambda x: abs(x["price"] - price))
        return res[:3]

    return {"above": untaken(highs, True), "below": untaken(lows, False)}


# ---------------------------------------------------------------- стіни в книзі ордерів (крипта, OKX)
def order_walls(sym: str, price: float) -> dict:
    if not sym.endswith("-USD"):
        return {}
    inst = sym.replace("-USD", "-USDT")
    try:
        j = requests.get("https://www.okx.com/api/v5/market/books-full", params={"instId": inst, "sz": 5000},
                         headers=UA, timeout=15).json()
        book = j["data"][0]
    except Exception as e:  # noqa: BLE001
        log(f"[levels] книга ордерів {inst}: {str(e)[:80]}")
        return {}
    step = price * 0.0025  # кошики по 0.25%

    def walls(side):
        agg: dict = {}
        for row in book[side]:
            p, sz = float(row[0]), float(row[1])
            if abs(p / price - 1) > 0.05:
                continue
            k = round(p / step)
            agg[k] = agg.get(k, 0.0) + sz * p
        if not agg:
            return [], 0.0
        vals = np.array(list(agg.values()))
        med = float(np.median(vals))
        top = sorted(agg.items(), key=lambda kv: -kv[1])[:3]
        return [{"price": k * step, "usd": v, "x": v / med if med else 0} for k, v in top if med and v / med >= 2.5], \
            float(max(abs(float(r[0]) / price - 1) for r in book[side]) * 100)

    bids, bd = walls("bids")
    asks, ad = walls("asks")
    return {"bids": sorted(bids, key=lambda w: -w["price"]), "asks": sorted(asks, key=lambda w: w["price"]),
            "depth": min(bd, ad)}


# ---------------------------------------------------------------- рахунок рівнів
def analyze(sym: str) -> dict:
    h1 = ohlcv(sym, "60m", "1mo")
    d1 = ohlcv(sym, "1d", "6mo")
    price = h1["price"]
    a_d = atr(d1)
    h4 = resample(h1, 4)
    vp = volume_profile(h1)
    liq = liquidity_pools(h4, a_d)
    # вчорашній і тижневий діапазон (з денних свічок; остання — поточна)
    pdh, pdl = float(d1["h"][-2]), float(d1["l"][-2])
    wk = d1["t"] >= (d1["t"][-1] - 7 * 86400)
    pwh, pwl = float(d1["h"][wk][:-1].max()), float(d1["l"][wk][:-1].min())
    walls = order_walls(sym, price)
    return {"sym": sym, "price": price, "atr_d": a_d, "h4": h4, "vp": vp, "liq": liq, "h1": h1,
            "pdh": pdh, "pdl": pdl, "pwh": pwh, "pwl": pwl, "walls": walls,
            "range1d": (price - a_d, price + a_d), "range1w": (price - a_d * math.sqrt(5), price + a_d * math.sqrt(5))}


def fmt(sym: str, p: float) -> str:
    if sym.endswith("=X"):
        return f"{p:.4f}" if p < 20 else f"{p:.2f}"
    return quotes.money(sym, p)


def targets(r: dict) -> tuple[list, list]:
    """Рівні вгорі/внизу, відсортовані від найближчого: пули ліквідності, межі діапазонів, зони об'єму, стіни."""
    p = r["price"]
    up, dn = [], []

    def add(lv, why):
        (up if lv > p else dn).append((lv, why))
    for x in r["liq"]["above"]:
        add(x["price"], "невзятий максимум" + (f" ×{x['touches']} (рівні вершини)" if x["touches"] > 1 else "") + " — над ним стопи")
    for x in r["liq"]["below"]:
        add(x["price"], "невзятий мінімум" + (f" ×{x['touches']} (рівні дна)" if x["touches"] > 1 else "") + " — під ним стопи")
    add(r["pdh"], "вчорашній максимум")
    add(r["pdl"], "вчорашній мінімум")
    add(r["pwh"], "максимум тижня")
    add(r["pwl"], "мінімум тижня")
    for z in r["vp"]["hvn"]:
        mid = (z["lo"] + z["hi"]) / 2
        if not (z["lo"] <= p <= z["hi"]):
            add(mid, "зона накопичення (великий об'єм)")
    for w in (r["walls"].get("asks") or []):
        add(w["price"], f"стіна продажу в книзі ордерів (~${w['usd'] / 1e6:.1f} млн)")
    for w in (r["walls"].get("bids") or []):
        add(w["price"], f"стіна купівлі в книзі ордерів (~${w['usd'] / 1e6:.1f} млн)")
    far = 1.6 * r["atr_d"] * math.sqrt(5)  # далі за ~1.6 тижневого розмаху — нереалістично найближчим часом
    up = [x for x in up if x[0] - p <= far]
    dn = [x for x in dn if p - x[0] <= far]
    up.sort(key=lambda x: x[0])
    dn.sort(key=lambda x: -x[0])

    def dedup(lst):
        out = []
        for lv, why in lst:
            if out and abs(lv - out[-1][0]) <= 0.15 * r["atr_d"]:
                out[-1] = (out[-1][0], out[-1][1] + "; " + why)
            else:
                out.append((lv, why))
        return out[:4]
    return dedup(up), dedup(dn)


# ---------------------------------------------------------------- графік
def chart(r: dict, up: list, dn: list) -> bytes:
    """Графік у стилі TradingView: темна тема, 1-годинні свічки (7 днів), зони напівпрозорими смугами,
    ціни рівнів дрібними мітками на шкалі справа."""
    from card import font

    BG, GRID, TXT, AX = (19, 23, 34), (32, 36, 47), (178, 181, 190), (42, 46, 57)
    UPC, DNC, ZONE = (38, 166, 154), (239, 83, 80), (41, 98, 255)
    S = 2
    W, H = 1280 * S, 760 * S
    L, R, T, B = 14 * S, 96 * S, 70 * S, 40 * S
    im = Image.new("RGB", (W, H), BG)
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d, do = ImageDraw.Draw(im), ImageDraw.Draw(ov)
    h1 = r["h1"]
    n = min(len(h1["c"]), 168)
    t, o, hi, lo, c = (h1[k][-n:] for k in ("t", "o", "h", "l", "c"))
    levels = [lv for lv, _ in up + dn] + [r["price"]]
    ymin = min(lo.min(), min(levels))
    ymax = max(hi.max(), max(levels))
    pad = (ymax - ymin) * 0.05
    ymin, ymax = ymin - pad, ymax + pad

    def y(p):
        return T + (ymax - p) / (ymax - ymin) * (H - T - B)
    cw = (W - L - R) / (n + 4)
    fs = font(11 * S)
    fb = font(11 * S, True)
    # сітка + шкала цін
    step = 10 ** math.floor(math.log10((ymax - ymin) / 6))
    for m in (1, 2, 2.5, 5, 10):
        if (ymax - ymin) / (step * m) <= 8:
            step *= m
            break
    g = math.ceil(ymin / step) * step
    while g < ymax:
        d.line([L, y(g), W - R, y(g)], fill=GRID, width=1)
        if all(abs(y(g) - y(lv)) > 16 * S for lv in levels):
            d.text((W - R + 8 * S, y(g) - 7 * S), fmt(r["sym"], g), font=fs, fill=TXT)
        g += step
    for i in range(0, n, 24):
        x = L + i * cw + cw / 2
        d.line([x, T, x, H - B], fill=GRID, width=1)
        d.text((x - 14 * S, H - B + 10 * S), datetime.fromtimestamp(int(t[i]), BERLIN).strftime("%d.%m"), font=fs, fill=TXT)
    d.line([W - R, T, W - R, H - B], fill=AX, width=S)
    d.line([L, H - B, W - R, H - B], fill=AX, width=S)
    # зони накопичення: напівпрозорі смуги
    for z in r["vp"]["hvn"]:
        y0, y1 = y(z["hi"]), y(z["lo"])
        do.rectangle([L, y0, W - R, y1], fill=ZONE + (34,))
        do.line([L, y0, W - R, y0], fill=ZONE + (140,), width=S)
        do.line([L, y1, W - R, y1], fill=ZONE + (140,), width=S)
    im.paste(ov, (0, 0), ov)
    d = ImageDraw.Draw(im)
    poc = r["vp"]["poc"]
    x = L
    while x < W - R:
        d.line([x, y(poc), min(x + 3 * S, W - R), y(poc)], fill=(149, 152, 161), width=S)
        x += 7 * S
    # свічки
    for i in range(n):
        x = L + i * cw + cw / 2
        col = UPC if c[i] >= o[i] else DNC
        d.line([x, y(hi[i]), x, y(lo[i])], fill=col, width=S)
        top, bot = y(max(o[i], c[i])), y(min(o[i], c[i]))
        d.rectangle([x - cw * 0.36, top, x + cw * 0.36, max(bot, top + S)], fill=col)

    def tag(why: str) -> str:
        for k, v in (("стіна продажу", "стіна продажу"), ("стіна купівлі", "стіна купівлі"), ("рівні вершини", "рівні вершини"),
                     ("рівні дна", "рівні дна"), ("невзятий", "стопи"), ("накопичення", "накопичення"),
                     ("вчорашній", "вчора"), ("тижня", "тиждень")):
            if k in why:
                return v
        return ""
    # мітки цін на шкалі: розсуваємо, щоб не накладались
    items = sorted([(y(lv), lv, why, DNC) for lv, why in up] + [(y(lv), lv, why, UPC) for lv, why in dn]
                   + [(y(r["price"]), r["price"], "", (255, 255, 255))], key=lambda z: z[0])
    gap, last, placed = 16 * S, -1e9, []
    for it in items:
        py = max(it[0], last + gap)
        placed.append((py,) + it)
        last = py
    over = last - (H - B - 8 * S)
    if over > 0:
        placed = [(q[0] - over,) + q[1:] for q in placed]
    tag_y: list = []
    for py, yy, lv, why, col in placed:
        cur = why == "" and col == (255, 255, 255)
        if not cur:
            x = L
            while x < W - R:
                d.line([x, yy, min(x + 6 * S, W - R), yy], fill=col, width=S)
                x += 10 * S
            tg_ = tag(why)
            if tg_ and all(abs(yy - q) > 18 * S for q in tag_y + [y(r["price"])]):
                tag_y.append(yy)
                tw = d.textlength(tg_, font=fs)
                d.rounded_rectangle([W - R - tw - 12 * S, yy - 8 * S, W - R - 4 * S, yy + 8 * S], 3 * S, fill=BG, outline=col, width=S)
                d.text((W - R - tw - 8 * S, yy - 7 * S), tg_, font=fs, fill=col)
        else:
            d.line([L, yy, W - R, yy], fill=(120, 123, 134), width=S)
        bg = (209, 212, 220) if cur else col
        d.rectangle([W - R + 1 * S, py - 8 * S, W - 2 * S, py + 8 * S], fill=bg)
        if abs(py - yy) > 2:
            d.line([W - R - 4 * S, yy, W - R + 1 * S, py], fill=col, width=S)
        d.text((W - R + 6 * S, py - 7 * S), fmt(r["sym"], lv), font=fb, fill=BG if cur or col == UPC else (255, 255, 255))
    # шапка
    d.text((L + 6 * S, 16 * S), f"{label(r['sym'])} · 1Г", font=font(20 * S, True), fill=(209, 212, 220))
    d.text((L + 6 * S, 44 * S), f"Рівні й ліквідність · {datetime.now(BERLIN):%d.%m %H:%M} Берлін · FGuide", font=fs, fill=TXT)
    lg = [(ZONE, "зона накопичення"), (DNC, "ліквідність вгорі"), (UPC, "ліквідність внизу")]
    x = W - R - 470 * S
    for col, txt in lg:
        d.rectangle([x, 22 * S, x + 14 * S, 32 * S], fill=col)
        d.text((x + 20 * S, 20 * S), txt, font=fs, fill=TXT)
        x += 150 * S
    im = im.resize((W // S, H // S), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


# ---------------------------------------------------------------- текст + сценарії з новинами
def scenarios_ai(r: dict, up: list, dn: list, models: tuple | None = None, track: str = "", extra: list | None = None) -> dict:
    sym = r["sym"]
    heads = []
    try:
        heads = [h["title"] for h in insights.news(sym)[:8]]
    except Exception:  # noqa: BLE001
        pass
    evs = []
    try:
        now = time.time()
        evs = [f"{datetime.fromtimestamp(e['ts'], BERLIN):%a %H:%M} {e.get('title_en') or e.get('title')}"
               for e in insights.week_events("en") if now < e["ts"] < now + 3 * 86400][:6]
    except Exception:  # noqa: BLE001
        pass
    def pq(p_, w_):
        q = reach_prob(sym, p_, r["price"], r["atr_d"], w_)
        return f", historically reached within 3 days in {q:.0%} of cases" if q is not None else ""
    lv = ("Above: " + "; ".join(f"{fmt(sym, p)} ({w}{pq(p, w)})" for p, w in up) + "\nBelow: " +
          "; ".join(f"{fmt(sym, p)} ({w}{pq(p, w)})" for p, w in dn))
    fnd = asset_findings(sym)
    if fnd:
        lv += "\nVerified historical patterns for this asset (10y, tested out-of-sample): " + " | ".join(fnd)
    try:
        ctx = context(r)
        mem_lines = []
        for p_, w_ in up + dn:
            zm = zone_memory(r, p_, w_, ctx)
            if zm:
                mem_lines.append(f"{fmt(sym, p_)}: P(reach 72h)={zm.get('touch', 0):.0%}, P(holds on touch)={zm.get('hold', 0):.0%}"
                                 + (f", typical bounce {zm['bounce']:.1f}%" if zm.get("bounce") else "")
                                 + (f", order flow: {zm['note']}" if zm.get("note") else ""))
        if mem_lines:
            lv += (f"\nBot memory (backtest on years of hourly data; market regime now: {'trending' if ctx.get('er', 0) >= 0.12 else 'ranging'}): "
                   + "; ".join(mem_lines))
        an = analogs(r, ctx, up, dn)
        if an:
            lv += (f"\nMost similar past situations ({an['n']}): liquidity above hit first {an['up_first']:.0%}, below first "
                   f"{an['dn_first']:.0%}; price higher after 24h in {an['up24']:.0%}; median 3-day excursion "
                   f"{an['max_up']:+.1f}% / {an['max_dn']:+.1f}%")
        for ev, x in event_memory(sym).items():
            lv += (f"\n{ev} history ({x['n']} meetings/releases since 2015): avg move {x.get('avg_abs', 0):.1f}% vs normal "
                   f"{x.get('normal', 0):.1f}%" + (f", first-hour move continued over next 6h in {x['continue_6h']:.0%}" if x.get('continue_6h') else ""))
    except Exception as e:  # noqa: BLE001
        log(f"[levels] пам'ять у промпт: {str(e)[:100]}")
    prompt = (f"Asset: {label(sym)} ({sym}), price {fmt(sym, r['price'])}. Daily ATR {fmt(sym, r['atr_d'])} "
              f"({r['atr_d'] / r['price'] * 100:.1f}%). Volume POC {fmt(sym, r['vp']['poc'])}, value area "
              f"{fmt(sym, r['vp']['va'][0])}–{fmt(sym, r['vp']['va'][1])}.\nKey levels:\n{lv}\n"
              f"Headlines: {' | '.join(heads) or '-'}\nUpcoming US events (3 days): {'; '.join(evs) or 'none'}\n"
              + (f"Your own past scenarios for this asset, checked after 3 days: {track}\n" if track else "")
              + ("Index-specific context (options gamma, sessions, dark pools, VIX, liquidity, fund positioning, breadth):\n- "
                 + "\n- ".join(extra) + "\n" if extra else "") + "\n"
              "Ти аналітик для звичайних людей. Українською, просто, без жаргону. Де доречно, спирайся на історичні ймовірності й закономірності вище (вони перевірені). НЕ давай порад купувати чи продавати, "
              "не називай точок входу, стопів чи тейків — лише що може статися з ціною і чому. Спирайся лише на ці дані.\n"
              'Відповідай ЛИШЕ JSON: {"context": "<1-2 речення: де ціна зараз відносно зон і що кажуть новини>", '
              '"up": "<сценарій росту: який рівень ліквідності найімовірніше «притягне» ціну і що для цього має статися>", '
              '"down": "<сценарій падіння так само>", "news": "<яка новина/подія найближчими днями може штовхнути ціну до '
              'одного з рівнів, або що важливих немає>", "lean": "<рівно одне слово: up, down або neutral> — яку ціль ціна, найімовірніше, зачепить першою за 3 дні", '
              '"up_target": <ціль угорі, число, щонайменше на 0.5 денного ATR від ціни>, "down_target": <так само внизу, число>} — текстові поля до 300 символів.')
    import ai

    for model in (models or (ai.SMART, ai.FAST)):
        try:
            raw, _ = ai.ask(prompt, model, 2500)
            m = re.search(r"\{[\s\S]*\}", raw or "")
            dd = json.loads(m.group(0)) if m else {}
            if all(insights.looks_complete(dd.get(k, ""), 20) for k in ("context", "up", "down")):
                return dd
        except Exception as e:  # noqa: BLE001
            log(f"[levels] ai: {str(e)[:100]}")
    return {}


def report(text_sym: str) -> tuple[bytes, str] | None:
    sym = resolve(text_sym)
    if not sym:
        return None
    r = analyze(sym)
    up, dn = targets(r)
    png = chart(r, up, dn)
    p = r["price"]
    pct = lambda lv: (lv / p - 1) * 100  # noqa: E731
    lines = [f"📐 <b>{html.escape(label(sym))} · РІВНІ Й ЛІКВІДНІСТЬ</b>", f"Ціна: <b>{fmt(sym, p)}</b>"]
    ix_lines = []
    if SYM2CODE.get(sym) in ("NQ", "ES"):
        try:  # свіжий блок з сайту (оновлюється щогодини), щоб не тягнути десятки джерел на кожен запит
            dj = requests.get("https://hope154.github.io/market-pulse-bot/data.json", headers=UA, timeout=15).json()
            ix_lines = (((dj.get("levels") or {}).get(SYM2CODE[sym]) or {}).get("index") or {}).get("lines") or []
        except Exception as e:  # noqa: BLE001
            log(f"[levels] індекс з сайту: {str(e)[:80]}")
    ai = scenarios_ai(r, up, dn, extra=ix_lines)
    if ai.get("context"):
        lines.append(html.escape(ai["context"], quote=False))
    try:
        ctx = context(r)
    except Exception as e:  # noqa: BLE001
        log(f"[levels] контекст: {str(e)[:100]}")
        ctx = {}

    def pr(lv, w):
        zm = zone_memory(r, lv, w, ctx)
        bits = []
        q = zm.get("touch", reach_prob(sym, lv, p, r["atr_d"], w))
        if q is not None:
            bits.append(f"шанс дійти за 3 дні ~{q:.0%}")
        if zm.get("hold") is not None:
            bits.append(f"втримає при дотику ~{zm['hold']:.0%}" + (" 💪" if zm["hold"] >= STRONG else ""))
        if zm.get("bounce"):
            bits.append(f"типовий відбій ~{zm['bounce']:.1f}%")
        if zm.get("note"):
            bits.append(zm["note"])
        return (" · " + ", ".join(bits)) if bits else ""
    if up:
        lines.append("🔴 <b>Рівні вгорі</b> (куди може дійти ціна)\n" +
                     "\n".join(f"{fmt(sym, lv)} ({pct(lv):+.1f}%) — {html.escape(w, quote=False)}{pr(lv, w)}" for lv, w in up))
    if dn:
        lines.append("🟢 <b>Рівні внизу</b>\n" +
                     "\n".join(f"{fmt(sym, lv)} ({pct(lv):+.1f}%) — {html.escape(w, quote=False)}{pr(lv, w)}" for lv, w in dn))
    an = analogs(r, ctx, up, dn) if ctx else None
    if an:
        lines.append(f"🧠 <b>Пам'ять: схожі ситуації</b>\nУ {an['n']} найсхожіших моментах з історії {html.escape(label(sym))} "
                     f"ціна спершу дійшла до ліквідності вгорі в {an['up_first']:.0%} випадків, унизу — в {an['dn_first']:.0%}. "
                     f"Через добу була вищою в {an['up24']:.0%}; типовий хід за 3 дні: до {an['max_up']:+.1f}% вгору і {an['max_dn']:+.1f}% вниз.")
    try:
        import indicators
        if ctx.get("_h1") is not None:
            code = SYM2CODE.get(sym, "")
            rows = indicators.explain(code, indicators.live(code, ctx["_h1"], sym.endswith("-USD")), None, [])
            ok = [x for x in rows if x["ok"]]
            if ok:
                lines.append("📈 <b>Індикатори, що пройшли перевірку на історії</b>\n" + "\n".join(
                    f"• {html.escape(x['name'])}: {html.escape(x['text'], quote=False)} — {html.escape(x['hist'], quote=False)}" for x in ok[:4]))
    except Exception as e:  # noqa: BLE001
        log(f"[levels] індикатори в боті: {str(e)[:100]}")
    evm = event_memory(sym)
    fnd = asset_findings(sym)
    if fnd:
        lines.append("📚 <b>Що показує історія</b>\n" + "\n".join("• " + html.escape(x, quote=False) for x in fnd[:4]))
    vp = r["vp"]
    basis = "об'єм" if vp["by_vol"] else "час біля ціни"
    acc = (f"🧱 <b>Зони накопичення</b> ({basis} за місяць)\n"
           f"Головна (POC): {fmt(sym, vp['poc'])} · основний діапазон торгів: {fmt(sym, vp['va'][0])}–{fmt(sym, vp['va'][1])}")
    where = ("вище основного діапазону — покупці контролюють" if p > vp["va"][1] else
             "нижче основного діапазону — продавці контролюють" if p < vp["va"][0] else "усередині основного діапазону — баланс")
    lines.append(acc + f"\nЗараз ціна {where}.")
    lines.append(f"📏 <b>Звичайний розмах</b>: за день ±{fmt(sym, r['atr_d'])} ({r['atr_d'] / p * 100:.1f}%) → "
                 f"{fmt(sym, r['range1d'][0])}–{fmt(sym, r['range1d'][1])}; за тиждень "
                 f"{fmt(sym, r['range1w'][0])}–{fmt(sym, r['range1w'][1])}.")
    if ix_lines:
        lines.append("📊 <b>Що рухає індекс</b>\n" + "\n".join("• " + html.escape(x, quote=False) for x in ix_lines))
    if ai.get("up") or ai.get("down"):
        lines.append("🧭 <b>Сценарії</b>\n" + "\n".join(
            f"{e} {html.escape(ai[k], quote=False)}" for k, e in (("up", "↗"), ("down", "↘")) if ai.get(k)))
    if ai.get("news"):
        lines.append("📰 " + html.escape(ai["news"], quote=False))
    lines.append("<i>Ліквідність — місця, де накопичились стоп-ордери (за невзятими максимумами й мінімумами) і великі "
                 "заявки. Ціна часто тягнеться до них, але не зобов'язана. Не фінпорада.</i>")
    # ліміт Telegram — 4096 символів: спершу прибираємо найменш важливі блоки
    for drop in ("📚", "📏", "🧱", "📊"):
        if len("\n\n".join(lines)) <= 4000:
            break
        lines = [x for x in lines if not x.startswith(drop)]
    return png, "\n\n".join(lines)


# ---------------------------------------------------------------- історичні ймовірності (data/research.json)
_RES: dict = {}
SYM2CODE = {"BTC-USD": "BTC", "ETH-USD": "ETH", "SOL-USD": "SOL", "XRP-USD": "XRP", "NQ=F": "NQ", "ES=F": "ES",
            "GC=F": "GOLD", "CL=F": "OIL", "EURUSD=X": "EURUSD"}


def research() -> dict:
    if not _RES:
        try:
            with open("data/research.json", encoding="utf-8") as f:
                _RES.update(json.load(f))
        except Exception:  # noqa: BLE001
            _RES["assets"] = {}
    return _RES


def _table(sym: str, kind: str) -> dict:
    A = research().get("assets") or {}
    code = SYM2CODE.get(sym)
    if code in A and (A[code].get("magnet") or {}).get(kind):
        return A[code]["magnet"][kind]
    # невідомий актив — середнє по класу (крипта чи решта)
    crypto = sym.endswith("-USD")
    pool = [v["magnet"][kind] for c, v in A.items() if (v.get("magnet") or {}).get(kind) and (c in ("BTC", "ETH", "SOL", "XRP")) == crypto]
    if not pool:
        return {}
    out = {}
    for b in pool[0]:
        out[b] = {}
        for hz in pool[0][b]:
            ps = [t[b][hz]["p"] for t in pool if t.get(b, {}).get(hz, {}).get("p") is not None]
            out[b][hz] = {"p": sum(ps) / len(ps) if ps else None}
    return out


def reach_prob(sym: str, level: float, price: float, atr_d: float, why: str, hz: str = "3d") -> float | None:
    """Історична частка випадків, коли ціна доходила до рівня на такій відстані за hz (для невзятих екстремумів —
    окрема таблиця, бо там є ефект «магніту» або «відштовхування»)."""
    if not atr_d:
        return None
    dist = abs(level - price) / atr_d
    t = _table(sym, "swing" if "невзятий" in why else "base")
    for b, row in t.items():
        lo_, hi_ = (float(x) for x in b.split("-"))
        if lo_ <= dist < hi_:
            return (row.get(hz) or {}).get("p")
    return None


def asset_findings(sym: str) -> list[str]:
    code = SYM2CODE.get(sym)
    return list((research().get("findings") or {}).get(code, [])) if code else []


# ---------------------------------------------------------------- пам'ять бота (data/memory.json, data/memory_analogs.npz)
_MEM: dict = {}
_AN: dict = {}


def mem() -> dict:
    if not _MEM:
        try:
            with open("data/memory.json", encoding="utf-8") as f:
                _MEM.update(json.load(f))
        except Exception:  # noqa: BLE001
            _MEM["models"] = {}
    return _MEM


STRONG = 0.58  # з якої ймовірності утримання зона «сильна» (верхні ~20% за пам'яттю)


def zone_type(why: str) -> str | None:
    if "накопичення" in why:  # збіг із зоною об'єму — найнадійніший тип за пам'яттю
        return "hvn"
    if "невзятий" in why:
        return "swing"
    if "вчорашній" in why:
        return "pd"
    if "тижня" in why:
        return "pw"
    return None


def _binance_h1(sym: str) -> dict | None:
    """Останні 1000 годинних свічок Binance з об'ємом агресивних купівель — як у навчанні пам'яті."""
    pair = sym.replace("-USD", "USDT")
    try:
        rows = requests.get("https://data-api.binance.vision/api/v3/klines",
                            params={"symbol": pair, "interval": "1h", "limit": 1000}, headers=UA, timeout=15).json()
        a = np.array([[x[0] / 1000, float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[7]), float(x[10])] for x in rows])
        return {"t": a[:, 0], "o": a[:, 1], "h": a[:, 2], "l": a[:, 3], "c": a[:, 4], "v": a[:, 5], "tb": a[:, 6]}
    except Exception as e:  # noqa: BLE001
        log(f"[levels] binance h1 {pair}: {str(e)[:80]}")
        return None


def context(r: dict) -> dict:
    """Контекст моменту — так само, як під час навчання пам'яті (для крипти — дані Binance з дельтою об'єму)."""
    import memory

    if "_ctx" in r:
        return r["_ctx"]
    crypto = r["sym"].endswith("-USD")
    h1 = _binance_h1(r["sym"]) if crypto else memory.yahoo(r["sym"], "60m", "3mo")
    if not h1 or len(h1["c"]) < memory.WIN + 10:
        h1 = r["h1"]
        if len(h1["c"]) < memory.WIN + 10:
            r["_ctx"] = {}
            return {}
    s = len(h1["c"])
    zs, ctx = memory.zones_at(h1, s)
    if ctx:
        ctx["_h1"], ctx["_zs"] = h1, zs
        ctx["_piv"] = memory.pivots(memory.daily_fast(h1), float(h1["t"][-1]) + 3600)
    r["_ctx"] = ctx
    return ctx


def zone_memory(r: dict, lv: float, why: str, ctx: dict | None) -> dict:
    """{'touch': P(дійде за 72 год), 'hold': P(втримає після дотику), 'bounce': типовий відбій у %, 'note': пояснення}."""
    import memory

    out = {}
    t = zone_type(why)
    if t is None or not ctx:
        return out
    m = mem().get("models") or {}
    touches = 1
    mm = re.search(r"×(\d+)", why)
    if mm:
        touches = int(mm.group(1))
    a_d = ctx["atr"]
    price = ctx["price"]
    z = {"type": t, "lv": lv, "side": 1 if lv > price else -1, "dist": abs(lv - price) / a_d,
         "touches": touches, "w": 0.0}
    h1 = ctx.get("_h1")
    if h1 is not None:
        memory.extra(z, memory.sl(h1, len(h1["c"]) - memory.WIN, len(h1["c"])), ctx.get("_zs") or [], ctx["_piv"], a_d)
    crypto = r["sym"].endswith("-USD")
    f = memory.features(z, ctx, crypto)
    if m.get("touch") and len(m["touch"]["w"]) == len(f):
        out["touch"] = float(memory.predict(np.array(m["touch"]["w"]), np.array(f)[None, :])[0])
    near = z["dist"] <= 0.35 and h1 is not None
    if near and m.get("hold_touch") and len(m["hold_touch"]["w"]) == len(f) + len(memory.AFEATS):
        # ціна вже біля зони: беремо поточний підхід (швидкість, дельта, об'єм) як «момент дотику»
        fa = f + memory.approach(h1, len(h1["c"]), z, a_d)
        out["hold"] = float(memory.predict(np.array(m["hold_touch"]["w"]), np.array(fa)[None, :])[0])
        d6 = fa[len(f) + 1] / 5
        if crypto and d6 > 0.37 and out["hold"] <= 0.5:
            out["note"] = "агресивні " + ("покупці тиснуть у зону — частіше пробивається" if z["side"] > 0 else "продавці тиснуть у зону — частіше пробивається")
        elif crypto and d6 < 0.04 and out["hold"] >= 0.55:
            out["note"] = "тиск у бік зони слабшає — частіше відбивається"
    elif m.get("hold") and len(m["hold"]["w"]) == len(f):
        out["hold"] = float(memory.predict(np.array(m["hold"]["w"]), np.array(f)[None, :])[0])
    code = SYM2CODE.get(r["sym"])
    tab = (((mem().get("assets") or {}).get(code) or {}).get("table") or {}).get(t) or {}
    reg = "trend" if ctx.get("er", 0) >= 0.12 else "range"
    b = (tab.get(reg) or {}).get("bounce_med") or tab.get("bounce_med")
    if b:
        out["bounce"] = b * a_d / price * 100
    if "hold" not in out and tab.get("hold") is not None:
        out["hold"] = tab["hold"]
    out["n"] = tab.get("n_touch")
    out["regime"] = reg
    return out


def analogs(r: dict, ctx: dict, up: list, dn: list, k: int = 60) -> dict | None:
    """Найсхожіші моменти з історії цього активу і що було далі."""
    import memory

    code = SYM2CODE.get(r["sym"])
    if not code or not ctx:
        return None
    if not _AN:
        try:
            z = np.load("data/memory_analogs.npz")
            _AN.update({key: z[key] for key in z.files})
        except Exception:  # noqa: BLE001
            return None
    X, Y = _AN.get(f"{code}_x"), _AN.get(f"{code}_y")
    if X is None or len(X) < 200:
        return None
    zs = [{"side": 1, "dist": abs(lv - r["price"]) / r["atr_d"]} for lv, _ in up] + \
         [{"side": -1, "dist": abs(lv - r["price"]) / r["atr_d"]} for lv, _ in dn]
    v = np.array(memory.analog_vec(ctx, zs), np.float32)
    sd = X.std(0) + 1e-6
    dist = np.sqrt((((X - v) / sd) ** 2).sum(1))
    idx = np.argsort(dist)[:k]
    y = Y[idx]
    a = r["atr_d"] / r["price"] * 100  # ATR у %
    return {"n": int(len(idx)), "of": int(len(X)), "up_first": float((y[:, 2] > 0).mean()), "dn_first": float((y[:, 2] < 0).mean()),
            "f24": float(np.median(y[:, 0]) * a), "f72": float(np.median(y[:, 1]) * a),
            "up24": float((y[:, 0] > 0).mean()), "max_up": float(np.median(y[:, 3]) * a), "max_dn": float(np.median(y[:, 4]) * a)}


def event_memory(sym: str) -> dict:
    code = SYM2CODE.get(sym)
    out = {}
    for ev, v in (mem().get("events") or {}).items():
        x = (v.get("assets") or {}).get(code)
        if x and x.get("n", 0) >= 10:
            out[ev] = x
    return out


# ---------------------------------------------------------------- дані для сайту (торговий режим)
SITE_ASSETS = ["BTC", "ETH", "SOL", "XRP", "NQ", "ES", "GOLD", "OIL", "EURUSD"]
SITE_SMART = {"BTC", "NQ", "GOLD"}  # для них сценарії пише Sonnet, для решти — Haiku
AI_EVERY = 6 * 3600


def _r(x: float) -> float:
    return float(f"{x:.6g}")


def lvl_info(r: dict, lv: float, w: str, ctx: dict) -> dict:
    zm = zone_memory(r, lv, w, ctx)
    q = zm.get("touch", reach_prob(r["sym"], lv, r["price"], r["atr_d"], w))
    return {"p": _r(lv), "why": w, "q": round(q, 3) if q is not None else None,
            "hold": round(zm["hold"], 3) if zm.get("hold") is not None else None,
            "bounce": round(zm["bounce"], 2) if zm.get("bounce") else None, "note": zm.get("note")}


def site_payload(q: str, state: dict) -> dict | None:
    import ai

    sym = resolve(q)
    r = analyze(sym)
    up, dn = targets(r)
    try:
        ctx = context(r)
    except Exception as e:  # noqa: BLE001
        log(f"[levels] контекст {q}: {str(e)[:100]}")
        ctx = {}
    h1 = r["h1"]
    n = min(len(h1["c"]), 720)
    book = book_snapshot(sym, p_now := r["price"], state) if sym.endswith("-USD") else None
    pwalls = persistent_walls(book["hist"], p_now) if book else []
    if pwalls:
        up, dn = mark_walls(up, dn, pwalls, p_now)
    ix = None
    if q in ("NQ", "ES"):
        try:
            import indexdata
            ix = indexdata.overview(q, r["price"], state)
            ix = {"lines": ix["lines"], "chart": indexdata.chart_lines(ix), "gamma": ix.get("gamma"), "session": ix.get("session")}
        except Exception as e:  # noqa: BLE001
            log(f"[levels] індекс {q}: {str(e)[:120]}")
    ind = None
    try:
        import indicators
        h1m = (ctx or {}).get("_h1")
        if h1m is not None and len(h1m["c"]) > 300:
            crypto = sym.endswith("-USD")
            lv_ = indicators.live(q, h1m, crypto)
            ck = state.setdefault("ind_cache", {})
            hc = ck.get(q) or {}
            if time.time() - hc.get("t", 0) > 6 * 3600:
                hc = {"t": time.time(), "corr": indicators.corr_live(q)}
                ck[q] = hc
            der = indicators.okx_derivs(q) if crypto else None
            ind = {"rows": indicators.explain(q, lv_, der, hc.get("corr") or []),
                   **{k: lv_.get(k) for k in ("avwap_series", "npoc", "fvg", "structure", "squeeze", "rsi_series", "cvd_series")},
                   "oi_series": (der or {}).get("oi_series")}
    except Exception as e:  # noqa: BLE001
        log(f"[levels] індикатори {q}: {str(e)[:150]}")
    cache = state.setdefault("lv_ai", {})
    hit = cache.get(sym) or {}
    if time.time() - hit.get("ts", 0) > AI_EVERY or not hit.get("ai"):
        models = (ai.SMART, ai.FAST) if q in SITE_SMART else (ai.FAST,)
        ind_lines = [f"{x['name']}: {x['text']}" + (f" — history: {x['hist']}" if x.get("hist") else " (not confirmed on history — low weight)")
                     for x in (ind or {}).get("rows", [])]
        sc = scenarios_ai(r, up, dn, models, ai_track(state, sym), ((ix or {}).get("lines") or []) + ind_lines)
        if sc:
            hit = {"ts": time.time(), "ai": sc}
            cache[sym] = hit
            ai_log(state, sym, r["price"], sc)
    vp = r["vp"]
    p = r["price"]
    return {
        "code": q, "sym": sym, "label": label(sym), "price": _r(p), "atr": _r(r["atr_d"]),
        "range1d": [_r(x) for x in r["range1d"]], "range1w": [_r(x) for x in r["range1w"]],
        "poc": _r(vp["poc"]), "va": [_r(x) for x in vp["va"]], "by_vol": bool(vp["by_vol"]),
        "hvn": [{"lo": _r(z["lo"]), "hi": _r(z["hi"])} for z in vp["hvn"]],
        "up": [lvl_info(r, lv, w, ctx) for lv, w in up],
        "dn": [lvl_info(r, lv, w, ctx) for lv, w in dn],
        "analogs": analogs(r, ctx, up, dn) if ctx else None,
        "events": event_memory(sym),
        "findings": asset_findings(sym)[:6],
        "candles": [[int(h1["t"][-n:][i]), _r(h1["o"][-n:][i]), _r(h1["h"][-n:][i]), _r(h1["l"][-n:][i]),
                     _r(h1["c"][-n:][i])] for i in range(n)],
        "tf": "1h", "book": book, "pwalls": pwalls, "index": ix, "ind": ind,
        "ai": hit.get("ai") or {}, "ai_ts": int(hit.get("ts", 0)), "ts": int(time.time()),
        "ai_acc": ai_stats(state).get(sym),
    }


def nice_step(price: float) -> float:
    """Фіксований «круглий» крок кошиків ≈0.2% ціни (BTC → 100, ETH → 2.5): стіни на круглих цінах
    щогодини потрапляють у той самий кошик, тому карта не йде шахівницею. Так само рахує сайт."""
    r = price * 0.002
    m = 10 ** math.floor(math.log10(r))
    return next((k * m for k in (1, 2, 2.5, 5, 10) if k * m >= r * 0.8), r)


def book_snapshot(sym: str, price: float, state: dict) -> dict | None:
    """Знімок книги ордерів OKX (±5%, кошики по 0.1%) — щогодини в історію для теплової карти (7 днів)."""
    inst = sym.replace("-USD", "USDT")
    book = None
    # те саме джерело, що й жива карта на сайті (Binance), щоб історія і поточна книга стикувались
    for host in ("https://data-api.binance.vision", "https://api.binance.com"):
        try:
            j = requests.get(f"{host}/api/v3/depth", params={"symbol": inst, "limit": 5000}, headers=UA, timeout=15).json()
            if j.get("bids"):
                book = j
                break
        except Exception as e:  # noqa: BLE001
            log(f"[levels] теплова карта {inst} {host[8:20]}: {str(e)[:80]}")
    hist = state.setdefault("book_hist", {}).setdefault(sym, [])
    hist[:] = [x for x in hist if x.get("grid")]  # старі знімки з «плаваючими» кошиками дають шахівницю — прибираємо
    if book:
        step = nice_step(price)
        agg: dict = {}
        for side in ("bids", "asks"):
            for row in book[side]:
                px, sz = float(row[0]), float(row[1])
                if abs(px / price - 1) <= 0.05:
                    k = math.floor(px / step)
                    agg[k] = agg.get(k, 0.0) + sz * px
        t = int(time.time() // 3600 * 3600)
        snap = {"t": t, "src": "bn", "step": step, "grid": 1, "b": [[_r((k + 0.5) * step), round(v)] for k, v in sorted(agg.items()) if v >= 1000]}
        hist[:] = [x for x in hist if x["t"] != t][-167:] + [snap]
    return {"hist": hist[-168:]} if hist else None


def persistent_walls(hist: list, price: float, look: int = 24, min_h: int = 4) -> list:
    """Стіни заявок, що стоять у книзі годинами (а не з'являються і зникають — так часто блефують).
    Кошики по 0.2% ціни; «важкий» кошик — серед найбільших 2% у знімку і щонайменше в 4× більший за медіану."""
    if not hist:
        return []
    step = price * 0.002
    snaps = hist[-look:]
    heavy = []
    for sn in snaps:
        vals = np.array([v for _, v in sn["b"]], float)
        if vals.size < 20:
            heavy.append({})
            continue
        thr = max(np.percentile(vals, 98), 4 * np.median(vals))
        agg: dict = {}
        for px, v in sn["b"]:
            k = round(px / step)
            agg[k] = agg.get(k, 0.0) + v
        heavy.append({k: v for k, v in agg.items() if v >= thr})
    last = heavy[-1]
    out = []
    for k, usd in last.items():
        h, miss, i = 0, 0, len(heavy) - 1
        while i >= 0 and miss <= 1:
            hv = heavy[i]
            if any(kk in hv for kk in (k - 1, k, k + 1)):
                h += 1
                miss = 0
            else:
                miss += 1
            i -= 1
        if h >= min_h:
            out.append({"p": _r(k * step), "usd": round(usd), "hours": h})
    return sorted(out, key=lambda x: -x["usd"])[:6]


def mark_walls(up: list, dn: list, pw: list, price: float) -> tuple[list, list]:
    def tag(lst):
        res = []
        for lv, w in lst:
            if "стіна" in w:
                for x in pw:
                    if abs(x["p"] - lv) <= price * 0.003:
                        w = w + f"; стоїть у книзі вже {x['hours']} год — не схожа на блеф"
                        break
            res.append((lv, w))
        return res
    return tag(up), tag(dn)


def ai_track(state: dict, sym: str) -> str:
    """Короткий підсумок власних минулих сценаріїв для промпту — щоб ШІ вчився на помилках."""
    done = [x for x in state.get("lv_log", []) if x["sym"] == sym and x.get("res")]
    if len(done) < 3:
        return ""
    ok = sum(1 for x in done if x["ok"])
    miss = [x for x in done if not x["ok"]][-3:]
    txt = f"lean correct {ok} of {len(done)}"
    if miss:
        txt += "; recent misses: " + "; ".join(f"said {x['lean']}, actually {x['res']}" for x in miss)
    return txt + ". Adjust if you have been biased."


def ai_log(state: dict, sym: str, price: float, sc: dict):
    try:
        ut = float(str(sc.get("up_target")).replace(" ", "").replace(",", ""))
        dt = float(str(sc.get("down_target")).replace(" ", "").replace(",", ""))
    except (TypeError, ValueError):
        return
    m = re.match(r"\s*(up|down|neutral)", str(sc.get("lean") or ""), re.I)
    if not (dt < price < ut) or not m:
        return
    sc["lean"] = m.group(1).lower()
    lg = state.setdefault("lv_log", [])
    lg.append({"sym": sym, "ts": int(time.time()), "p": _r(price), "lean": sc["lean"], "ut": _r(ut), "dt": _r(dt)})
    del lg[:-400]


def ai_score(state: dict):
    """Через 3 дні перевіряє: яку ціль ціна зачепила першою (або жодну) — і чи вгадав ШІ."""
    todo = [x for x in state.get("lv_log", []) if not x.get("res") and time.time() - x["ts"] > 72 * 3600]
    cache: dict = {}
    for x in todo[:30]:
        try:
            d = cache.get(x["sym"]) or ohlcv(x["sym"], "60m", "1mo")
            cache[x["sym"]] = d
        except Exception:  # noqa: BLE001
            continue
        m = (d["t"] >= x["ts"]) & (d["t"] < x["ts"] + 72 * 3600)
        if m.sum() < 24:
            continue
        res = "none"
        for hh, ll in zip(d["h"][m], d["l"][m]):
            up_, dn_ = hh >= x["ut"], ll <= x["dt"]
            if up_ and dn_:
                res = "both"
                break
            if up_ or dn_:
                res = "up" if up_ else "down"
                break
        x["res"] = res
        x["ok"] = (x["lean"] == res) or (x["lean"] == "neutral" and res == "none")


def ai_stats(state: dict) -> dict:
    done = [x for x in state.get("lv_log", []) if x.get("res") and x["res"] != "both"]
    out = {"n": len(done), "ok": sum(1 for x in done if x["ok"])}
    for sym in {x["sym"] for x in done}:
        dd = [x for x in done if x["sym"] == sym]
        out[sym] = {"n": len(dd), "ok": sum(1 for x in dd if x["ok"])}
    return out


def site_all(state: dict) -> dict:
    try:
        ai_score(state)
    except Exception as e:  # noqa: BLE001
        log(f"[levels] перевірка сценаріїв: {str(e)[:100]}")
    out = {}
    for q in SITE_ASSETS:
        try:
            x = site_payload(q, state)
            if x:
                out[q] = x
        except Exception as e:  # noqa: BLE001
            log(f"[levels] сайт {q}: {str(e)[:120]}")
    return out
