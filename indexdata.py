"""Дані саме для Nasdaq-100 (NQ) і S&P 500 (ES): гамма-рівні з опціонів, сесійні рівні ф'ючерсів,
DIX/GEX (SqueezeMetrics) з перевіркою на історії, структура VIX, ліквідність ФРС, позиції фондів (CFTC COT),
широта ринку й мегакапи. Усе безплатне; кожне джерело кешується в state і не валить решту, якщо недоступне."""
from __future__ import annotations

import io
import math
import re
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import requests

import insights
from design import log

UA = insights.UA
NY = ZoneInfo("America/New_York")
IDX = {"NQ": {"fut": "NQ=F", "cboe": "_NDX", "etf": "QQQ", "eq": "QQQE", "cot": "209742", "name": "Nasdaq-100"},
       "ES": {"fut": "ES=F", "cboe": "_SPX", "etf": "SPY", "eq": "RSP", "cot": "13874A", "name": "S&P 500"}}
MEGA = ["NVDA", "AAPL", "MSFT", "AMZN", "GOOGL", "META", "AVGO", "TSLA"]


def _cached(state: dict, key: str, ttl: int, fn):
    c = state.setdefault("idx_cache", {})
    hit = c.get(key)
    if hit and time.time() - hit["t"] < ttl:
        return hit["d"]
    try:
        d = fn()
        if d:
            c[key] = {"t": time.time(), "d": d}
            return d
    except Exception as e:  # noqa: BLE001
        log(f"[index] {key}: {str(e)[:120]}")
    return hit["d"] if hit else None


def _chart(sym: str, interval: str, rng: str) -> dict | None:
    import levels
    try:
        return levels.ohlcv(sym, interval, rng)
    except Exception as e:  # noqa: BLE001
        log(f"[index] yahoo {sym}: {str(e)[:80]}")
        return None


# ------------------------------------------------------------------ 1. гамма-рівні з опціонів
def _bs_gamma(S, K, T, iv):
    if S <= 0 or K <= 0 or T <= 0 or iv <= 0:
        return 0.0
    d1 = (math.log(S / K) + 0.5 * iv * iv * T) / (iv * math.sqrt(T))
    return math.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi) / (S * iv * math.sqrt(T))


def _bs_price(S, K, T, iv, call):
    if T <= 0 or iv <= 0:
        return max(0.0, (S - K) if call else (K - S))
    d1 = (math.log(S / K) + 0.5 * iv * iv * T) / (iv * math.sqrt(T))
    d2 = d1 - iv * math.sqrt(T)
    N = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))  # noqa: E731
    return S * N(d1) - K * N(d2) if call else K * N(-d2) - S * N(-d1)


def _iv_from(price, S, K, T, call):
    lo, hi = 0.01, 3.0
    if price <= max(0.0, (S - K) if call else (K - S)) + 1e-6:
        return None
    for _ in range(50):
        mid = (lo + hi) / 2
        if _bs_price(S, K, T, mid, call) > price:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def _chain_cboe(code: str) -> tuple[float, list] | None:
    """Ланцюг опціонів CBOE (із затримкою 15 хв): [(strike, T років, call?, OI, iv)]."""
    r = requests.get(f"https://cdn.cboe.com/api/global/delayed_quotes/options/{IDX[code]['cboe']}.json",
                     headers=UA, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"CBOE {r.status_code}")
    d = r.json()["data"]
    S = float(d.get("current_price") or d.get("close"))
    now = datetime.now(timezone.utc)
    out = []
    for o in d["options"]:
        m = re.match(r"^[A-Z]+W?(\d{6})([CP])(\d{8})$", o["option"])
        if not m:
            continue
        exp = datetime.strptime(m.group(1), "%y%m%d").replace(hour=21, tzinfo=timezone.utc)
        T = (exp - now).total_seconds() / (365 * 86400)
        if T <= 0 or T > 0.25:
            continue
        K = int(m.group(3)) / 1000
        oi = float(o.get("open_interest") or 0)
        iv = float(o.get("iv") or 0)
        if oi > 0 and iv > 0 and abs(K / S - 1) < 0.12:
            out.append((K, T, m.group(2) == "C", oi, iv))
    return S, out


