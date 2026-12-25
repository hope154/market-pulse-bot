"""Дослідження закономірностей ринку на історії (до 10 років денних свічок і 2 роки годинних).

Що перевіряємо (для кожного активу):
  1. «Магніт» ліквідності: як часто ціна доходить до невзятого максимуму/мінімуму залежно від відстані (в ATR),
     і чи частіше, ніж до випадкового рівня на тій самій відстані (тобто чи ефект справжній).
  2. Вибиття вчорашнього/тижневого екстремуму з поверненням (sweep): що буває наступного дня.
  3. Реакція на головну зону накопичення (POC): відскок чи пробій.
  4. Калібрування розмаху: як часто день/тиждень вкладається в ±ATR.
  5. Тренд: чи продовжується рух після сильних 20 днів; вище/нижче 200-денної середньої.
  6. Після дуже сильного дня (>2 ATR): продовження чи відкат.
  7. Сезонність: дні тижня.

Кожна закономірність рахується окремо на перших 70% історії і на останніх 30% («невидимих» даних).
Стійкою вважаємо лише ту, що дає однаковий за знаком ефект і там, і там, з достатньою кількістю випадків.
Результат: data/research.json — таблиці ймовірностей і список стійких закономірностей українською.
"""

import json
import math
import os
import sys
import time
from datetime import datetime, timezone

import numpy as np
import requests

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"}
ASSETS = {"BTC": "BTC-USD", "ETH": "ETH-USD", "SOL": "SOL-USD", "XRP": "XRP-USD", "NQ": "NQ=F", "ES": "ES=F",
          "GOLD": "GC=F", "OIL": "CL=F", "EURUSD": "EURUSD=X"}
NAMES = {"BTC": "BTC", "ETH": "ETH", "SOL": "SOL", "XRP": "XRP", "NQ": "Nasdaq-100", "ES": "S&P 500", "GOLD": "золото",
         "OIL": "нафта", "EURUSD": "EUR/USD"}
CRYPTO = {"BTC", "ETH", "SOL", "XRP"}
DIST_BINS = [0, 0.5, 1.0, 1.5, 2.5, 4.0]
HORIZONS = {"1d": 1, "3d": 3, "5d": 5}
OUT = os.path.join("data", "research.json")


def log(msg: str):
    print(msg, file=sys.stderr, flush=True)


def yahoo(sym: str, interval: str, rng: str) -> dict:
    for attempt in range(3):
        try:
            r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
                             params={"range": rng, "interval": interval}, headers=UA, timeout=30)
            res = r.json()["chart"]["result"][0]
            q = res["indicators"]["quote"][0]
            rows = [(t, o, h, lo, c, v or 0) for t, o, h, lo, c, v in
                    zip(res["timestamp"], q["open"], q["high"], q["low"], q["close"], q.get("volume") or [0] * len(q["close"]))
                    if None not in (o, h, lo, c) and h >= lo > 0]
            a = np.array(rows, dtype=float)
            return {"t": a[:, 0], "o": a[:, 1], "h": a[:, 2], "l": a[:, 3], "c": a[:, 4], "v": a[:, 5]}
        except Exception as e:  # noqa: BLE001
            log(f"[research] {sym} {interval}: {str(e)[:80]} (спроба {attempt + 1})")
            time.sleep(3)
    return {}


def atr_series(d: dict, n: int = 14) -> np.ndarray:
    h, lo, c = d["h"], d["l"], d["c"]
    pc = np.r_[c[0], c[:-1]]
    tr = np.maximum(h - lo, np.maximum(abs(h - pc), abs(lo - pc)))
    out = np.convolve(tr, np.ones(n) / n, mode="full")[:len(tr)]
    out[:n] = np.nan
    return out


def split_idx(n: int) -> int:
    return int(n * 0.7)


def rate(mask_hit: np.ndarray) -> tuple[float, int]:
    n = int(mask_hit.size)
    return (float(mask_hit.mean()) if n else float("nan")), n


