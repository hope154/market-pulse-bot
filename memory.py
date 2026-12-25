"""Пам'ять бота: досвід з історії ринку, на який спирається аналіз зон.

1) Перевірка зон. Відмотуємо годинну історію крок за кроком (кожні 12 год). У кожен момент будуємо зони так само,
   як бот будує їх зараз (levels.py: невзяті максимуми/мінімуми на 4-год свічках, зони накопичення за об'ємом,
   вчорашній/тижневий діапазон), і дивимось, що було далі (72 год): чи дійшла ціна до зони, і якщо так —
   відбилась (відійшла на 0.5 ATR назад раніше, ніж пройшла 0.5 ATR крізь зону) чи пробила.
   На цьому вчимо дві прості моделі (логістична регресія): P(дійде за 72 год) і P(втримає | дійшла).
   Навчання — на перших 70% історії, перевірка — на останніх 30%.
2) Аналоги. Для кожного кроку зберігаємо «відбиток» ситуації (рух за 1/5/20 днів, де ціна відносно зони
   накопичення, відстані до ліквідності, волатильність) і що було далі. Для поточного графіка шукаємо найсхожіші.
3) Події. Дати засідань ФРС, CPI і NFP з офіційних сайтів — і як на них реагували активи.

Дані: крипта — годинні свічки Binance (data-api.binance.vision, ~8 років), решта — Yahoo (2 роки годинних, 10 років денних).
Результат: data/memory.json (моделі, таблиці, події) і data/memory_analogs.npz (аналоги).
"""

import json
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import numpy as np
import requests

import levels

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"}
ASSETS = {"BTC": "BTC-USD", "ETH": "ETH-USD", "SOL": "SOL-USD", "XRP": "XRP-USD", "NQ": "NQ=F", "ES": "ES=F",
          "GOLD": "GC=F", "OIL": "CL=F", "EURUSD": "EURUSD=X"}
BINANCE = {"BTC": "BTCUSDT", "ETH": "ETHUSDT", "SOL": "SOLUSDT", "XRP": "XRPUSDT"}
CRYPTO = set(BINANCE)
STEP = 12            # крок відмотування, годин
WIN = 24 * 30        # вікно для побудови зон, годин
FWD = 72             # горизонт «чи дійде», годин
REACT = 48           # скільки чекаємо реакції після дотику, годин
TYPES = ["swing", "hvn", "pd", "pw"]
OUT_JSON = os.path.join("data", "memory.json")
OUT_NPZ = os.path.join("data", "memory_analogs.npz")


def log(msg: str):
    print(msg, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- дані
def binance_hourly(pair: str, years: float = 8.5) -> dict:
    start = int((time.time() - years * 365.25 * 86400) * 1000)
    rows = []
    while True:
        for attempt in range(4):
            try:
                r = requests.get("https://data-api.binance.vision/api/v3/klines",
                                 params={"symbol": pair, "interval": "1h", "startTime": start, "limit": 1000},
                                 headers=UA, timeout=30)
                batch = r.json()
                break
            except Exception as e:  # noqa: BLE001
                log(f"[memory] binance {pair}: {str(e)[:80]}")
                time.sleep(2 + attempt * 2)
        else:
            break
        if not isinstance(batch, list) or not batch:
            break
        rows += batch
        start = batch[-1][0] + 3600 * 1000
        if len(batch) < 1000:
            break
        time.sleep(0.15)
    if not rows:
        return {}
    a = np.array([[r[0] / 1000, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[7]), float(r[10])] for r in rows])
    # tb — об'єм агресивних купівель (taker buy, у $): з нього дельта = 2·tb − v
    return {"t": a[:, 0], "o": a[:, 1], "h": a[:, 2], "l": a[:, 3], "c": a[:, 4], "v": a[:, 5], "tb": a[:, 6]}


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
            log(f"[memory] yahoo {sym} {interval}: {str(e)[:80]}")
            time.sleep(3)
    return {}


def sl(d: dict, a: int, b: int) -> dict:
    return {k: d[k][a:b] for k in ("t", "o", "h", "l", "c", "v", "tb") if k in d}