def _chain_yahoo(code: str) -> tuple[float, list] | None:
    """Ланцюг опціонів ETF (QQQ/SPY) з Yahoo через бібліотеку yfinance: експірації до ~45 днів."""
    import yfinance as yf
    tk = yf.Ticker(IDX[code]["etf"])
    S = float(tk.history(period="5d")["Close"].iloc[-1])
    now = datetime.now(timezone.utc)
    out = []
    for ex in tk.options[:14]:
        exp = datetime.strptime(ex, "%Y-%m-%d").replace(hour=21, tzinfo=timezone.utc)
        T = (exp - now).total_seconds() / (365 * 86400)
        if T <= 0 or T > 0.13:
            continue
        ch = tk.option_chain(ex)
        for df, call in ((ch.calls, True), (ch.puts, False)):
            for K, oi, iv in zip(df["strike"], df["openInterest"].fillna(0), df["impliedVolatility"].fillna(0)):
                if oi > 0 and 0.03 < iv < 1.5 and abs(K / S - 1) < 0.12:
                    out.append((float(K), T, call, float(oi), float(iv)))
    return (S, out) if out else None


def _chain_nasdaq(code: str) -> tuple[float, list] | None:
    """Запасне джерело: ланцюг ETF (QQQ/SPY) з Nasdaq; iv рахуємо з середньої ціни."""
    import extras
    etf = IDX[code]["etf"]
    today = datetime.now(NY).date()
    j = extras.nasdaq_json(f"https://api.nasdaq.com/api/quote/{etf}/option-chain",
                           {"assetclass": "etf", "limit": 3000, "fromdate": f"{today:%Y-%m-%d}",
                            "todate": f"{today + timedelta(days=45):%Y-%m-%d}", "excode": "oprac",
                            "callput": "callput", "money": "all", "type": "all"}, ttl=6 * 3600)
    data = j.get("data") or {}
    m = re.search(r"\$([\d,.]+)", data.get("lastTrade") or "")
    if not m:
        return None
    S = float(m.group(1).replace(",", ""))
    f = lambda x: float(str(x).replace(",", "")) if x not in (None, "", "--") else 0.0  # noqa: E731
    now = datetime.now(timezone.utc)
    out, cur = [], None
    for r in ((data.get("table") or {}).get("rows")) or []:
        if r.get("expirygroup"):
            try:
                cur = datetime.strptime(r["expirygroup"], "%B %d, %Y").replace(hour=21, tzinfo=timezone.utc)
            except ValueError:
                cur = None
            continue
        if not cur or not r.get("strike"):
            continue
        K = f(r["strike"])
        T = (cur - now).total_seconds() / (365 * 86400)
        if T <= 0 or abs(K / S - 1) > 0.12:
            continue
        for call, pre in ((True, "c_"), (False, "p_")):
            oi = f(r.get(pre + "Openinterest"))
            bid, ask = f(r.get(pre + "Bid")), f(r.get(pre + "Ask"))
            if oi <= 0 or ask <= 0:
                continue
            iv = _iv_from((bid + ask) / 2, S, K, T, call)
            if iv:
                out.append((K, T, call, oi, iv))
    return S, out