# ---------------------------------------------------------------- 1. магніт ліквідності
def magnet(d: dict, k: int = 2, lookback: int = 60) -> dict:
    """Денні свічки: для кожного дня беремо найближчий невзятий swing-екстремум (фрактал k) за lookback днів,
    міряємо відстань в ATR і чи дійде ціна до нього за 1/3/5 днів. Базова лінія — випадковий рівень на тій самій
    відстані (те саме, але без вимоги, щоб там був екстремум) = просто «чи пройде ціна стільки ATR»."""
    h, lo, c = d["h"], d["l"], d["c"]
    a = atr_series(d)
    n = len(c)
    is_hi = np.zeros(n, bool)
    is_lo = np.zeros(n, bool)
    for i in range(k, n - k):
        is_hi[i] = h[i] == h[i - k:i + k + 1].max()
        is_lo[i] = lo[i] == lo[i - k:i + k + 1].min()
    recs = []  # (i, side, dist_atr, reached{H}, base_reached{H})
    for i in range(lookback, n - 5):
        if not np.isfinite(a[i]) or a[i] <= 0:
            continue
        # невзяті максимуми над ціною: фрактал у вікні, після якого high ще не перевищував його (до дня i включно)
        for side in ("up", "dn"):
            best = None
            for j in range(i - lookback, i - k):
                if side == "up" and is_hi[j]:
                    lv = h[j]
                    if lv > c[i] and h[j + 1:i + 1].max() < lv:
                        if best is None or lv < best:
                            best = lv
                elif side == "dn" and is_lo[j]:
                    lv = lo[j]
                    if lv < c[i] and lo[j + 1:i + 1].min() > lv:
                        if best is None or lv > best:
                            best = lv
            if best is None:
                continue
            dist = abs(best - c[i]) / a[i]
            if dist >= DIST_BINS[-1]:
                continue
            reached = {}
            for hz, m in HORIZONS.items():
                fut_h, fut_l = h[i + 1:i + 1 + m], lo[i + 1:i + 1 + m]
                reached[hz] = bool(fut_h.max() >= best) if side == "up" else bool(fut_l.min() <= best)
            recs.append((i, side, dist, reached))
    # базова лінія: для кожного дня і кожної відстані — чи пройшла ціна стільки ATR вгору/вниз
    base = []
    for i in range(lookback, n - 5):
        if not np.isfinite(a[i]) or a[i] <= 0:
            continue
        for side in ("up", "dn"):
            for dist in (0.25, 0.75, 1.25, 2.0, 3.25):
                lv = c[i] + dist * a[i] * (1 if side == "up" else -1)
                rr = {}
                for hz, m in HORIZONS.items():
                    rr[hz] = bool(h[i + 1:i + 1 + m].max() >= lv) if side == "up" else bool(lo[i + 1:i + 1 + m].min() <= lv)
                base.append((i, side, dist, rr))
    cut = split_idx(n)

    def table(rows):
        out = {}
        for b in range(len(DIST_BINS) - 1):
            lo_, hi_ = DIST_BINS[b], DIST_BINS[b + 1]
            sel = [r for r in rows if lo_ <= r[2] < hi_]
            key = f"{lo_}-{hi_}"
            out[key] = {}
            for hz in HORIZONS:
                ins = np.array([r[3][hz] for r in sel if r[0] < cut])
                oos = np.array([r[3][hz] for r in sel if r[0] >= cut])
                al = np.array([r[3][hz] for r in sel])
                out[key][hz] = {"p": round(float(al.mean()), 3) if al.size else None, "n": int(al.size),
                                "p_in": round(float(ins.mean()), 3) if ins.size else None,
                                "p_oos": round(float(oos.mean()), 3) if oos.size else None}
        return out
    return {"swing": table(recs), "base": table(base)}