def daily_fast(h1: dict) -> dict:
    """Денні свічки з годинних (векторно, для всієї історії одразу)."""
    k = (h1["t"] // 86400).astype(np.int64)
    _, idx = np.unique(k, return_index=True)
    end = np.r_[idx[1:], len(k)] - 1
    return {"t": h1["t"][idx], "h": np.maximum.reduceat(h1["h"], idx), "l": np.minimum.reduceat(h1["l"], idx),
            "c": h1["c"][end], "o": h1["o"][idx]}


def pivots(d1: dict, upto: float, k: int = 3, days: int = 150) -> np.ndarray:
    """Розворотні максимуми/мінімуми денного графіка (старший таймфрейм), підтверджені до моменту upto."""
    m = (d1["t"] < upto - k * 86400) & (d1["t"] >= upto - days * 86400)
    idx = np.where(m)[0]
    out = []
    H, L = d1["h"], d1["l"]
    for i in idx:
        a, b = max(0, i - k), i + k + 1
        if b > len(H):
            continue
        if H[i] >= H[a:b].max():
            out.append(H[i])
        if L[i] <= L[a:b].min():
            out.append(L[i])
    return np.array(out)


def delta(w: dict, n: int) -> float:
    """Частка дельти об'єму за останні n годин: +1 — лише агресивні купівлі, −1 — лише продажі."""
    if "tb" not in w or len(w["v"]) < n:
        return 0.0
    v = float(w["v"][-n:].sum())
    return (2 * float(w["tb"][-n:].sum()) - v) / v if v > 0 else 0.0


def eff_ratio(c: np.ndarray, n: int = 120) -> float:
    """Ефективність руху 0..1: близько 1 — чистий тренд, близько 0 — пилка/боковик."""
    if len(c) <= n:
        return 0.0
    path = float(np.abs(np.diff(c[-n - 1:])).sum())
    return abs(float(c[-1] - c[-n - 1])) / path if path > 0 else 0.0


def daily_from_hourly(d: dict) -> dict:
    return levels.resample(dict(d, price=float(d["c"][-1])), 24)


# ---------------------------------------------------------------- 1. зони в момент s і що з ними сталось
def zones_at(h1: dict, s: int, d1: dict | None = None) -> tuple[list, dict]:
    """Зони, які бот побудував би в момент s (лише за даними до s). Повертає кандидатів і контекст.
    d1 — денні свічки для старшого таймфрейму (без них — з годинних вікна)."""
    w = sl(h1, s - WIN, s)
    price = float(w["c"][-1])
    w["price"] = price
    dd = daily_from_hourly(w)
    a_d = levels.atr(dd) if len(dd["c"]) > 15 else 0.0
    if a_d <= 0:
        return [], {}
    h4 = levels.resample(dict(w), 4)
    vp = levels.volume_profile(w)
    liq = levels.liquidity_pools(h4, a_d)
    c = w["c"]
    ctx = {
        "price": price, "atr": a_d,
        "r1": (price - c[-25]) / a_d if len(c) > 25 else 0.0,
        "r5": (price - c[-121]) / a_d if len(c) > 121 else 0.0,
        "r20": (price - c[0]) / a_d,
        "poc": (price - vp["poc"]) / a_d,
        "va": 1.0 if price > vp["va"][1] else -1.0 if price < vp["va"][0] else 0.0,
        "vol": a_d / price * 100,
        "er": eff_ratio(c),
        "volr": float((w["h"][-120:] - w["l"][-120:]).mean() / max(1e-12, (w["h"] - w["l"]).mean())),
        "d24": delta(w, 24), "d6": delta(w, 6),
    }
    cand = []
    for x in liq["above"]:
        cand.append(("swing", x["price"], x["touches"], 0.0))
    for x in liq["below"]:
        cand.append(("swing", x["price"], x["touches"], 0.0))
    for z in vp["hvn"]:
        mid = (z["lo"] + z["hi"]) / 2
        if not (z["lo"] <= price <= z["hi"]):
            cand.append(("hvn", mid, 1, z["w"]))
    if len(dd["c"]) >= 2:
        cand.append(("pd", float(dd["h"][-2]), 1, 0.0))
        cand.append(("pd", float(dd["l"][-2]), 1, 0.0))
    if len(dd["c"]) >= 8:
        cand.append(("pw", float(dd["h"][-8:-1].max()), 1, 0.0))
        cand.append(("pw", float(dd["l"][-8:-1].min()), 1, 0.0))
    out = []
    for typ, lv, touches, wgt in cand:
        dist = abs(lv - price) / a_d
        if dist < 0.05 or dist > 4:
            continue
        side = 1 if lv > price else -1
        out.append({"type": typ, "lv": lv, "side": side, "dist": dist, "touches": touches, "w": wgt})
    piv = pivots(d1 if d1 is not None else daily_fast(w), float(w["t"][-1]) + 3600)
    for z in out:
        extra(z, w, out, piv, a_d)
    return out, ctx


def extra(z: dict, w: dict, allz: list, piv: np.ndarray, a_d: float):
    """Свіжість (скільки годин ціна вже торгувалась на рівні), скупчення з іншими зонами, збіг зі старшим таймфреймом."""
    lv = z["lv"]
    z["cross"] = int(((w["l"] <= lv) & (w["h"] >= lv)).sum())
    z["conf"] = sum(1 for o in allz if o is not z and o["type"] != z["type"] and abs(o["lv"] - lv) <= 0.25 * a_d)
    z["htf"] = 1.0 if piv.size and float(np.abs(piv - lv).min()) <= 0.3 * a_d else 0.0


def outcome(h1: dict, s: int, z: dict, a_d: float) -> tuple[int, int]:
    """(дійшла за FWD год: 0/1, реакція: 1 відбилась, 0 пробила, -1 нічого/не дійшла).
    Заодно пише в z момент дотику (t0) і розмір відбою за 24 год (bounce, в ATR)."""
    lv, side = z["lv"], z["side"]
    H, L = h1["h"][s:s + FWD], h1["l"][s:s + FWD]
    hit = np.where(H >= lv)[0] if side > 0 else np.where(L <= lv)[0]
    if not hit.size:
        return 0, -1
    t0 = s + int(hit[0])
    z["t0"] = t0
    nb = h1["l"][t0:t0 + 24] if side > 0 else h1["h"][t0:t0 + 24]
    if nb.size:
        z["bounce"] = float((lv - nb.min()) / a_d if side > 0 else (nb.max() - lv) / a_d)
    H2, L2 = h1["h"][t0:t0 + REACT], h1["l"][t0:t0 + REACT]
    back = lv - side * 0.5 * a_d      # відбилась: повернулась назад на 0.5 ATR
    thru = lv + side * 0.5 * a_d      # пробила: пройшла крізь на 0.5 ATR
    for hh, ll in zip(H2, L2):
        went_thru = hh >= thru if side > 0 else ll <= thru
        went_back = ll <= back if side > 0 else hh >= back
        if went_thru and went_back:
            return 1, -1               # в одній свічці обидва — невідомо
        if went_thru:
            return 1, 0
        if went_back:
            return 1, 1
    return 1, -1


def features(z: dict, ctx: dict, crypto: bool) -> list[float]:
    toward = z["side"] * ctx["r1"]  # рух за добу в бік зони (+) чи від неї (−)
    trend5 = z["side"] * ctx["r5"]
    er = ctx.get("er", 0.0)
    return [1.0,
            *[1.0 if z["type"] == t else 0.0 for t in TYPES[1:]],
            1.0 if z["side"] > 0 else 0.0,
            z["dist"], z["dist"] ** 2,
            min(z["touches"], 4) - 1,
            z["w"] * 10,
            max(-3, min(3, toward)), max(-6, min(6, trend5)) / 2,
            ctx["va"] * z["side"],
            math.log(max(ctx["vol"], 0.05)),
            1.0 if crypto else 0.0,
            math.log1p(z.get("cross", 0)), min(z.get("conf", 0), 3), z.get("htf", 0.0),
            er, er * max(-6, min(6, trend5)) / 2, math.log(max(ctx.get("volr", 1.0), 0.2)),
            z["side"] * ctx.get("d24", 0.0) * 5, z["side"] * ctx.get("d6", 0.0) * 5]


FEATS = ["bias", "type_hvn", "type_pd", "type_pw", "above", "dist", "dist2", "touches", "hvn_weight",
         "move_toward_1d", "trend_toward_5d", "beyond_value_area", "log_vol", "crypto",
         "stale_log_hours_at_level", "confluence", "htf_pivot", "trend_eff", "trend_eff_x_trend", "log_vol_ratio",
         "delta24_toward", "delta6_toward"]


def approach(h1: dict, t0: int, z: dict, a_d: float) -> list[float]:
    """Як ціна підходила до зони в момент дотику: швидкість, дельта, об'єм. Те саме рахується наживо, коли ціна біля зони."""
    side = z["side"]
    c, v = h1["c"], h1["v"]
    sp = side * (float(c[t0 - 1]) - float(c[t0 - 7])) / a_d if t0 >= 7 else 0.0
    w = {k: h1[k][max(0, t0 - 24):t0] for k in ("v", "tb") if k in h1}
    d6 = delta({k: x[-6:] for k, x in w.items()}, 6) if w.get("v") is not None and len(w["v"]) >= 6 else 0.0
    d24 = delta(w, 24) if w.get("v") is not None and len(w["v"]) >= 24 else 0.0
    va = float(v[max(0, t0 - 6):t0].mean()) / max(1e-9, float(v[max(0, t0 - 120):t0].mean())) if t0 >= 7 and v[max(0, t0 - 120):t0].sum() > 0 else 1.0
    return [max(-4, min(4, sp)), side * d6 * 5, side * d24 * 5, math.log(max(min(va, 10), 0.1))]


AFEATS = ["approach_speed_6h", "approach_delta6", "approach_delta24", "approach_log_vol_ratio"]


# ---------------------------------------------------------------- логістична регресія (numpy, L2)
def fit_logit(X: np.ndarray, y: np.ndarray, l2: float = 1.0, iters: int = 400) -> np.ndarray:
    mu, sd = X[:, 1:].mean(0), X[:, 1:].std(0) + 1e-9
    Xs = np.c_[X[:, :1], (X[:, 1:] - mu) / sd]
    w = np.zeros(X.shape[1])
    for _ in range(iters):  # Ньютон
        p = 1 / (1 + np.exp(-Xs @ w))
        g = Xs.T @ (p - y) + l2 * np.r_[0, w[1:]]
        Hm = (Xs * (p * (1 - p))[:, None]).T @ Xs + l2 * np.diag(np.r_[0, np.ones(len(w) - 1)])
        step = np.linalg.solve(Hm, g)
        w -= step
        if np.abs(step).max() < 1e-6:
            break
    # назад у вихідний масштаб
    wo = w.copy()
    wo[1:] = w[1:] / sd
    wo[0] = w[0] - (w[1:] * mu / sd).sum()
    return wo


def predict(w: np.ndarray, X: np.ndarray) -> np.ndarray:
    return 1 / (1 + np.exp(-np.clip(X @ w, -30, 30)))


def logloss(p, y):
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return float(-(y * np.log(p) + (1 - y) * np.log(1 - p)).mean())


def evaluate(w, X, y, base_rate):
    p = predict(w, X)
    ll, ll0 = logloss(p, y), logloss(np.full_like(y, base_rate, dtype=float), y)
    # калібрування: 5 кошиків
    bins = []
    order = np.argsort(p)
    for chunk in np.array_split(order, 5):
        if chunk.size:
            bins.append({"pred": round(float(p[chunk].mean()), 3), "real": round(float(y[chunk].mean()), 3), "n": int(chunk.size)})
    # розділення: наскільки відрізняються «найнадійніші» і «найслабші» 20%
    return {"logloss": round(ll, 4), "logloss_base": round(ll0, 4), "skill": round(1 - ll / ll0, 4), "calib": bins,
            "top20": bins[-1]["real"] if bins else None, "bottom20": bins[0]["real"] if bins else None}


# ---------------------------------------------------------------- 2. аналоги
def analog_vec(ctx: dict, zs: list) -> list[float]:
    up = [z["dist"] for z in zs if z["side"] > 0]
    dn = [z["dist"] for z in zs if z["side"] < 0]
    return [max(-4, min(4, ctx["r1"])), max(-8, min(8, ctx["r5"])), max(-15, min(15, ctx["r20"])),
            max(-5, min(5, ctx["poc"])), ctx["va"], min(up) if up else 4.0, min(dn) if dn else 4.0,
            math.log(max(ctx["vol"], 0.05))]


def analog_out(h1: dict, s: int, ctx: dict, zs: list) -> list[float]:
    c0, a_d = ctx["price"], ctx["atr"]
    n = len(h1["c"])
    f24 = (h1["c"][min(s + 23, n - 1)] - c0) / a_d
    f72 = (h1["c"][min(s + 71, n - 1)] - c0) / a_d
    up = min((z["lv"] for z in zs if z["side"] > 0), default=None)
    dn = max((z["lv"] for z in zs if z["side"] < 0), default=None)
    first = 0.0
    for hh, ll in zip(h1["h"][s:s + FWD], h1["l"][s:s + FWD]):
        u = up is not None and hh >= up
        d = dn is not None and ll <= dn
        if u and not d:
            first = 1.0
            break
        if d and not u:
            first = -1.0
            break
        if u and d:
            break
    mx = (h1["h"][s:s + FWD].max() - c0) / a_d
    mn = (h1["l"][s:s + FWD].min() - c0) / a_d
    return [f24, f72, first, mx, mn]


# ---------------------------------------------------------------- 3. події
def fomc_dates() -> list[str]:
    out = set()
    pages = ["https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"] + \
        [f"https://www.federalreserve.gov/monetarypolicy/fomchistorical{y}.htm" for y in range(2015, 2021)]
    mon = {m: i for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August",
                                         "September", "October", "November", "December"], 1)}
    for url in pages:
        try:
            t = requests.get(url, headers=UA, timeout=30).text
        except Exception as e:  # noqa: BLE001
            log(f"[memory] FOMC {url[-12:]}: {str(e)[:60]}")
            continue
        if "fomccalendars" in url:
            # блоки «2024 FOMC Meetings» ... місяць + «30-31»
            for m in re.finditer(r"(\d{4}) FOMC Meetings(.*?)(?=\d{4} FOMC Meetings|$)", t, re.S):
                y = int(m.group(1))
                for mm in re.finditer(r"fomc-meeting__month[^>]*>\s*<strong>([A-Za-z/]+)</strong>.*?fomc-meeting__date[^>]*>\s*([\d\-–]+)", m.group(2), re.S):
                    mname = mm.group(1).split("/")[-1]
                    day = re.split(r"[-–]", mm.group(2))[-1]
                    if mname in mon and day.isdigit():
                        out.add(f"{y}-{mon[mname]:02d}-{int(day):02d}")
        else:
            y = int(url[-8:-4])
            for mm in re.finditer(r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2})(?:-(\d{1,2}))?\s+Meeting", t):
                day = mm.group(3) or mm.group(2)
                out.add(f"{y}-{mon[mm.group(1)]:02d}-{int(day):02d}")
    return sorted(d for d in out if d <= datetime.now(timezone.utc).strftime("%Y-%m-%d"))