def gamma_levels(code: str, fut_price: float, state: dict) -> dict | None:
    """Call wall, put wall, zero gamma і очікуваний рух — у цінах ф'ючерса (масштабуємо від індексу/ETF)."""
    def calc():
        res, src = None, None
        for name, fn in (("CBOE", _chain_cboe), (IDX[code]["etf"] + " (Yahoo)", _chain_yahoo), (IDX[code]["etf"] + " (Nasdaq)", _chain_nasdaq)):
            try:
                res = fn(code)
                if res and res[1]:
                    src = name
                    break
            except Exception as e:  # noqa: BLE001
                log(f"[index] опціони {code} {name}: {str(e)[:80]}")
        if not res:
            return None
        S, ch = res
        if not ch:
            return None
        Ks = np.array([c[0] for c in ch])
        Ts = np.array([c[1] for c in ch])
        call = np.array([c[2] for c in ch])
        oi = np.array([c[3] for c in ch])
        iv = np.array([c[4] for c in ch])
        sign = np.where(call, 1.0, -1.0)

        def gex_at(s):
            d1 = (np.log(s / Ks) + 0.5 * iv ** 2 * Ts) / (iv * np.sqrt(Ts))
            g = np.exp(-0.5 * d1 ** 2) / np.sqrt(2 * np.pi) / (s * iv * np.sqrt(Ts))
            return g * oi * 100 * s * s * 0.01 * sign  # $ на 1% руху
        g0 = gex_at(S)
        strikes = np.unique(Ks)
        by = {k: float(g0[Ks == k].sum()) for k in strikes}
        calls = {k: float(g0[(Ks == k) & call].sum()) for k in strikes}
        puts = {k: float(g0[(Ks == k) & ~call].sum()) for k in strikes}
        cw = max((k for k in strikes if k >= S), key=lambda k: calls[k], default=None)
        pw = min((k for k in strikes if k <= S), key=lambda k: puts[k], default=None)
        grid = np.linspace(S * 0.92, S * 1.08, 161)
        tot = np.array([gex_at(s).sum() for s in grid])
        flip = None
        for i in range(1, len(grid)):
            if tot[i - 1] < 0 <= tot[i] or tot[i - 1] > 0 >= tot[i]:
                cand = grid[i - 1] + (grid[i] - grid[i - 1]) * (-tot[i - 1]) / (tot[i] - tot[i - 1])
                if flip is None or abs(cand - S) < abs(flip - S):
                    flip = float(cand)
        near = Ts == Ts.min()
        atm = float(np.median(iv[near & (np.abs(Ks / S - 1) < 0.01)])) if (near & (np.abs(Ks / S - 1) < 0.01)).any() else float(np.median(iv))
        return {"S": S, "src": src, "cw": cw, "pw": pw, "flip": flip, "total": float(g0.sum()),
                "iv": atm, "top": sorted(((float(k), v) for k, v in by.items()), key=lambda x: -abs(x[1]))[:6]}
    g = _cached(state, f"gamma_{code}", 3600, calc)
    if not g:
        return None
    k = fut_price / g["S"]  # індекс/ETF → ціна ф'ючерса
    sc = lambda x: round(x * k, 2) if x else None  # noqa: E731
    em_d = fut_price * g["iv"] / math.sqrt(252)
    return {"src": g["src"], "call_wall": sc(g["cw"]), "put_wall": sc(g["pw"]), "flip": sc(g["flip"]),
            "positive": g["total"] > 0, "total_bn": round(g["total"] / 1e9, 2),
            "em_day": round(em_d, 2), "em_week": round(em_d * math.sqrt(5), 2), "iv": round(g["iv"] * 100, 1),
            "big": [{"p": sc(s), "gex_bn": round(v / 1e9, 2)} for s, v in g["top"]]}


# ------------------------------------------------------------------ 2. сесійні рівні ф'ючерса
def session_levels(code: str) -> dict | None:
    """Нічна сесія, відкриття основної (9:30 Нью-Йорк = 15:30 Берлін), перша година (initial balance), VWAP учора."""
    d = _chart(IDX[code]["fut"], "5m", "5d")
    if not d or len(d["c"]) < 100:
        return None
    t = [datetime.fromtimestamp(x, NY) for x in d["t"]]
    now = datetime.now(NY)
    rth = lambda dt: dt.weekday() < 5 and (9, 30) <= (dt.hour, dt.minute) < (16, 0)  # noqa: E731
    rdays = sorted({x.date() for x in t if rth(x)})
    if not rdays:
        return None
    live = rdays[-1] == now.date() and rth(now)
    done = [dd for dd in rdays if dd < now.date() or (dd == now.date() and now.hour >= 16)]
    out = {}
    if done:
        pd_ = done[-1]
        ii = [i for i, x in enumerate(t) if x.date() == pd_ and rth(x)]
        h, lo, c, v = d["h"][ii], d["l"][ii], d["c"][ii], d["v"][ii]
        out["prev_high"], out["prev_low"], out["prev_close"] = float(h.max()), float(lo.min()), float(c[-1])
        if v.sum() > 0:
            out["prev_vwap"] = float((((h + lo + c) / 3) * v).sum() / v.sum())
        end = t[ii[-1]]
        on = [i for i, x in enumerate(t) if x > end and not rth(x)]
        if live:
            on = [i for i in on if t[i].date() <= now.date() and t[i] < datetime.combine(now.date(), datetime.min.time(), NY).replace(hour=9, minute=30)]
        if on:
            out["on_high"], out["on_low"] = float(d["h"][on].max()), float(d["l"][on].min())
    if live:
        ii = [i for i, x in enumerate(t) if x.date() == now.date() and rth(x)]
        out["rth_open"] = float(d["o"][ii[0]])
        ib = [i for i in ii if (t[i].hour, t[i].minute) < (10, 30)]
        out["ib_high"], out["ib_low"] = float(d["h"][ib].max()), float(d["l"][ib].min())
        out["ib_done"] = (now.hour, now.minute) >= (10, 30)
    out["rth_now"] = live
    return {k: (round(v, 2) if isinstance(v, float) else v) for k, v in out.items()}


