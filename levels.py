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
    from card import INK, PAPER, font

    S = 2
    W, H = 1280 * S, 820 * S
    L, R, T, B = 40 * S, 230 * S, 110 * S, 60 * S
    im = Image.new("RGB", (W, H), PAPER)
    d = ImageDraw.Draw(im)
    h4 = r["h4"]
    n = min(len(h4["c"]), 120)
    o, hi, lo, c = (h4[k][-n:] for k in ("o", "h", "l", "c"))
    levels = [lv for lv, _ in up + dn] + [r["price"]]
    ymin = min(lo.min(), min(levels)) - r["atr_d"] * 0.2
    ymax = max(hi.max(), max(levels)) + r["atr_d"] * 0.2

    def y(p):
        return T + (ymax - p) / (ymax - ymin) * (H - T - B)
    cw = (W - L - R) / n
    # зони накопичення
    for z in r["vp"]["hvn"]:
        d.rectangle([L, y(z["hi"]), W - R, y(z["lo"])], fill=(232, 232, 226))
    va = r["vp"]["va"]
    d.line([L, y(r["vp"]["poc"]), W - R, y(r["vp"]["poc"])], fill=(170, 170, 160), width=2 * S)
    # свічки
    for i in range(n):
        x = L + i * cw + cw / 2
        col = (30, 140, 80) if c[i] >= o[i] else (200, 50, 50)
        d.line([x, y(hi[i]), x, y(lo[i])], fill=col, width=max(1, int(S)))
        top, bot = y(max(o[i], c[i])), y(min(o[i], c[i]))
        d.rectangle([x - cw * 0.32, top, x + cw * 0.32, max(bot, top + S)], fill=col)
    # рівні
    f = font(15 * S, True)
    fs = font(13 * S)

    def dashed(yy, col):
        x = L
        while x < W - R:
            d.line([x, yy, min(x + 12 * S, W - R), yy], fill=col, width=2 * S)
            x += 20 * S
    def tag(why: str) -> str:
        for k, v in (("стіна продажу", "стіна продажу"), ("стіна купівлі", "стіна купівлі"), ("рівні вершини", "рівні вершини"),
                     ("рівні дна", "рівні дна"), ("невзятий", "стопи"), ("накопичення", "накопичення"),
                     ("вчорашній", "вчора"), ("тижня", "тиждень")):
            if k in why:
                return v
        return ""
    # підписи цін справа: розсуваємо, щоб не накладались (мін. 22 px), з урахуванням поточної ціни
    items = [(y(lv), lv, why, (200, 50, 50)) for lv, why in up] + [(y(lv), lv, why, (30, 140, 80)) for lv, why in dn]
    ys = sorted([yy for yy, *_ in items] + [y(r["price"])])
    placed: dict = {}
    gap = 22 * S
    pos = []
    for yy in ys:
        pos.append(max(yy, pos[-1] + gap) if pos else yy)
    for yy, py in zip(ys, pos):
        placed.setdefault(round(yy, 3), py)
    for lst, col in ((up, (200, 50, 50)), (dn, (30, 140, 80))):
        for lv, why in lst:
            dashed(y(lv), col)
            d.text((W - R + 10 * S, placed.get(round(y(lv), 3), y(lv)) - 9 * S), fmt(r["sym"], lv), font=f, fill=col)
            tg_ = tag(why)
            if tg_:
                tw = d.textlength(tg_, font=fs)
                d.rectangle([W - R - tw - 14 * S, y(lv) - 22 * S, W - R - 4 * S, y(lv) - 4 * S], fill=PAPER)
                d.text((W - R - tw - 9 * S, y(lv) - 21 * S), tg_, font=fs, fill=col)
    yp = y(r["price"])
    d.line([L, yp, W - R, yp], fill=INK, width=2 * S)
    d.rectangle([W - R + 4 * S, yp - 13 * S, W - 8 * S, yp + 13 * S], fill=INK)
    d.text((W - R + 10 * S, yp - 10 * S), fmt(r["sym"], r["price"]), font=f, fill=PAPER)
    # шапка
    d.text((L, 26 * S), f"{label(r['sym'])} · РІВНІ Й ЛІКВІДНІСТЬ", font=font(30 * S, True), fill=INK)
    d.text((L, 68 * S), f"4-годинні свічки · {datetime.now(BERLIN):%d.%m %H:%M} Берлін · FGuide", font=fs, fill=(120, 120, 120))
    lg = [((232, 232, 226), "зона накопичення"), ((200, 50, 50), "ліквідність / ціль вгорі"),
          ((30, 140, 80), "ліквідність / ціль внизу")]
    x = L
    yy = H - B + 18 * S
    for col, txt in lg:
        d.rectangle([x, yy, x + 22 * S, yy + 14 * S], fill=col)
        d.text((x + 30 * S, yy - 2 * S), txt, font=fs, fill=INK)
        x += 300 * S
    im = im.resize((W // S, H // S), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


# ---------------------------------------------------------------- текст + сценарії з новинами
def scenarios_ai(r: dict, up: list, dn: list, models: tuple | None = None) -> dict:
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
                mem_lines.append(f"{fmt(sym, p_)}: P(reach 72h)={zm.get('touch', 0):.0%}, such zones held price {zm.get('hold', 0):.0%} of touches")
        if mem_lines:
            lv += "\nBot memory (backtest of these zone types on years of hourly data): " + "; ".join(mem_lines)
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
              f"Headlines: {' | '.join(heads) or '-'}\nUpcoming US events (3 days): {'; '.join(evs) or 'none'}\n\n"
              "Ти аналітик для звичайних людей. Українською, просто, без жаргону. Де доречно, спирайся на історичні ймовірності й закономірності вище (вони перевірені). НЕ давай порад купувати чи продавати, "
              "не називай точок входу, стопів чи тейків — лише що може статися з ціною і чому. Спирайся лише на ці дані.\n"
              'Відповідай ЛИШЕ JSON: {"context": "<1-2 речення: де ціна зараз відносно зон і що кажуть новини>", '
              '"up": "<сценарій росту: який рівень ліквідності найімовірніше «притягне» ціну і що для цього має статися>", '
              '"down": "<сценарій падіння так само>", "news": "<яка новина/подія найближчими днями може штовхнути ціну до '
              'одного з рівнів, або що важливих немає>"} — кожне поле до 300 символів.')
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
    ai = scenarios_ai(r, up, dn)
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
            bits.append(f"такі зони втримували ціну в {zm['hold']:.0%}")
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
    if ai.get("up") or ai.get("down"):
        lines.append("🧭 <b>Сценарії</b>\n" + "\n".join(
            f"{e} {html.escape(ai[k], quote=False)}" for k, e in (("up", "↗"), ("down", "↘")) if ai.get(k)))
    if ai.get("news"):
        lines.append("📰 " + html.escape(ai["news"], quote=False))
    lines.append("<i>Ліквідність — місця, де накопичились стоп-ордери (за невзятими максимумами й мінімумами) і великі "
                 "заявки. Ціна часто тягнеться до них, але не зобов'язана. Не фінпорада.</i>")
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


def context(r: dict) -> dict:
    """Контекст моменту — так само, як під час навчання пам'яті."""
    import memory

    h1 = r["h1"]
    _, ctx = memory.zones_at(h1, len(h1["c"]))
    return ctx


def zone_memory(r: dict, lv: float, why: str, ctx: dict | None) -> dict:
    """{'touch': P(дійде за 72 год), 'hold': як часто такі зони втримували ціну, 'n': на скількох випадках}."""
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
    z = {"type": t, "lv": lv, "side": 1 if lv > r["price"] else -1, "dist": abs(lv - r["price"]) / r["atr_d"],
         "touches": touches, "w": 0.0}
    crypto = r["sym"].endswith("-USD")
    if m.get("touch"):
        f = np.array(memory.features(z, ctx, crypto))
        out["touch"] = float(memory.predict(np.array(m["touch"]["w"]), f[None, :])[0])
    code = SYM2CODE.get(r["sym"])
    tabs = [((mem().get("assets") or {}).get(code) or {}).get(k, {}).get(t) for k in ("table", "table_oos")] if code else []
    tabs = [x for x in tabs if x and x.get("hold") is not None]
    if tabs:
        out["hold"] = sum(x["hold"] for x in tabs) / len(tabs)
        out["n"] = tabs[0]["n_touch"]
    elif t:  # невідомий актив — середнє по всіх
        hs = [((v.get("table") or {}).get(t) or {}).get("hold") for v in (mem().get("assets") or {}).values()]
        hs = [x for x in hs if x is not None]
        if hs:
            out["hold"] = sum(hs) / len(hs)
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
            "hold": round(zm["hold"], 3) if zm.get("hold") is not None else None}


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
    h4 = r["h4"]
    n = min(len(h4["c"]), 120)
    cache = state.setdefault("lv_ai", {})
    hit = cache.get(sym) or {}
    if time.time() - hit.get("ts", 0) > AI_EVERY or not hit.get("ai"):
        models = (ai.SMART, ai.FAST) if q in SITE_SMART else (ai.FAST,)
        sc = scenarios_ai(r, up, dn, models)
        if sc:
            hit = {"ts": time.time(), "ai": sc}
            cache[sym] = hit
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
        "candles": [[int(h4["t"][-n:][i]), _r(h4["o"][-n:][i]), _r(h4["h"][-n:][i]), _r(h4["l"][-n:][i]),
                     _r(h4["c"][-n:][i])] for i in range(n)],
        "ai": hit.get("ai") or {}, "ai_ts": int(hit.get("ts", 0)), "ts": int(time.time()),
    }


def site_all(state: dict) -> dict:
    out = {}
    for q in SITE_ASSETS:
        try:
            x = site_payload(q, state)
            if x:
                out[q] = x
        except Exception as e:  # noqa: BLE001
            log(f"[levels] сайт {q}: {str(e)[:120]}")
    return out