def bls_dates(series: str) -> list[str]:
    """Дати випусків CPI/NFP: збережений архів BLS (data/event_dates.json; BLS блокує сервери GitHub),
    доповнений спробою завантажити свіжий список."""
    saved = []
    try:
        with open(os.path.join("data", "event_dates.json"), encoding="utf-8") as f:
            saved = json.load(f).get(series, [])
    except Exception:  # noqa: BLE001
        pass
    fresh = _bls_fetch(series)
    return sorted(set(saved) | set(fresh))


def _bls_fetch(series: str) -> list[str]:
    url = {"CPI": "https://www.bls.gov/bls/news-release/cpi.htm", "NFP": "https://www.bls.gov/bls/news-release/empsit.htm"}[series]
    try:
        t = ""
        for hdr in ({"User-Agent": "FGuide market bot hope154@users.noreply.github.com", "Accept": "text/html",
                     "Accept-Language": "en-US,en;q=0.9"}, {**UA, "Accept": "text/html,application/xhtml+xml", "Accept-Language": "en-US,en;q=0.9"}):
            r = requests.get(url, headers=hdr, timeout=30)
            if r.status_code == 200 and "archives" in r.text:
                t = r.text
                break
            log(f"[memory] BLS {series}: HTTP {r.status_code}")
    except Exception as e:  # noqa: BLE001
        log(f"[memory] BLS {series}: {str(e)[:60]}")
        return []
    out = set()
    for m in re.finditer(r"archives/\w+?_(\d{2})(\d{2})(\d{4})\.(?:htm|pdf)", t):
        mm, dd, yy = m.groups()
        if int(yy) >= 2015:
            out.add(f"{yy}-{mm}-{dd}")
    return sorted(out)


