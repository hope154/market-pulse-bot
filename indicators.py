"""Просунуті індикатори з чесною перевіркою на історії.

Кожен індикатор спершу перевіряється на роках годинних даних (крипта — 8.5 р. Binance, решта — ~2.4 р. Yahoo):
його результат порівнюється з контрольною групою (дзеркальний рівень на тій самій відстані або базова частота),
окремо на старій (70%) і новій (30%) частині історії. Показуємо лише те, що стабільно краще за контроль.

  python indicators.py   — дослідження → data/indicators.json (запускається щонеділі разом із пам'яттю)
"""
from __future__ import annotations

import json
import math
import os
import time

import numpy as np
import requests

import memory
from design import log

OUT = os.path.join("data", "indicators.json")
H72, H48, H24 = 72, 48, 24
NAMES = {"npoc": "Невідпрацьовані POC", "fvg": "Імбаланси (FVG)", "avwap_w": "VWAP від початку тижня",
         "avwap_m": "VWAP від початку місяця", "bos": "Злам структури (BOS)", "choch": "Зміна характеру (CHoCH)",
         "squeeze": "Стиснення волатильності", "rsi_div": "Дивергенції RSI", "cvd_div": "Дивергенції CVD",
         "corr_gap": "Розриви кореляцій"}


def fp(x: float) -> str:
    """Ціна для людини: 48 485 · 81.25 · 1.0704."""
    x = float(x)
    if abs(x) >= 1000:
        return f"{x:,.0f}".replace(",", " ")
    if abs(x) >= 10:
        return f"{x:.2f}"
    return f"{x:.4f}" if abs(x) >= 0.1 else f"{x:.6f}"