# ---------------------------------------------------------------- 2. вибиття екстремуму з поверненням
def sweeps(d: dict) -> dict:
    o, h, lo, c = d["o"], d["h"], d["l"], d["c"]
    n = len(c)
    nxt = np.r_[c[1:] / c[:-1] - 1, np.nan] * 100  # дохідність наступного дня, %
    cut = split_idx(n)
    res = {}
    for name, cond in (
        ("pdh_reject", lambda i: h[i] > h[i - 1] and c[i] < h[i - 1]),   # вибив вчорашній максимум і закрився нижче
        ("pdl_reject", lambda i: lo[i] < lo[i - 1] and c[i] > lo[i - 1]),  # вибив мінімум і закрився вище
        ("pdh_break", lambda i: c[i] > h[i - 1]),                          # закрився вище вчорашнього максимуму
        ("pdl_break", lambda i: c[i] < lo[i - 1]),
    ):
        idx = np.array([i for i in range(1, n - 1) if cond(i)])
        if idx.size < 20:
            continue
        r = nxt[idx]
        base = nxt[1:n - 1]

        def st(sel, b):
            if not sel.size:
                return None
            return {"up": round(float((sel > 0).mean()), 3), "avg": round(float(sel.mean()), 3), "n": int(sel.size),
                    "base_up": round(float((b > 0).mean()), 3), "base_avg": round(float(b.mean()), 3)}
        res[name] = {"all": st(r, base), "in": st(nxt[idx[idx < cut]], nxt[1:cut]),
                     "oos": st(nxt[idx[idx >= cut]], nxt[cut:n - 1])}
    return res


# ---------------------------------------------------------------- 3. реакція на POC (годинні дані)
def poc_reaction(hd: dict, window: int = 24 * 30, step: int = 24) -> dict:
    h, lo, c, v = hd["h"], hd["l"], hd["c"], hd["v"]
    n = len(c)
    if n < window + 100:
        return {}
    use_vol = v.sum() > 0
    recs = []
    for s in range(window, n - 24, step):
        seg_h, seg_l, seg_v = h[s - window:s], lo[s - window:s], v[s - window:s]
        edges = np.linspace(seg_l.min(), seg_h.max(), 71)
        prof = np.zeros(70)
        for hh, ll, vv in zip(seg_h, seg_l, seg_v):
            a_ = max(0, int(np.searchsorted(edges, ll) - 1))
            b_ = max(a_, min(69, int(np.searchsorted(edges, hh) - 1)))
            prof[a_:b_ + 1] += (vv if use_vol else 1.0) / (b_ - a_ + 1)
        i = int(prof.argmax())
        poc = (edges[i] + edges[i + 1]) / 2
        tr = np.mean(seg_h[-24 * 14:] - seg_l[-24 * 14:]) * 4  # ~денний ATR з годинних (грубо)
        price = c[s - 1]
        # дивимось наступні 24 год: чи торкнеться POC; якщо так — відскок (через 12 год після дотику ціна з того ж боку
        # на ≥0.3 ATR) чи пробій (з іншого боку на ≥0.3 ATR)
        side = 1 if price > poc else -1
        fut_l, fut_h, fut_c = lo[s:s + 24], h[s:s + 24], c[s:s + 36] if s + 36 <= n else c[s:]
        touch = np.where((fut_l <= poc) & (fut_h >= poc))[0]
        if not touch.size or abs(price - poc) < 0.2 * tr:
            continue
        t0 = touch[0]
        after = fut_c[min(t0 + 12, len(fut_c) - 1)]
        d_ = (after - poc) * side / tr
        recs.append((s, "bounce" if d_ >= 0.3 else "break" if d_ <= -0.3 else "chop"))
    if not recs:
        return {}
    cut = split_idx(n)

    def st(rr):
        if not rr:
            return None
        k = [r[1] for r in rr]
        return {"bounce": round(k.count("bounce") / len(k), 3), "break": round(k.count("break") / len(k), 3), "n": len(k)}
    return {"all": st(recs), "in": st([r for r in recs if r[0] < cut]), "oos": st([r for r in recs if r[0] >= cut])}


# ---------------------------------------------------------------- 4–7
def range_calib(d: dict) -> dict:
    h, lo, c = d["h"], d["l"], d["c"]
    a = atr_series(d)
    ok_d, ok_w = [], []
    for i in range(20, len(c) - 5):
        if not np.isfinite(a[i]):
            continue
        ok_d.append(h[i + 1] <= c[i] + a[i] and lo[i + 1] >= c[i] - a[i])
        w = a[i] * math.sqrt(5)
        ok_w.append(h[i + 1:i + 6].max() <= c[i] + w and lo[i + 1:i + 6].min() >= c[i] - w)
    return {"day_inside": round(float(np.mean(ok_d)), 3), "week_inside": round(float(np.mean(ok_w)), 3), "n": len(ok_d)}