def surprises(ev: str) -> dict:
    """Дата → +1 (вище прогнозу: гаряча інфляція / сильний ринок праці), −1 (нижче), 0 (як очікували). З data/surprises.json."""
    try:
        with open(os.path.join("data", "surprises.json"), encoding="utf-8") as f:
            sd = json.load(f)
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    if ev == "CPI":
        for d, (a, f_) in sd.get("CPI", {}).items():
            core = sd.get("CORE", {}).get(d)
            diff = (core[0] - core[1]) if core and core[0] != core[1] else (a - f_)
            out[d] = 1 if diff > 0.04 else -1 if diff < -0.04 else 0
    elif ev == "NFP":
        for d, (a, f_) in sd.get("NFP", {}).items():
            out[d] = 1 if a - f_ >= 25 else -1 if a - f_ <= -25 else 0
    return out


def event_reactions(dates: list[str], d1: dict, h1: dict | None, crypto: bool, hour_utc: dict, sup: dict | None = None) -> dict:
    """Денна реакція (|рух| у день події проти звичайного) і, для годинних даних, перша година та продовження."""
    if not dates or not d1:
        return {}
    day_idx = {datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d"): i for i, t in enumerate(d1["t"])}
    c = d1["c"]
    ret = np.r_[np.nan, c[1:] / c[:-1] - 1] * 100
    normal = float(np.nanmean(np.abs(ret)))
    moves = [ret[day_idx[d]] for d in dates if d in day_idx and np.isfinite(ret[day_idx[d]])]
    res = {"n": len(moves)}
    if moves:
        m = np.array(moves)
        res.update({"avg_abs": round(float(np.abs(m).mean()), 3), "normal": round(normal, 3),
                    "up": round(float((m > 0).mean()), 3), "big": round(float((np.abs(m) > 2 * normal).mean()), 3)})
    if sup:  # реакція окремо, коли вийшло вище / нижче прогнозу
        for key, sg in (("hot", 1), ("cool", -1), ("inline", 0)):
            mv = [ret[day_idx[d]] for d, x in sup.items() if x == sg and d in day_idx and np.isfinite(ret[day_idx[d]])]
            if len(mv) >= 8:
                a = np.array(mv)
                res[key] = {"n": len(mv), "avg": round(float(a.mean()), 3), "med": round(float(np.median(a)), 3),
                            "up": round(float((a > 0).mean()), 3)}
    if h1:
        ti = {int(t): i for i, t in enumerate(h1["t"])}
        cont, first = [], []
        for d in dates:
            dt = datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            hh = hour_utc.get(dt.month in (3, 4, 5, 6, 7, 8, 9, 10), 13)  # грубо: літній/зимовий час США
            t0 = int(dt.replace(hour=hh).timestamp())
            i = ti.get(t0)
            if i is None or i + 7 >= len(h1["c"]) or i < 1:
                continue
            p0, p1, p6 = h1["o"][i], h1["c"][i], h1["c"][i + 6]
            r1, r6 = (p1 / p0 - 1) * 100, (p6 / p1 - 1) * 100
            first.append(abs(r1))
            if abs(r1) > 0.05:
                cont.append(1.0 if np.sign(r6) == np.sign(r1) else 0.0)
        if first:
            res.update({"first_hour_abs": round(float(np.mean(first)), 3), "continue_6h": round(float(np.mean(cont)), 3) if cont else None,
                        "n_hourly": len(first)})
    return res


# ---------------------------------------------------------------- головний прохід
def study_asset(code: str, sym: str) -> tuple[list, list, list, list, dict]:
    crypto = code in CRYPTO
    h1 = binance_hourly(BINANCE[code]) if crypto else yahoo(sym, "60m", "730d")
    if not h1 or len(h1["c"]) < WIN + 200:
        log(f"[memory] {code}: мало годинних даних")
        return [], [], [], [], {}
    n = len(h1["c"])
    d1 = daily_fast(h1)
    X_t, y_t, X_r, y_r, meta = [], [], [], [], {"rows": []}
    X_a = []
    A_x, A_y, A_t = [], [], []
    for s in range(WIN, n - FWD, STEP):
        zs, ctx = zones_at(h1, s, d1)
        if not zs:
            continue
        for z in zs:
            touched, react = outcome(h1, s, z, ctx["atr"])
            f = features(z, ctx, crypto)
            X_t.append(f)
            y_t.append(touched)
            reg = "trend" if ctx["er"] >= 0.12 else "range"
            meta["rows"].append((s, z["type"], touched, react, reg, z.get("bounce"), min(z["conf"], 2), z["htf"],
                                 1 if z["cross"] <= 6 else 0))
            if react >= 0:
                X_r.append(f)
                y_r.append(react)
                X_a.append(f + approach(h1, z["t0"], z, ctx["atr"]))
        A_x.append(analog_vec(ctx, zs))
        A_y.append(analog_out(h1, s, ctx, zs))
        A_t.append(h1["t"][s])
    meta["n_hours"] = n
    meta["years"] = round((h1["t"][-1] - h1["t"][0]) / 31557600, 1)
    meta["h1"] = h1
    meta["X_a"] = X_a
    return (X_t, y_t, X_r, y_r, {"meta": meta, "A": (np.array(A_x, np.float32), np.array(A_y, np.float32), np.array(A_t))})


def _stat(r: list) -> dict | None:
    if not r:
        return None
    touched = [x for x in r if x[2] == 1]
    react = [x for x in touched if x[3] >= 0]
    b = [x[5] for x in touched if x[5] is not None]
    return {"n": len(r), "touch": round(len(touched) / len(r), 3),
            "hold": round(sum(1 for x in react if x[3] == 1) / len(react), 3) if react else None, "n_touch": len(react),
            "bounce_med": round(float(np.median(b)), 2) if b else None}


def type_table(rows: list) -> dict:
    """Проста таблиця за типами зон (для пояснень людині): дійшла за 72 год, відбилась після дотику, типовий відбій."""
    out = {}
    for t in TYPES:
        st = _stat([x for x in rows if x[1] == t])
        if st:
            out[t] = st
            for reg in ("trend", "range"):  # окремо для тренду і боковика
                sr = _stat([x for x in rows if x[1] == t and x[4] == reg])
                if sr and sr["n_touch"] >= 100:
                    out[t][reg] = {k: sr[k] for k in ("hold", "touch", "n_touch", "bounce_med")}
    return out


def factor_table(rows: list) -> dict:
    """Як окремі ознаки міняють утримання: скупчення зон, старший таймфрейм, свіжість."""
    out = {}
    for name, col, vals in (("conf", 6, (0, 1, 2)), ("htf", 7, (0.0, 1.0)), ("fresh", 8, (0, 1))):
        out[name] = {}
        for v in vals:
            st = _stat([x for x in rows if x[col] == v])
            if st and st["n_touch"] >= 200:
                out[name][str(int(v))] = {k: st[k] for k in ("hold", "touch", "n_touch", "bounce_med")}
    return out


def run():
    t0 = time.time()
    allX_t, ally_t, allX_r, ally_r = [], [], [], []
    allX_a, all_rows = [], []
    per = {}
    analogs = {}
    d1s = {}
    h1s = {}
    for code, sym in ASSETS.items():
        ts = time.time()
        X_t, y_t, X_r, y_r, extra = study_asset(code, sym)
        if not X_t:
            continue
        meta = extra["meta"]
        h1s[code] = meta.pop("h1")
        cut_t = int(len(X_t) * 0.7)
        per[code] = {"years_hourly": meta["years"], "zones": len(X_t), "table": type_table(meta["rows"]),
                     "table_oos": type_table(meta["rows"][cut_t:])}
        all_rows += [r for r in meta["rows"]]
        X_a = meta.pop("X_a")
        cut_a = int(len(X_a) * 0.7)
        allX_a += [(code, i < cut_a, x) for i, x in enumerate(X_a)]
        allX_t += [(code, i < cut_t, x) for i, x in enumerate(X_t)]
        ally_t += y_t
        cut_r = int(len(X_r) * 0.7)
        allX_r += [(code, i < cut_r, x) for i, x in enumerate(X_r)]
        ally_r += y_r
        Ax, Ay, At = extra["A"]
        analogs[code] = (Ax, Ay, At)
        d1s[code] = yahoo(sym, "1d", "10y")
        log(f"[memory] {code}: {meta['years']} р. годинних, зон перевірено {len(X_t)}, з дотиком {len(X_r)}, {time.time() - ts:.0f} с")

    def train(rows, ys, name, feats=None):
        X = np.array([r[2] for r in rows], float)
        y = np.array(ys, float)
        tr = np.array([r[1] for r in rows])
        w = fit_logit(X[tr], y[tr])
        ev = evaluate(w, X[~tr], y[~tr], float(y[tr].mean()))
        w_all = fit_logit(X, y)
        log(f"[memory] модель {name}: на нових даних skill={ev['skill']:+.3f}, найнадійніші 20%: {ev['top20']}, найслабші 20%: {ev['bottom20']}")
        return {"w": [round(float(v), 5) for v in w_all], "feats": feats or FEATS, "oos": ev, "base": round(float(y.mean()), 3), "n": int(y.size)}
    models = {}
    if allX_t:
        models["touch"] = train(allX_t, ally_t, "дійде за 72 год")
    if allX_r:
        models["hold"] = train(allX_r, ally_r, "втримає після дотику")
        models["hold_touch"] = train(allX_a, ally_r, "втримає (з потоком ордерів при дотику)", FEATS + AFEATS)
    # події
    events = {}
    try:
        dates = {"FOMC": fomc_dates(), "CPI": bls_dates("CPI"), "NFP": bls_dates("NFP")}
        hours = {"FOMC": {True: 18, False: 19}, "CPI": {True: 12, False: 13}, "NFP": {True: 12, False: 13}}
        sups = {"CPI": surprises("CPI"), "NFP": surprises("NFP")}
        for ev, ds in dates.items():
            log(f"[memory] подія {ev}: {len(ds)} дат з {ds[0] if ds else '-'}")
            events[ev] = {"dates": len(ds), "assets": {}}
            for code in ASSETS:
                rr = event_reactions(ds, d1s.get(code) or {}, h1s.get(code), code in CRYPTO, hours[ev], sups.get(ev))
                if rr:
                    events[ev]["assets"][code] = rr
    except Exception as e:  # noqa: BLE001
        log(f"[memory] події: {str(e)[:150]}")
    os.makedirs("data", exist_ok=True)
    np.savez_compressed(OUT_NPZ, **{f"{c}_x": v[0] for c, v in analogs.items()}, **{f"{c}_y": v[1] for c, v in analogs.items()},
                        **{f"{c}_t": v[2] for c, v in analogs.items()})
    factors = factor_table(all_rows)
    log(f"[memory] фактори: {json.dumps(factors, ensure_ascii=False)}")
    res = {"updated": int(time.time()), "assets": per, "models": models, "events": events, "factors": factors,
           "params": {"step_h": STEP, "win_h": WIN, "fwd_h": FWD, "react_h": REACT}}
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False)
    log(f"[memory] готово за {time.time() - t0:.0f} с")
    return res


if __name__ == "__main__":
    r = run()
    print(json.dumps({k: v for k, v in r.items() if k != "assets"}, ensure_ascii=False)[:6000])
    for c, v in r["assets"].items():
        print(c, json.dumps(v["table"], ensure_ascii=False), "| нові дані:", json.dumps(v["table_oos"], ensure_ascii=False))