# ------------------------------------------------------------------ 3. DIX / GEX з перевіркою на історії
def dix_gex(state: dict) -> dict | None:
    def calc():
        txt = requests.get("https://squeezemetrics.com/monitor/static/DIX.csv", headers=UA, timeout=30).text
        rows = [ln.split(",") for ln in txt.strip().splitlines()[1:]]
        a = np.array([[float(r[1]), float(r[2]), float(r[3])] for r in rows if len(r) >= 4])
        dates = [r[0] for r in rows if len(r) >= 4]
        px, dix, gex = a[:, 0], a[:, 1], a[:, 2]
        fwd = np.full(len(px), np.nan)
        fwd[:-5] = px[5:] / px[:-5] - 1
        rng1 = np.full(len(px), np.nan)
        rng1[:-1] = np.abs(px[1:] / px[:-1] - 1)
        cut = int(len(px) * 0.7)

        def stat(mask):
            m = mask & np.isfinite(fwd)
            r = mask & np.isfinite(rng1)
            if m.sum() < 30:
                return None
            # стійкість: окремо стара (70%) і нова (30%) історія
            old, new = m.copy(), m.copy()
            old[cut:], new[:cut] = False, False
            return {"n": int(m.sum()), "up5": round(float((fwd[m] > 0).mean()), 3), "avg5": round(float(fwd[m].mean() * 100), 2),
                    "move1": round(float(rng1[r].mean() * 100), 2),
                    "up5_old": round(float((fwd[old] > 0).mean()), 3) if old.sum() > 20 else None,
                    "up5_new": round(float((fwd[new] > 0).mean()), 3) if new.sum() > 20 else None}
        base = stat(np.ones(len(px), bool))
        dq = np.nanpercentile(dix, [20, 80])
        res = {"date": dates[-1], "dix": round(float(dix[-1]) * 100, 1), "gex_bn": round(float(gex[-1]) / 1e9, 2),
               "dix_pct": round(float((dix < dix[-1]).mean()) * 100), "gex_pct": round(float((gex < gex[-1]).mean()) * 100),
               "base": base, "dix_high": stat(dix >= dq[1]), "dix_low": stat(dix <= dq[0]),
               "gex_neg": stat(gex < 0), "gex_pos": stat(gex > 0), "dix_hi_thr": round(float(dq[1]) * 100, 1),
               "dix_lo_thr": round(float(dq[0]) * 100, 1), "since": dates[0][:4]}
        return res
    return _cached(state, "dixgex", 6 * 3600, calc)