def trend(d: dict) -> dict:
    c = d["c"]
    n = len(c)
    cut = split_idx(n)
    out = {}
    r20 = np.full(n, np.nan)
    r20[20:] = c[20:] / c[:-20] - 1
    f5 = np.full(n, np.nan)
    f5[:-5] = c[5:] / c[:-5] - 1
    ma200 = np.full(n, np.nan)
    if n > 200:
        cs = np.cumsum(c)
        ma200[199:] = (cs[199:] - np.r_[0, cs[:-200]]) / 200
    f20 = np.full(n, np.nan)
    f20[:-20] = c[20:] / c[:-20] - 1

    def st(x, idx):
        x = x[idx]
        x = x[np.isfinite(x)]
        return {"up": round(float((x > 0).mean()), 3), "avg": round(float(x.mean() * 100), 3), "n": int(x.size)} if x.size >= 20 else None
    allidx = np.arange(n)
    for name, mask, fwd in (("strong20_up", r20 > np.nanpercentile(r20, 80), f5), ("strong20_dn", r20 < np.nanpercentile(r20, 20), f5),
                            ("above_ma200", c > ma200, f20), ("below_ma200", c < ma200, f20)):
        m = mask & np.isfinite(fwd)
        out[name] = {"all": st(fwd, allidx[m]), "in": st(fwd, allidx[m & (allidx < cut)]),
                     "oos": st(fwd, allidx[m & (allidx >= cut)]), "base": st(fwd, allidx[np.isfinite(fwd)])}
    return out


def big_day(d: dict) -> dict:
    o, c = d["o"], d["c"]
    a = atr_series(d)
    n = len(c)
    cut = split_idx(n)
    r = np.r_[np.nan, c[1:] / c[:-1] - 1]
    nxt = np.r_[c[1:] / c[:-1] - 1, np.nan]
    out = {}
    for name, sgn in (("big_up", 1), ("big_dn", -1)):
        idx = np.array([i for i in range(20, n - 1) if np.isfinite(a[i - 1]) and sgn * (c[i] - c[i - 1]) > 2 * a[i - 1]])
        if idx.size < 15:
            continue

        def st(ii):
            x = nxt[ii]
            return {"cont": round(float((np.sign(x) == sgn).mean()), 3), "avg": round(float(x.mean() * 100), 3), "n": int(ii.size)} if ii.size else None
        out[name] = {"all": st(idx), "in": st(idx[idx < cut]), "oos": st(idx[idx >= cut])}
    return out


def weekdays(d: dict) -> dict:
    c, t = d["c"], d["t"]
    r = np.r_[np.nan, c[1:] / c[:-1] - 1] * 100
    wd = np.array([datetime.fromtimestamp(x, timezone.utc).weekday() for x in t])
    n = len(c)
    cut = split_idx(n)
    out = {}
    for w in range(7):
        m = (wd == w) & np.isfinite(r)
        if m.sum() < 30:
            continue
        idx = np.arange(n)
        out[str(w)] = {"avg": round(float(r[m].mean()), 3), "up": round(float((r[m] > 0).mean()), 3), "n": int(m.sum()),
                       "avg_in": round(float(r[m & (idx < cut)].mean()), 3), "avg_oos": round(float(r[m & (idx >= cut)].mean()), 3),
                       "up_in": round(float((r[m & (idx < cut)] > 0).mean()), 3), "up_oos": round(float((r[m & (idx >= cut)] > 0).mean()), 3)}
    return out


# ---------------------------------------------------------------- стійкі закономірності -> текст
WD = ["понеділок", "вівторок", "середа", "четвер", "п'ятниця", "субота", "неділя"]