# ------------------------------------------------------------------ базові розрахунки
def atr_daily_series(h1: dict) -> np.ndarray:
    """Денний ATR(14), протягнутий на кожну годину (лише минулі дні — без зазирання в майбутнє)."""
    d = memory.daily_fast(h1)
    tr = np.r_[d["h"][0] - d["l"][0], np.maximum(d["h"][1:] - d["l"][1:],
               np.maximum(abs(d["h"][1:] - d["c"][:-1]), abs(d["l"][1:] - d["c"][:-1])))]
    a = np.convolve(tr, np.ones(14) / 14, mode="full")[:len(tr)]
    a[:14] = np.cumsum(tr)[:14] / np.arange(1, 15)
    day = (h1["t"] // 86400).astype(np.int64)
    dk = (d["t"] // 86400).astype(np.int64)
    idx = np.searchsorted(dk, day) - 1  # попередній завершений день
    return np.where(idx >= 0, a[np.maximum(idx, 0)], a[0])


def rsi(c: np.ndarray, n: int = 14) -> np.ndarray:
    d = np.diff(c, prepend=c[0])
    up, dn = np.maximum(d, 0), np.maximum(-d, 0)
    au, ad = np.zeros_like(c), np.zeros_like(c)
    au[n], ad[n] = up[1:n + 1].mean(), dn[1:n + 1].mean()
    for i in range(n + 1, len(c)):
        au[i] = (au[i - 1] * (n - 1) + up[i]) / n
        ad[i] = (ad[i - 1] * (n - 1) + dn[i]) / n
    rs = np.divide(au, ad, out=np.full_like(au, np.inf), where=ad > 0)
    out = 100 - 100 / (1 + rs)
    out[:n] = 50
    return out


def bb_width(c: np.ndarray, n: int = 20) -> np.ndarray:
    w = np.full(len(c), np.nan)
    cs, cs2 = np.cumsum(np.r_[0, c]), np.cumsum(np.r_[0, c * c])
    m = (cs[n:] - cs[:-n]) / n
    v = np.maximum((cs2[n:] - cs2[:-n]) / n - m * m, 0)
    w[n - 1:] = 4 * np.sqrt(v) / m
    return w


def swings(h: np.ndarray, lo: np.ndarray, k: int = 3) -> tuple[list, list]:
    """Фрактальні вершини й доньї: (індекс, ціна); підтверджуються через k свічок."""
    hi_, lo_ = [], []
    for i in range(k, len(h) - k):
        if h[i] == h[i - k:i + k + 1].max():
            hi_.append(i)
        if lo[i] == lo[i - k:i + k + 1].min():
            lo_.append(i)
    return hi_, lo_


def first_hit(h1: dict, s: int, up: float, dn: float, n: int = H72) -> int:
    """Що ціна зачепила першою після s: +1 — up, −1 — dn, 0 — нічого за n год."""
    H, L = h1["h"][s:s + n], h1["l"][s:s + n]
    a = np.where(H >= up)[0]
    b = np.where(L <= dn)[0]
    ia = a[0] if a.size else 10 ** 9
    ib = b[0] if b.size else 10 ** 9
    if ia == ib == 10 ** 9:
        return 0
    return 1 if ia < ib else -1


def reach(h1: dict, s: int, lv: float, n: int = H72) -> bool:
    H, L = h1["h"][s:s + n], h1["l"][s:s + n]
    return bool(H.size and L.min() <= lv <= H.max())


def day_pocs(h1: dict, a_d: np.ndarray) -> list:
    """POC кожного дня: ціна з найбільшим об'ємом (кошики по 0.1 ATR). (кінцевий індекс дня, poc)."""
    day = (h1["t"] // 86400).astype(np.int64)
    _, start = np.unique(day, return_index=True)
    ends = np.r_[start[1:], len(day)]
    out = []
    for s, e in zip(start, ends):
        if e - s < 12:
            continue
        step = max(a_d[s] * 0.1, 1e-9)
        tp = (h1["h"][s:e] + h1["l"][s:e] + h1["c"][s:e]) / 3
        v = h1["v"][s:e] if h1["v"][s:e].sum() > 0 else np.ones(e - s)
        k = np.round(tp / step).astype(np.int64)
        u, inv = np.unique(k, return_inverse=True)
        out.append((e, float(u[np.argmax(np.bincount(inv, weights=v))] * step)))
    return out


def anchored_vwap(h1: dict, anchor: str) -> np.ndarray:
    """VWAP від початку тижня (пн 00:00 UTC) або місяця. Без об'єму (FX) — звичайне середнє."""
    t = h1["t"].astype(np.int64)
    if anchor == "w":
        key = (t // 86400 + 3) // 7  # 1970-01-01 — четвер; +3 → тижні з понеділка
    else:
        g = np.array([time.gmtime(x)[:2] for x in t])
        key = g[:, 0] * 12 + g[:, 1]
    tp = (h1["h"] + h1["l"] + h1["c"]) / 3
    v = h1["v"] if h1["v"].sum() > 0 else np.ones(len(t))
    v = np.where(v > 0, v, 1e-9)
    out = np.empty(len(t))
    _, start = np.unique(key, return_index=True)
    for s, e in zip(start, np.r_[start[1:], len(t)]):
        out[s:e] = np.cumsum(tp[s:e] * v[s:e]) / np.cumsum(v[s:e])
    return out


# ------------------------------------------------------------------ дослідження на історії
def _split(rows: list, key_ok: int, key_ctl: int | None = None, base: float | None = None) -> dict | None:
    """rows: (час, успіх, контроль). Ефект = частота успіху − контроль; окремо старі 70% і нові 30%."""
    if len(rows) < 60:
        return None
    rows = sorted(rows, key=lambda r: r[0])
    cut = int(len(rows) * 0.7)

    def rate(rr, k):
        return float(np.mean([r[k] for r in rr])) if rr else None
    res = {"n": len(rows), "rate": round(rate(rows, key_ok), 3)}
    if key_ctl is not None:
        res["ctl"] = round(rate(rows, key_ctl), 3)
        e_old = rate(rows[:cut], key_ok) - rate(rows[:cut], key_ctl)
        e_new = rate(rows[cut:], key_ok) - rate(rows[cut:], key_ctl)
    else:
        res["ctl"] = round(base, 3)
        e_old = rate(rows[:cut], key_ok) - base
        e_new = rate(rows[cut:], key_ok) - base
    res["eff"] = round(res["rate"] - res["ctl"], 3)
    res["eff_old"], res["eff_new"] = round(e_old, 3), round(e_new, 3)
    res["robust"] = bool(len(rows) >= 100 and abs(e_old) >= 0.03 and abs(e_new) >= 0.03 and np.sign(e_old) == np.sign(e_new))
    return res


def study(h1: dict, crypto: bool) -> dict:
    n = len(h1["c"])
    a_d = atr_daily_series(h1)
    c, H, L = h1["c"], h1["h"], h1["l"]
    out = {}

    # 1) невідпрацьовані POC: чи доходить ціна до них за 3 дні частіше, ніж до дзеркального рівня
    rows = []
    pocs = day_pocs(h1, a_d)
    for j in range(len(pocs)):
        s = pocs[j][0]
        if s + H72 >= n or s < 24 * 25:
            continue
        p = c[s - 1]
        for e, poc in pocs[max(0, j - 20):j]:
            if abs(poc - p) > 3 * a_d[s] or abs(poc - p) < 0.2 * a_d[s]:
                continue
            seg_l, seg_h = L[e:s], H[e:s]
            if seg_l.size and seg_l.min() <= poc <= seg_h.max():
                continue  # уже відпрацьований
            rows.append((s, reach(h1, s, poc), reach(h1, s, 2 * p - poc)))
    out["npoc"] = _split(rows, 1, 2)

    # 2) FVG: чи заповнюється імбаланс за 3 дні частіше, ніж дзеркальний рівень
    rows = []
    atr_h = np.convolve(H - L, np.ones(24) / 24, mode="same")
    for i in range(30, n - H72 - 2):
        if L[i + 1] > H[i - 1] and L[i + 1] - H[i - 1] >= 0.25 * atr_h[i]:
            lv = H[i - 1]
        elif H[i + 1] < L[i - 1] and L[i - 1] - H[i + 1] >= 0.25 * atr_h[i]:
            lv = L[i - 1]
        else:
            continue
        p = c[i + 1]
        rows.append((i, reach(h1, i + 2, lv), reach(h1, i + 2, 2 * p - lv)))
    out["fvg"] = _split(rows[::2], 1, 2)

    # 3) AVWAP: чи відбивається ціна від VWAP тижня/місяця частіше, ніж від рівня закриття добу тому
    for key, anc in (("avwap_w", "w"), ("avwap_m", "m")):
        vw = anchored_vwap(h1, anc)
        rows, last = [], -100
        for i in range(30, n - H48):
            lv = vw[i - 1]
            side = 1 if c[i - 7:i - 1].min() > lv + 0.15 * a_d[i] else -1 if c[i - 7:i - 1].max() < lv - 0.15 * a_d[i] else 0
            if not side or i - last < 12 or not (L[i] <= lv <= H[i]):
                continue
            last = i
            ok = first_hit(h1, i + 1, lv + 0.5 * a_d[i], lv - 0.5 * a_d[i], H48) == side
            ctl_lv = (H[i] + L[i]) / 2  # контроль: довільний рівень, якого ціна торкнулась у ту саму годину
            ctl = first_hit(h1, i + 1, ctl_lv + 0.5 * a_d[i], ctl_lv - 0.5 * a_d[i], H48) == side
            rows.append((i, ok, ctl))
        out[key] = _split(rows, 1, 2)

    # 4) структура: після зламу максимуму/мінімуму — чи йде ціна далі в той самий бік (+1 ATR раніше за −1 ATR)
    hi_, lo_ = swings(H, L)
    hs, ls = set(hi_), set(lo_)
    last_h = last_l = None
    trend = 0
    b_rows, c_rows = [], []
    base_rows = []
    for i in range(10, n - H72):
        if i - 3 in hs:
            last_h = H[i - 3]
        if i - 3 in ls:
            last_l = L[i - 3]
        if i % 24 == 0:
            base_rows.append(first_hit(h1, i + 1, c[i] + a_d[i], c[i] - a_d[i]))
        d = 0
        if last_h is not None and c[i] > last_h:
            d, last_h = 1, None
        elif last_l is not None and c[i] < last_l:
            d, last_l = -1, None
        if not d:
            continue
        ok = first_hit(h1, i + 1, c[i] + a_d[i], c[i] - a_d[i]) == d
        (b_rows if d == trend else c_rows).append((i, ok, d))
        trend = d
    br = np.array(base_rows) if base_rows else np.array([1, -1])
    b_up, b_dn = float((br == 1).mean()), float((br == -1).mean())
    # база: як часто в будь-яку годину ціна спершу проходить 1 ATR угору (для зламів униз — униз)
    for key, rr in (("bos", b_rows), ("choch", c_rows)):
        adj = [(t, ok, (b_up if d > 0 else b_dn)) for t, ok, d in rr]
        out[key] = _split(adj, 1, 2)

    # 5) стиснення: якщо ширина смуг Боллінджера у нижніх 10% за місяць — наскільки більший рух за добу
    bw = bb_width(c)
    rows = []
    for i in range(760, n - H24, 6):
        win = bw[i - 720:i]
        win = win[np.isfinite(win)]
        if not win.size or not np.isfinite(bw[i]):
            continue
        rk = (win < bw[i]).mean()
        rng = (H[i + 1:i + 25].max() - L[i + 1:i + 25].min()) / a_d[i]
        rows.append((i, rk <= 0.10, rng))
    if rows:
        sq = np.array([r[2] for r in rows if r[1]])
        al = np.array([r[2] for r in rows])
        cut = int(len(rows) * 0.7)
        old = [r for r in rows[:cut]]
        new = [r for r in rows[cut:]]

        def ratio(rr):
            s_ = [r[2] for r in rr if r[1]]
            a_ = [r[2] for r in rr]
            return float(np.median(s_) / np.median(a_)) if len(s_) > 20 else None
        ro, rn = ratio(old), ratio(new)
        out["squeeze"] = {"n": int(sq.size), "rate": round(float(np.median(sq)), 2) if sq.size else None,
                          "ctl": round(float(np.median(al)), 2), "ratio": round(float(np.median(sq) / np.median(al)), 2) if sq.size else None,
                          "ratio_old": round(ro, 2) if ro else None, "ratio_new": round(rn, 2) if rn else None,
                          "robust": bool(ro and rn and sq.size >= 100 and (ro - 1) * (rn - 1) > 0 and abs(ro - 1) >= 0.08 and abs(rn - 1) >= 0.08)}

    # 6) дивергенції RSI і CVD: нова вершина ціни при слабшому індикаторі → чи падає ціна за добу частіше за базу
    r = rsi(c)
    cvd = np.cumsum(2 * h1["tb"] - h1["v"]) if crypto and "tb" in h1 else None
    up24 = np.r_[c[24:] > c[:-24], np.zeros(24, bool)]
    base_up = float(up24[:-24].mean())
    for key, osc in (("rsi_div", r), ("cvd_div", cvd)):
        if osc is None:
            continue
        rows = []
        for arr, sgn in ((hi_, -1), (lo_, 1)):  # вершини → ведмежа (−1), доньї → бичача (+1)
            for a, b in zip(arr[:-1], arr[1:]):
                if b - a > 48 or b + 3 + H24 >= n:
                    continue
                px_new = (H[b] > H[a]) if sgn < 0 else (L[b] < L[a])
                osc_weak = (osc[b] < osc[a]) if sgn < 0 else (osc[b] > osc[a])
                if key == "rsi_div":
                    osc_weak = osc_weak and ((r[a] > 60) if sgn < 0 else (r[a] < 40))
                if px_new and osc_weak:
                    s = b + 3  # момент, коли вершина/дно вже підтверджені
                    went = c[s + H24] < c[s] if sgn < 0 else c[s + H24] > c[s]
                    rows.append((s, went, (1 - base_up) if sgn < 0 else base_up))
        out[key] = _split(rows, 1, 2)
    return out


def corr_study() -> dict:
    """Розриви кореляцій (денні дані 10 р.): якщо актив за 5 днів відірвався від партнера (z>2), чи закривається розрив."""
    pairs = {"BTC~NQ": ("BTC-USD", "NQ=F"), "ETH~BTC": ("ETH-USD", "BTC-USD"), "SOL~BTC": ("SOL-USD", "BTC-USD"),
             "ES~NQ": ("ES=F", "NQ=F"), "GOLD~DXY": ("GC=F", "DX-Y.NYB")}
    out = {}
    cache = {}
    for name, (a, b) in pairs.items():
        try:
            da = cache.get(a) or memory.yahoo(a, "1d", "10y")
            db = cache.get(b) or memory.yahoo(b, "1d", "10y")
            cache[a], cache[b] = da, db
        except Exception as e:  # noqa: BLE001
            log(f"[ind] {name}: {str(e)[:80]}")
            continue
        ka, kb = (da["t"] // 86400).astype(int), (db["t"] // 86400).astype(int)
        com = np.intersect1d(ka, kb)
        pa, pb = da["c"][np.searchsorted(ka, com)], db["c"][np.searchsorted(kb, com)]
        ra, rb = np.diff(np.log(pa)), np.diff(np.log(pb))
        rows = []
        for i in range(260, len(ra) - 5):
            x, y = rb[i - 60:i], ra[i - 60:i]
            beta = float(np.cov(x, y)[0, 1] / max(np.var(x), 1e-12))
            res5 = ra[i - 5:i].sum() - beta * rb[i - 5:i].sum()
            hist = np.array([ra[j - 5:j].sum() - beta * rb[j - 5:j].sum() for j in range(i - 250, i, 5)])
            z = res5 / max(hist.std(), 1e-9)
            if abs(z) >= 2:
                nxt = ra[i:i + 5].sum() - beta * rb[i:i + 5].sum()
                rows.append((i, np.sign(nxt) == -np.sign(z), 0.5))
        st = _split(rows, 1, 2)
        if st:
            out[name] = st
    return out


def run() -> dict:
    t0 = time.time()
    per = {}
    for code, sym in memory.ASSETS.items():
        crypto = code in memory.CRYPTO
        try:
            h1 = memory.binance_hourly(memory.BINANCE[code]) if crypto else memory.yahoo(sym, "60m", "730d")
        except Exception as e:  # noqa: BLE001
            log(f"[ind] {code}: {str(e)[:80]}")
            continue
        t1 = time.time()
        per[code] = study(h1, crypto)
        log(f"[ind] {code}: {len(h1['c'])} год, {time.time() - t1:.0f} с · " +
            ", ".join(f"{k} {v['rate']}/{v['ctl']}{'✓' if v.get('robust') else ''}" for k, v in per[code].items() if v))
    # зведено по всіх активах (більше даних — надійніший висновок)
    pooled = {}
    for k in NAMES:
        vals = [v[k] for v in per.values() if v.get(k) and "eff_old" in v[k]]
        if not vals:
            continue
        n = sum(v["n"] for v in vals)
        w = lambda f: sum(v[f] * v["n"] for v in vals) / n  # noqa: E731
        e_old, e_new = w("eff_old"), w("eff_new")
        pooled[k] = {"n": n, "rate": round(w("rate"), 3), "ctl": round(w("ctl"), 3), "eff": round(w("eff"), 3),
                     "eff_old": round(e_old, 3), "eff_new": round(e_new, 3),
                     "robust": bool(abs(e_old) >= 0.03 and abs(e_new) >= 0.03 and np.sign(e_old) == np.sign(e_new))}
    sq = [v["squeeze"] for v in per.values() if v.get("squeeze") and v["squeeze"].get("ratio")]
    if sq:
        n = sum(x["n"] for x in sq)
        pooled["squeeze"] = {"n": n, "ratio": round(sum(x["ratio"] * x["n"] for x in sq) / n, 2),
                             "robust": sum(1 for x in sq if x["robust"]) >= len(sq) / 2}
    corr = corr_study()
    res = {"updated": int(time.time()), "assets": per, "pooled": pooled, "corr": corr}
    os.makedirs("data", exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False)
    log(f"[ind] зведено: {json.dumps(pooled, ensure_ascii=False)}")
    log(f"[ind] кореляції: {json.dumps(corr, ensure_ascii=False)}")
    log(f"[ind] готово за {time.time() - t0:.0f} с")
    return res


# ------------------------------------------------------------------ наживо
_STATS = None


def stats() -> dict:
    global _STATS
    if _STATS is None:
        try:
            with open(OUT, encoding="utf-8") as f:
                _STATS = json.load(f)
        except Exception:  # noqa: BLE001
            _STATS = {}
    return _STATS


def stat_for(code: str, key: str) -> dict | None:
    """Статистика активу, якщо її досить і вона стійка; інакше зведена по всіх активах."""
    s = stats()
    a = ((s.get("assets") or {}).get(code) or {}).get(key)
    if a and a.get("robust") and a.get("n", 0) >= 100:
        return a | {"scope": "asset"}
    p = (s.get("pooled") or {}).get(key)
    if p and p.get("robust"):
        return p | {"scope": "all"}
    return {"robust": False} if (a or p) else None


def okx_derivs(code: str) -> dict | None:
    """Відкритий інтерес і фандинг (OKX, безстрокові ф'ючерси). Довгої історії немає — лише поточна картина."""
    if code not in ("BTC", "ETH", "SOL", "XRP"):
        return None
    try:
        oi = requests.get("https://www.okx.com/api/v5/rubik/stat/contracts/open-interest-volume",
                          params={"ccy": code, "period": "1H"}, timeout=15).json()["data"]
        fr = requests.get("https://www.okx.com/api/v5/public/funding-rate-history",
                          params={"instId": f"{code}-USDT-SWAP", "limit": 100}, timeout=15).json()["data"]
    except Exception as e:  # noqa: BLE001
        log(f"[ind] OKX {code}: {str(e)[:80]}")
        return None
    oi = sorted(((int(x[0]) // 1000, float(x[1])) for x in oi))
    rates = [float(x["fundingRate"]) for x in fr]
    res = {"oi_series": [[t, round(v / 1e6, 1)] for t, v in oi[-720:]]}
    if len(oi) > 24:
        res["oi_usd_m"] = round(oi[-1][1] / 1e6)
        res["oi_chg24"] = round((oi[-1][1] / oi[-25][1] - 1) * 100, 1)
    if rates:
        res["funding"] = round(rates[0] * 100, 4)
        res["funding_pct"] = round(float((np.array(rates) < rates[0]).mean()) * 100)
        res["funding_avg"] = round(float(np.mean(rates)) * 100, 4)
    return res


def live(code: str, h1: dict, crypto: bool) -> dict:
    """Поточні значення індикаторів для сайту й бота (h1 — ті самі годинні дані, що в пам'яті)."""
    n = len(h1["c"])
    c, H, L = h1["c"], h1["h"], h1["l"]
    a_d = atr_daily_series(h1)
    A = float(a_d[-1])
    p = float(c[-1])
    out: dict = {"items": []}

    def item(key, text, **kw):
        st = stat_for(code, key)
        out["items"].append({"k": key, "name": NAMES.get(key, key), "text": text, "stat": st, **kw})

    # AVWAP
    vw_w, vw_m = anchored_vwap(h1, "w"), anchored_vwap(h1, "m")
    out["avwap"] = {"w": round(float(vw_w[-1]), 6), "m": round(float(vw_m[-1]), 6)}
    sig = lambda x: float(f"{x:.6g}")  # noqa: E731
    out["avwap_series"] = {"w": [[int(h1["t"][i]), sig(vw_w[i])] for i in range(max(0, n - 720), n)],
                           "m": [[int(h1["t"][i]), sig(vw_m[i])] for i in range(max(0, n - 720), n)]}
    for key, v in (("avwap_w", vw_w[-1]), ("avwap_m", vw_m[-1])):
        item(key, f"ціна {'вище' if p > v else 'нижче'} за VWAP {fp(v)} (на {abs(p / v - 1) * 100:.1f}%)", p=float(v))
    # nPOC
    pocs = day_pocs(h1, a_d)
    naked = []
    for e, poc in pocs[-21:-1]:
        seg = slice(e, n)
        if not (L[seg].min() <= poc <= H[seg].max()) and abs(poc - p) <= 4 * A:
            naked.append(round(poc, 6))
    out["npoc"] = naked
    if naked:
        near = min(naked, key=lambda x: abs(x - p))
        item("npoc", f"{len(naked)} невідпрацьованих POC за 20 днів; найближчий {fp(near)} ({(near / p - 1) * 100:+.1f}%)", p=near)
    # FVG (незаповнені за останні 5 днів)
    atr_h = np.convolve(H - L, np.ones(24) / 24, mode="same")
    fvg = []
    for i in range(max(2, n - 120), n - 1):
        if L[i + 1] > H[i - 1] and L[i + 1] - H[i - 1] >= 0.25 * atr_h[i]:
            lo_, hi_ = H[i - 1], L[i + 1]
            if L[i + 2:].size and L[i + 2:].min() <= lo_:
                continue
            fvg.append({"t": int(h1["t"][i]), "lo": round(float(lo_), 6), "hi": round(float(hi_), 6), "d": 1})
        elif H[i + 1] < L[i - 1] and L[i - 1] - H[i + 1] >= 0.25 * atr_h[i]:
            lo_, hi_ = H[i + 1], L[i - 1]
            if H[i + 2:].size and H[i + 2:].max() >= hi_:
                continue
            fvg.append({"t": int(h1["t"][i]), "lo": round(float(lo_), 6), "hi": round(float(hi_), 6), "d": -1})
    out["fvg"] = fvg[-8:]
    if fvg:
        nb = min(fvg, key=lambda z: abs((z["lo"] + z["hi"]) / 2 - p))
        item("fvg", f"{len(fvg)} незаповнених імбалансів за 5 днів; найближчий {fp(nb['lo'])}–{fp(nb['hi'])}")
    # структура
    hi_s, lo_s = swings(H, L)
    ev = []
    last_h = last_l = None
    trend = 0
    hs, ls = set(hi_s), set(lo_s)
    for i in range(10, n):
        if i - 3 in hs:
            last_h = (H[i - 3], i - 3)
        if i - 3 in ls:
            last_l = (L[i - 3], i - 3)
        d = 0
        if last_h and c[i] > last_h[0]:
            d, lv, last_h = 1, last_h[0], None
        elif last_l and c[i] < last_l[0]:
            d, lv, last_l = -1, last_l[0], None
        if d:
            ev.append({"t": int(h1["t"][i]), "p": round(float(lv), 6), "d": d, "k": "bos" if d == trend else "choch"})
            trend = d
    out["structure"] = ev[-6:]
    if ev:
        e = ev[-1]
        hrs = (h1["t"][-1] - e["t"]) / 3600
        item(e["k"], f"{'BOS' if e['k'] == 'bos' else 'CHoCH'} {'вгору' if e['d'] > 0 else 'вниз'} на {fp(e['p'])}, {hrs:.0f} год тому",
             d=e["d"], age=hrs)
    # стиснення
    bw = bb_width(c)
    win = bw[-720:][np.isfinite(bw[-720:])]
    rk = float((win < bw[-1]).mean()) if win.size and np.isfinite(bw[-1]) else None
    out["squeeze"] = {"rank": round(rk * 100) if rk is not None else None, "on": bool(rk is not None and rk <= 0.10)}
    if rk is not None and rk <= 0.10:
        item("squeeze", ("волатильність стиснута — ширина смуг Боллінджера у нижніх " if rk <= 0.10 else
                         "ширина смуг Боллінджера вища, ніж у ") + f"{rk * 100:.0f}% годин місяця", on=rk <= 0.10)
    # RSI / CVD + дивергенції на останніх вершинах
    r = rsi(c)
    out["rsi_series"] = [[int(h1["t"][i]), round(float(r[i]), 1)] for i in range(max(0, n - 720), n)]
    cvd = np.cumsum(2 * h1["tb"] - h1["v"]) if crypto and "tb" in h1 else None
    if cvd is not None:
        base = cvd[max(0, n - 720)]
        out["cvd_series"] = [[int(h1["t"][i]), round(float((cvd[i] - base) / 1e6), 2)] for i in range(max(0, n - 720), n)]
    for key, osc in (("rsi_div", r), ("cvd_div", cvd)):
        if osc is None:
            continue
        found = None
        for arr, sgn in ((hi_s, -1), (lo_s, 1)):
            if len(arr) >= 2:
                a, b = arr[-2], arr[-1]
                if b - a <= 48 and n - b <= 30:
                    px_new = (H[b] > H[a]) if sgn < 0 else (L[b] < L[a])
                    weak = (osc[b] < osc[a]) if sgn < 0 else (osc[b] > osc[a])
                    if key == "rsi_div":
                        weak = weak and ((r[a] > 60) if sgn < 0 else (r[a] < 40))
                    if px_new and weak and (found is None or b > found[0]):
                        found = (b, sgn)
        if found:
            b, sgn = found
            item(key, f"{'ведмежа' if sgn < 0 else 'бичача'} дивергенція {n - b} год тому: ціна зробила новий "
                      f"{'максимум' if sgn < 0 else 'мінімум'}, а {'RSI' if key == 'rsi_div' else 'дельта об’єму'} — ні", d=sgn)
        elif key == "rsi_div":
            out["rsi"] = round(float(r[-1]), 1)
    out["rsi"] = round(float(r[-1]), 1)
    # кореляції — зі статистики дослідження (лише стійкі пари) рахуються в corr_live
    return out


def corr_live(code: str) -> list:
    """Поточні розриви кореляцій для пар, де закриття розриву підтвердилось на історії."""
    pairs = {"BTC": [("BTC~NQ", "BTC-USD", "NQ=F")], "ETH": [("ETH~BTC", "ETH-USD", "BTC-USD")],
             "SOL": [("SOL~BTC", "SOL-USD", "BTC-USD")], "NQ": [("BTC~NQ", "BTC-USD", "NQ=F"), ("ES~NQ", "ES=F", "NQ=F")],
             "ES": [("ES~NQ", "ES=F", "NQ=F")], "GOLD": [("GOLD~DXY", "GC=F", "DX-Y.NYB")]}
    out = []
    cs = (stats().get("corr") or {})
    for name, a, b in pairs.get(code, []):
        try:
            da, db = memory.yahoo(a, "1d", "2y"), memory.yahoo(b, "1d", "2y")
        except Exception:  # noqa: BLE001
            continue
        ka, kb = (da["t"] // 86400).astype(int), (db["t"] // 86400).astype(int)
        com = np.intersect1d(ka, kb)
        pa, pb = da["c"][np.searchsorted(ka, com)], db["c"][np.searchsorted(kb, com)]
        ra, rb = np.diff(np.log(pa)), np.diff(np.log(pb))
        i = len(ra)
        x, y = rb[i - 60:i], ra[i - 60:i]
        beta = float(np.cov(x, y)[0, 1] / max(np.var(x), 1e-12))
        corr = float(np.corrcoef(x, y)[0, 1])
        res5 = ra[i - 5:i].sum() - beta * rb[i - 5:i].sum()
        hist = np.array([ra[j - 5:j].sum() - beta * rb[j - 5:j].sum() for j in range(i - 250, i, 5)])
        z = res5 / max(hist.std(), 1e-9)
        st = cs.get(name)
        out.append({"pair": name, "corr": round(corr, 2), "z": round(float(z), 2), "gap": round(res5 * 100, 2),
                    "stat": st if st and st.get("robust") else {"robust": False}})
    return out


def explain(code: str, lv: dict, deriv: dict | None, corr: list) -> list[dict]:
    """Готові рядки для людини: текст + що показала перевірка на історії. Неперевірене — позначаємо."""
    rows = []
    for it in lv.get("items", []):
        st = it.get("stat") or {}
        k = it["k"]
        if not st.get("robust"):
            rows.append({"k": k, "name": it["name"], "text": it["text"], "hist": None, "ok": False})
            continue
        scope = "" if st.get("scope") == "asset" else " (по всіх активах)"
        better = st.get("eff", 0) > 0
        if k == "squeeze":
            h = (f"після стиснення наступна доба зазвичай {'теж спокійна' if st['ratio'] < 1 else 'активніша'}: рух у "
                 f"{st['ratio']:.2f}× від звичайного (міф «стиснення = вибух» на добовому горизонті не підтвердився)" if st['ratio'] < 1
                 else f"після стиснення рух за наступну добу в {st['ratio']:.2f}× від звичайного") + scope
        elif k in ("npoc", "fvg"):
            h = (f"{'працює як магніт' if better else 'слабший магніт, ніж здається'}: ціна доходила до таких рівнів за 3 дні в {st['rate']:.0%} "
                 f"випадків, до звичайного рівня на тій самій відстані — у {st['ctl']:.0%}{scope}")
        elif k.startswith("avwap"):
            h = (f"{'тримає краще за звичайний рівень' if better else 'тримає гірше за звичайний рівень'}: при дотику ціна відбивалась "
                 f"у {st['rate']:.0%} випадків, від звичайного рівня — у {st['ctl']:.0%}{scope}")
        elif k in ("bos", "choch"):
            h = (f"{'злами зазвичай продовжуються' if better else 'увага: злами частіше виявляються хибними'} — ціна йшла далі "
                 f"на 1 ATR у {st['rate']:.0%} випадків проти {st['ctl']:.0%} у звичайну годину{scope}")
        else:
            h = f"після такої дивергенції ціна за добу йшла в її бік у {st['rate']:.0%} випадків (база {st['ctl']:.0%}){scope}"
        rows.append({"k": k, "name": it["name"], "text": it["text"], "hist": h, "ok": True})
    if deriv:
        t = []
        if deriv.get("oi_chg24") is not None:
            t.append(f"відкритий інтерес ${deriv['oi_usd_m']:,} млн ({deriv['oi_chg24']:+.1f}% за добу)".replace(",", " "))
        if deriv.get("funding") is not None:
            f = deriv["funding"]
            mood = ("лонги платять шортам — перевага покупців з плечем" if f > 0.01 else
                    "шорти платять лонгам — перевага продавців з плечем" if f < 0 else "плече збалансоване")
            t.append(f"фандинг {f:+.4f}% ({mood}; вищий, ніж у {deriv['funding_pct']}% періодів за місяць)")
        if t:
            rows.append({"k": "derivs", "name": "Плече: OI і фандинг (OKX)", "text": "; ".join(t),
                         "hist": None, "ok": False, "note": "довгої безплатної історії немає — показуємо як є, без перевірки"})
    for cr in corr:
        if abs(cr["z"]) < 2:
            txt = f"кореляція {cr['corr']:+.2f}; розриву немає (z={cr['z']:+.1f})"
        else:
            txt = f"кореляція {cr['corr']:+.2f}; за 5 днів відірвався на {cr['gap']:+.1f}% (z={cr['z']:+.1f})"
        st = cr["stat"]
        rows.append({"k": "corr_gap", "name": f"Кореляція {cr['pair'].replace('~', ' з ')}", "text": txt,
                     "hist": ((f"такі розриви закривались за 5 днів у {st['rate']:.0%} випадків (випадково — 50%)" if st["rate"] > 0.5 else
                               f"увага: такі розриви частіше продовжувались, ніж закривались (закрились лише в {st['rate']:.0%} випадків)")
                              if st.get("robust") else None),
                     "ok": bool(st.get("robust"))})
    return rows


if __name__ == "__main__":
    run()