# ------------------------------------------------------------------ 4. структура VIX
def vix_structure(state: dict) -> dict | None:
    def calc():
        out = {}
        for k, s in (("vix9d", "^VIX9D"), ("vix", "^VIX"), ("vix3m", "^VIX3M")):
            d = _chart(s, "1d", "10y")
            if d:
                out[k] = d
        if "vix" not in out or "vix3m" not in out:
            return None
        v, v3 = out["vix"], out["vix3m"]
        dv, d3 = (v["t"] // 86400).astype(int), (v3["t"] // 86400).astype(int)
        common = np.intersect1d(dv, d3)
        if not common.size:
            return None
        vv = v["c"][np.searchsorted(dv, common)]
        v33 = v3["c"][np.searchsorted(d3, common)]
        common = common * 86400
        ratio = vv / v33
        spx = _chart("^GSPC", "1d", "10y")
        hist = None
        if spx:
            # як S&P поводився через 5 і 20 днів, коли VIX був вищий за VIX3M (паніка, «бекуордація»)
            pi = np.minimum(np.searchsorted((spx["t"] // 86400).astype(int) * 86400, common), len(spx["c"]) - 1)
            ok = pi + 20 < len(spx["c"])
            f5 = np.where(ok, spx["c"][np.minimum(pi + 5, len(spx["c"]) - 1)] / spx["c"][pi] - 1, np.nan)
            f20 = np.where(ok, spx["c"][np.minimum(pi + 20, len(spx["c"]) - 1)] / spx["c"][pi] - 1, np.nan)
            inv = (ratio > 1) & np.isfinite(f20)
            allm = np.isfinite(f20)
            if inv.sum() >= 20:
                hist = {"n_days": int(inv.sum()), "up20": round(float((f20[inv] > 0).mean()), 3),
                        "avg20": round(float(np.nanmean(f20[inv]) * 100), 2), "base_up20": round(float((f20[allm] > 0).mean()), 3),
                        "base_avg20": round(float(np.nanmean(f20[allm]) * 100), 2), "up5": round(float((f5[inv] > 0).mean()), 3)}
        return {"vix": round(float(vv[-1]), 2), "vix3m": round(float(v33[-1]), 2),
                "vix9d": round(float(out["vix9d"]["c"][-1]), 2) if "vix9d" in out else None,
                "ratio": round(float(ratio[-1]), 3), "inverted": bool(ratio[-1] > 1), "hist": hist}
    return _cached(state, "vixts", 3600, calc)


# ------------------------------------------------------------------ 5. ліквідність: зворотне РЕПО ФРС + рахунок Мінфіну
def liquidity(state: dict) -> dict | None:
    def calc():
        start = (datetime.now(timezone.utc) - timedelta(days=45)).strftime("%Y-%m-%d")
        rr = requests.get("https://markets.newyorkfed.org/api/rp/reverserepo/propositions/search.json",
                          params={"startDate": start}, headers=UA, timeout=20).json()
        ops = (rr.get("repo") or {}).get("operations") or []
        rrp = sorted(((o["operationDate"], float(o.get("totalAmtAccepted") or 0) / 1e9) for o in ops))
        tg = requests.get("https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/dts/operating_cash_balance",
                          params={"sort": "-record_date", "page[size]": 60,
                                  "filter": "account_type:eq:Treasury General Account (TGA) Closing Balance"},
                          headers=UA, timeout=20).json()
        tga = sorted(((x["record_date"], float(x.get("open_today_bal") or x.get("close_today_bal") or 0) / 1e3)
                      for x in tg.get("data") or []))
        if not rrp and not tga:
            return None
        res = {}
        if rrp:
            res["rrp_bn"] = round(rrp[-1][1], 1)
            old = [v for dd, v in rrp if dd <= (datetime.now(timezone.utc) - timedelta(days=28)).strftime("%Y-%m-%d")]
            res["rrp_chg4w"] = round(rrp[-1][1] - old[-1], 1) if old else None
        if tga:
            res["tga_bn"] = round(tga[-1][1], 1)
            old = [v for dd, v in tga if dd <= (datetime.now(timezone.utc) - timedelta(days=28)).strftime("%Y-%m-%d")]
            res["tga_chg4w"] = round(tga[-1][1] - old[-1], 1) if old else None
            res["tga_date"] = tga[-1][0]
        # гроші, що виходять з РЕПО і з рахунку Мінфіну, потрапляють у ринок (і навпаки)
        ch = -(res.get("rrp_chg4w") or 0) - (res.get("tga_chg4w") or 0)
        res["net_chg4w"] = round(ch, 1)
        return res
    return _cached(state, "liq", 12 * 3600, calc)


# ------------------------------------------------------------------ 6. позиції фондів (CFTC COT, звіт TFF)
def cot(code: str, state: dict) -> dict | None:
    def calc():
        j = requests.get("https://publicreporting.cftc.gov/resource/gpe5-46if.json",
                         params={"cftc_contract_market_code": IDX[code]["cot"], "$order": "report_date_as_yyyy_mm_dd DESC",
                                 "$limit": 160}, headers=UA, timeout=30).json()
        if not j:
            return None
        lev = np.array([float(x["lev_money_positions_long"]) - float(x["lev_money_positions_short"]) for x in j][::-1])
        am = np.array([float(x["asset_mgr_positions_long"]) - float(x["asset_mgr_positions_short"]) for x in j][::-1])
        return {"date": j[0]["report_date_as_yyyy_mm_dd"][:10], "lev_net": int(lev[-1]), "am_net": int(am[-1]),
                "lev_pct": round(float((lev < lev[-1]).mean()) * 100), "am_pct": round(float((am < am[-1]).mean()) * 100),
                "lev_chg": int(lev[-1] - lev[-2]) if len(lev) > 1 else 0, "years": round(len(lev) / 52, 1)}
    return _cached(state, f"cot_{code}", 24 * 3600, calc)


# ------------------------------------------------------------------ 7. широта ринку і мегакапи
def breadth(code: str, state: dict) -> dict | None:
    def calc():
        cap, eq = _chart(IDX[code]["etf"], "1d", "6mo"), _chart(IDX[code]["eq"], "1d", "6mo")
        res = {}
        if cap and eq:
            n = min(len(cap["c"]), len(eq["c"]))
            r = eq["c"][-n:] / cap["c"][-n:]
            res["eq_vs_cap_20d"] = round(float((r[-1] / r[-21] - 1) * 100), 2) if n > 21 else None
            res["cap_20d"] = round(float((cap["c"][-1] / cap["c"][-21] - 1) * 100), 2) if n > 21 else None
        mg = []
        for s in MEGA:
            d = _chart(s, "1d", "1mo")
            if d and len(d["c"]) > 6:
                mg.append({"s": s, "d1": round(float((d["c"][-1] / d["c"][-2] - 1) * 100), 2),
                           "d5": round(float((d["c"][-1] / d["c"][-6] - 1) * 100), 2)})
        res["mega"] = mg
        return res or None
    return _cached(state, f"breadth_{code}", 3600, calc)


# ------------------------------------------------------------------ усе разом: дані + пояснення простими словами
def overview(code: str, fut_price: float, state: dict) -> dict:
    out = {"gamma": gamma_levels(code, fut_price, state), "session": session_levels(code), "dixgex": dix_gex(state),
           "vix": vix_structure(state), "liq": liquidity(state), "cot": cot(code, state), "breadth": breadth(code, state)}
    out["lines"] = explain(code, fut_price, out)
    return out


def _f(x):
    return f"{x:,.0f}".replace(",", " ") if x is not None else "—"


def explain(code: str, p: float, o: dict) -> list[str]:
    L = []
    g = o.get("gamma")
    if g:
        pos = "позитивна" if g["positive"] else "негативна"
        txt = (f"Опціони ({g['src']}): гамма {pos} — " + ("ринок зазвичай гасить рухи, торгується спокійніше" if g["positive"]
               else "дилери підсилюють рухи, різкі ривки ймовірніші"))
        lv = []
        if g.get("call_wall"):
            lv.append(f"стеля від опціонів (call wall) {_f(g['call_wall'])}")
        if g.get("put_wall"):
            lv.append(f"підлога (put wall) {_f(g['put_wall'])}")
        if g.get("flip"):
            lv.append(f"межа спокій/турбулентність (gamma flip) {_f(g['flip'])}" + (" — ціна вище" if p > g["flip"] else " — ціна нижче"))
        if lv:
            j = "; ".join(lv)
            txt += ". " + j[0].upper() + j[1:]
        txt += f". Очікуваний рух з опціонів: ±{_f(g['em_day'])} за день, ±{_f(g['em_week'])} за тиждень"
        L.append(txt)
    s = o.get("session")
    if s:
        bits = []
        if s.get("on_high"):
            bits.append(f"нічна сесія {_f(s['on_low'])}–{_f(s['on_high'])}")
        if s.get("rth_open"):
            bits.append(f"відкриття {_f(s['rth_open'])}")
        if s.get("ib_high"):
            bits.append(f"перша година {_f(s['ib_low'])}–{_f(s['ib_high'])}" + ("" if s.get("ib_done") else " (ще формується)"))
        if s.get("prev_high"):
            bits.append(f"учора {_f(s['prev_low'])}–{_f(s['prev_high'])}, закриття {_f(s['prev_close'])}")
        if s.get("prev_vwap"):
            bits.append(f"VWAP учора {_f(s['prev_vwap'])}")
        if bits:
            L.append("Сесійні рівні ф'ючерса: " + "; ".join(bits))
    d = o.get("dixgex")
    if d:
        t = f"Дарк-пули (DIX) {d['dix']}% — вище, ніж у {d['dix_pct']}% днів з {d['since']}"
        x = d.get("dix_high") if d["dix"] >= d["dix_hi_thr"] else d.get("dix_low") if d["dix"] <= d["dix_lo_thr"] else None
        if x and d.get("base"):
            t += (f"; за схожого DIX S&P за 5 днів ріс у {x['up5']:.0%} випадків (звичайно {d['base']['up5']:.0%})")
        gx = d.get("gex_neg") if d["gex_bn"] < 0 else d.get("gex_pos")
        if gx:
            t += (f". Загальна гамма {'негативна' if d['gex_bn'] < 0 else 'позитивна'}: середній денний рух S&P у такі дні "
                  f"±{gx['move1']:.2f}% (звичайно ±{d['base']['move1']:.2f}%)")
        L.append(t)
    v = o.get("vix")
    if v:
        t = f"VIX {v['vix']} (на 9 днів {v['vix9d']}, на 3 місяці {v['vix3m']})"
        if v["inverted"]:
            t += " — короткий страх вищий за довгий: паніка"
            h = v.get("hist")
            if h:
                t += f"; історично після такого S&P за місяць ріс у {h['up20']:.0%} випадків (звичайно {h['base_up20']:.0%})"
        else:
            t += " — спокійна структура, паніки немає"
        L.append(t)
    q = o.get("liq")
    if q and q.get("net_chg4w") is not None:
        n = q["net_chg4w"]
        L.append(f"Ліквідність ФРС/Мінфіну за 4 тижні: {'+' if n >= 0 else ''}{n:.0f} млрд $ "
                 + ("— гроші надходять у систему (підтримка ринку)" if n > 25 else "— гроші забирають із системи (тиск)" if n < -25 else "— без суттєвих змін"))
    c = o.get("cot")
    if c:
        side = "у шортах" if c["lev_net"] < 0 else "у лонгах"
        if c["lev_pct"] <= 10:
            ext = f" — найпесимістичніша позиція за {c['years']:.0f} р. (такі перекоси часто передують розворотам угору)"
        elif c["lev_pct"] >= 90:
            ext = f" — найоптимістичніша позиція за {c['years']:.0f} р. (натовп у лонгах — ризик розвороту вниз)"
        else:
            ext = f" — у звичайних межах за {c['years']:.0f} р."
        chg = c["lev_chg"]
        L.append(f"Хедж-фонди (COT, звіт {c['date']}): нетто {side} {_f(abs(c['lev_net']))} контрактів"
                 f" (за тиждень {'+' if chg >= 0 else '−'}{_f(abs(chg))}){ext}")
    b = o.get("breadth")
    if b:
        if b.get("eq_vs_cap_20d") is not None:
            e = b["eq_vs_cap_20d"]
            L.append("Широта: " + ("більшість акцій іде разом з індексом" if e >= -0.5 else
                                   f"рівноважений індекс відстає на {abs(e):.1f}% за місяць — ріст тримається на кількох гігантах"))
        if b.get("mega"):
            L.append("Лідери за день: " + ", ".join(f"{m['s']} {'+' if m['d1'] >= 0 else ''}{m['d1']:.1f}%" for m in b["mega"]))
    return L


def chart_lines(o: dict) -> list:
    """Лінії для графіка: гамма-рівні й сесійні рівні."""
    out = []
    g = o.get("gamma") or {}
    for k, t in (("call_wall", "call wall"), ("put_wall", "put wall"), ("flip", "gamma flip")):
        if g.get(k):
            out.append({"p": g[k], "t": t, "k": "gamma"})
    s = o.get("session") or {}
    for k, t in (("on_high", "ніч max"), ("on_low", "ніч min"), ("ib_high", "IB max"), ("ib_low", "IB min"),
                 ("prev_vwap", "VWAP учора"), ("rth_open", "відкриття")):
        if s.get(k):
            out.append({"p": s[k], "t": t, "k": "sess"})
    return out