def findings(code: str, R: dict) -> list[str]:
    nm = NAMES[code]
    out = []
    mg = R.get("magnet") or {}
    for b in ("0.5-1.0", "1.0-1.5"):
        s, bs = (mg.get("swing") or {}).get(b, {}).get("3d"), (mg.get("base") or {}).get(b, {}).get("3d")
        if s and bs and s["n"] >= 40 and s["p_in"] is not None and s["p_oos"] is not None and bs["p"]:
            lift_in, lift_oos = s["p_in"] - bs["p_in"], s["p_oos"] - bs["p_oos"]
            if lift_in > 0.04 and lift_oos > 0.04:
                out.append(f"{nm}: до невзятого максимуму/мінімуму на відстані {b.replace('-', '–')} ATR ціна доходить за 3 дні "
                           f"в {s['p']:.0%} випадків — частіше, ніж до звичайного рівня на тій самій відстані ({bs['p']:.0%}). "
                           "Ефект «магніту» ліквідності підтверджується.")
            elif lift_in < -0.04 and lift_oos < -0.04:
                out.append(f"{nm}: невзяті екстремуми на відстані {b.replace('-', '–')} ATR «відштовхують» — ціна доходить до них "
                           f"рідше ({s['p']:.0%}), ніж до звичайного рівня ({bs['p']:.0%}).")
    sw = R.get("sweeps") or {}
    for key, txt in (("pdh_reject", "вибила вчорашній максимум і закрилась нижче"), ("pdl_reject", "вибила вчорашній мінімум і закрилась вище")):
        x = sw.get(key) or {}
        i, o, a = x.get("in"), x.get("oos"), x.get("all")
        if i and o and a and i["n"] >= 30 and o["n"] >= 15:
            ei, eo = i["up"] - i["base_up"], o["up"] - o["base_up"]
            if max(abs(ei), abs(eo)) > 0.12:
                log(f"[research] {code} {key}: підозріло сильний ефект ({ei:+.2f}/{eo:+.2f}) — ймовірно, особливість даних, пропускаю")
                continue
            if abs(ei) > 0.04 and abs(eo) > 0.04 and ei * eo > 0:
                d = "росте" if ei > 0 else "падає"
                out.append(f"{nm}: якщо за день ціна {txt}, наступного дня вона частіше {d} "
                           f"({max(a['up'], 1 - a['up']):.0%} випадків проти звичайних {max(a['base_up'], 1 - a['base_up']):.0%}, n={a['n']}).")
    pr = R.get("poc") or {}
    if pr.get("in") and pr.get("oos") and pr["all"]["n"] >= 40:
        i, o = pr["in"], pr["oos"]
        if (i["bounce"] - i["break"]) * (o["bounce"] - o["break"]) > 0 and abs(i["bounce"] - i["break"]) > 0.08:
            w = "відскакує від неї" if i["bounce"] > i["break"] else "пробиває її"
            out.append(f"{nm}: торкнувшись головної зони накопичення (POC за 30 днів), ціна частіше {w} "
                       f"(відскок {pr['all']['bounce']:.0%}, пробій {pr['all']['break']:.0%}, n={pr['all']['n']}).")
    tr = R.get("trend") or {}
    for key, txt, fw in (("strong20_up", "після дуже сильних 20 днів росту", "5 днів"), ("strong20_dn", "після дуже сильних 20 днів падіння", "5 днів"),
                         ("above_ma200", "коли ціна вище 200-денної середньої", "20 днів"), ("below_ma200", "коли ціна нижче 200-денної середньої", "20 днів")):
        x = tr.get(key) or {}
        i, o, a, b = x.get("in"), x.get("oos"), x.get("all"), x.get("base")
        if i and o and a and b and i["n"] >= 30 and o["n"] >= 15:
            ei, eo = i["up"] - b["up"], o["up"] - b["up"]
            if abs(ei) > 0.05 and abs(eo) > 0.05 and ei * eo > 0:
                out.append(f"{nm}: {txt} ціна через {fw} була вищою лише в {a['up']:.0%} випадків (звичайно {b['up']:.0%})."
                           if ei < 0 else f"{nm}: {txt} ціна через {fw} була вищою в {a['up']:.0%} випадків (звичайно {b['up']:.0%}).")
    bd = R.get("big_day") or {}
    for key, txt in (("big_up", "дуже сильного дня росту (>2 ATR)"), ("big_dn", "дуже сильного дня падіння (>2 ATR)")):
        x = bd.get(key) or {}
        i, o, a = x.get("in"), x.get("oos"), x.get("all")
        if i and o and a and a["n"] >= 20 and o["n"] >= 6 and (i["cont"] - 0.5) * (o["cont"] - 0.5) > 0 and abs(i["cont"] - 0.5) > 0.08:
            w = "продовжувався" if i["cont"] > 0.5 else "відкочувався"
            out.append(f"{nm}: після {txt} наступного дня рух частіше {w} ({max(a['cont'], 1 - a['cont']):.0%}, n={a['n']}).")
    rc = R.get("range") or {}
    if rc.get("n"):
        out.append(f"{nm}: наступний день вкладається в ±1 ATR у {rc['day_inside']:.0%} випадків, тиждень у ±ATR·√5 — у {rc['week_inside']:.0%}.")
    wd = R.get("weekdays") or {}
    base_up = sum(x["up"] * x["n"] for x in wd.values()) / max(1, sum(x["n"] for x in wd.values()))
    for w, x in wd.items():
        if x["n"] >= 150 and abs(x["up"] - base_up) >= 0.05 and x.get("up_in") and x.get("up_oos") and \
                (x["up_in"] - base_up) * (x["up_oos"] - base_up) > 0 and min(abs(x["up_in"] - base_up), abs(x["up_oos"] - base_up)) >= 0.04:
            out.append(f"{nm}: {WD[int(w)]} — день росту в {x['up']:.0%} випадків проти звичайних {base_up:.0%} (n={x['n']}).")
    return out


def run() -> dict:
    res = {"updated": int(time.time()), "assets": {}, "findings": {}}
    for code, sym in ASSETS.items():
        t0 = time.time()
        d = yahoo(sym, "1d", "10y")
        hd = yahoo(sym, "60m", "730d")
        if not d or len(d["c"]) < 300:
            log(f"[research] {code}: мало даних")
            continue
        R = {"years": round((d["t"][-1] - d["t"][0]) / 31557600, 1), "days": int(len(d["c"]))}
        for name, fn, arg in (("magnet", magnet, d), ("sweeps", sweeps, d), ("range", range_calib, d), ("trend", trend, d),
                              ("big_day", big_day, d), ("weekdays", weekdays, d), ("poc", poc_reaction, hd)):
            try:
                R[name] = fn(arg) if arg else {}
            except Exception as e:  # noqa: BLE001
                log(f"[research] {code} {name}: {str(e)[:120]}")
        res["assets"][code] = R
        res["findings"][code] = findings(code, R)
        log(f"[research] {code}: {R['years']} р. історії, закономірностей {len(res['findings'][code])}, {time.time() - t0:.0f} с")
    return res


def playbook(res: dict) -> str:
    """Короткий підсумок досліджень для людини (Opus 5.6), лише з перевірених фактів."""
    try:
        import ai
    except Exception:  # noqa: BLE001
        return ""
    facts = "\n".join(f"- {f}" for fs in res["findings"].values() for f in fs)
    if not facts:
        return ""
    prompt = ("Ось закономірності, які підтвердились на історії ринку (перевірені окремо на старих і нових даних):\n"
              f"{facts}\n\nНапиши українською короткий «довідник трейдера» для звичайних людей: 5–8 пунктів, що з цього "
              "найважливіше і як це читати при аналізі рівнів. Чесно зазнач, що закономірності — це ймовірності, а не "
              "гарантії, і що минулі результати не гарантують майбутніх. Без порад купувати/продавати. Без вигаданих цифр.")
    try:
        txt, _ = ai.ask(prompt, ai.TOP, 2500, effort="medium")
        return txt.strip()
    except Exception as e:  # noqa: BLE001
        log(f"[research] playbook: {str(e)[:120]}")
        return ""


if __name__ == "__main__":
    t = time.time()
    r = run()
    r["playbook"] = playbook(r)
    os.makedirs("data", exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(r, f, ensure_ascii=False)
    log(f"[research] готово за {time.time() - t:.0f} с; активів {len(r['assets'])}, "
        f"закономірностей {sum(len(v) for v in r['findings'].values())}")
    for code, fs in r["findings"].items():
        for x in fs:
            print(f"{code}: {x}")
