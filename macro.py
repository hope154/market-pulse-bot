"""Додаткові джерела для аналізу: офіційні цифри (BLS), ставки (FRED), волатильність (VIX/MOVE),
стейблкоїни (DefiLlama), потоки в біткоїн-ETF (Farside), очікування щодо ФРС (Kalshi).
Усе безплатне, без ключів; кожна функція тихо повертає None/{} при збої."""

import csv
import html
import io
import os
import re
import sys
import time
from datetime import datetime, timezone

import requests

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}
_cache: dict = {}


def log(msg: str):
    print(msg, file=sys.stderr)


def cached(key, ttl, fn):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    val = fn()
    _cache[key] = (time.time(), val)
    return val


def _num(s) -> float | None:
    """'0.3%' -> 0.3, '55K' -> 55, '-0.1%' -> -0.1, '1.2M' -> 1200 (тис.)."""
    if s is None:
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", str(s).replace(",", ""))
    if not m:
        return None
    v = float(m.group(0))
    if str(s).strip().upper().endswith("M"):
        v *= 1000
    return v


# ---------------------------------------------------------------- BLS: офіційні цифри CPI / PPI / NFP
BLS_URL = "https://api.bls.gov/publicAPI/v1/timeseries/data/"
# title_en з календаря -> (серія, як рахувати)
BLS_SERIES = {
    "CPI m/m": ("CUSR0000SA0", "mm"), "Core CPI m/m": ("CUSR0000SA0L1E", "mm"),
    "CPI y/y": ("CUUR0000SA0", "yy"), "Core CPI y/y": ("CUUR0000SA0L1E", "yy"),
    "PPI m/m": ("WPSFD4", "mm"), "Core PPI m/m": ("WPSFD49104", "mm"),
    "Non-Farm Employment Change": ("CES0000000001", "diff"), "Unemployment Rate": ("LNS14000000", "level"),
}
MAIN_TITLE = {"CPI": "CPI m/m", "PPI": "PPI m/m", "NFP": "Non-Farm Employment Change"}


def bls_fetch(series: list[str]) -> dict:
    r = requests.post(BLS_URL, json={"seriesid": series}, headers=UA, timeout=20)
    j = r.json()
    if j.get("status") != "REQUEST_SUCCEEDED":
        raise RuntimeError(f"BLS: {j.get('status')} {j.get('message')}")
    out = {}
    for s in j["Results"]["series"]:
        rows = [d for d in s["data"] if d.get("period", "").startswith("M") and d["period"] != "M13"]
        rows.sort(key=lambda d: (int(d["year"]), int(d["period"][1:])), reverse=True)
        out[s["seriesID"]] = [(int(d["year"]), int(d["period"][1:]), float(d["value"])) for d in rows if d["value"] not in ("-", "")]
    return out


def _calc(rows, how):
    if len(rows) < 2:
        return None
    if how == "mm":
        return round((rows[0][2] / rows[1][2] - 1) * 100, 1)
    if how == "diff":
        return round(rows[0][2] - rows[1][2])
    if how == "level":
        return rows[0][2]
    if how == "yy":
        y, m = rows[0][0], rows[0][1]
        prev = next((v for yy, mm, v in rows if yy == y - 1 and mm == m), None)
        return round((rows[0][2] / prev - 1) * 100, 1) if prev else None
    return None


def _fmt(title: str, v: float) -> str:
    if "Employment Change" in title:
        return f"{v:+.0f}K"
    return f"{v:.1f}%"


def bls_release(group: str, items: list[dict], release_ts: int) -> dict:
    """Факт щойно опублікованого звіту BLS. {} — якщо ще не оновилось або це не BLS-звіт."""
    titles = [e["title_en"] for e in items if e.get("title_en") in BLS_SERIES]
    if not titles or group not in MAIN_TITLE:
        return {}
    try:
        data = bls_fetch(sorted({BLS_SERIES[t][0] for t in titles}))
    except Exception as e:  # noqa: BLE001
        log(f"[macro] BLS: {str(e)[:120]}")
        return {}
    rel = datetime.fromtimestamp(release_ts, timezone.utc)
    want = (rel.year, rel.month - 1) if rel.month > 1 else (rel.year - 1, 12)
    lines, main = [], None
    for e in items:
        t = e.get("title_en")
        if t not in BLS_SERIES:
            continue
        sid, how = BLS_SERIES[t]
        rows = data.get(sid) or []
        if not rows or (rows[0][0], rows[0][1]) != want:
            continue  # BLS ще не оновив дані за потрібний місяць
        v = _calc(rows, how)
        if v is None:
            continue
        fc = _num(e.get("forecast"))
        verdict = None
        if fc is not None:
            verdict = "inline" if abs(v - fc) < (0.05 if how != "diff" else 0.5) else ("above" if v > fc else "below")
        lines.append({"title": t, "title_uk": e.get("title_uk") or t, "actual": _fmt(t, v),
                      "forecast": e.get("forecast") or "", "verdict": verdict})
        if t == MAIN_TITLE[group]:
            main = lines[-1]
    if not lines:
        return {}
    main = main or lines[0]
    return {"actual": main["actual"], "forecast": main["forecast"], "verdict": main["verdict"],
            "lines": lines, "source": "BLS"}


# ---------------------------------------------------------------- FRED: ставки облігацій
def yields() -> dict:
    """Дохідність 2 і 10 років, спред, інфляційні очікування на 10 років + зміна за день (б.п.)."""
    def f():
        r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv",
                         params={"id": "DGS2,DGS10,T10YIE"}, headers=UA, timeout=(8, 30))
        rows = list(csv.reader(io.StringIO(r.text)))
        head, body = rows[0], rows[1:]
        out = {}
        for i, col in enumerate(head[1:], start=1):
            vals = [(row[0], float(row[i])) for row in body if len(row) > i and row[i] not in ("", ".")]
            if len(vals) >= 2:
                out[col] = {"v": vals[-1][1], "d": round((vals[-1][1] - vals[-2][1]) * 100), "date": vals[-1][0]}
        return out
    if os.environ.get("USE_FRED") == "1":  # FRED не відповідає серверам GitHub — за замовчуванням вимкнено
        try:
            return cached("fred", 3 * 3600, f)
        except Exception as e:  # noqa: BLE001
            log(f"[macro] FRED: {str(e)[:120]} — беру з Yahoo")
    try:  # запасний варіант: Yahoo (^TNX — 10 років, 2YY=F — 2 роки), зміна від учорашнього закриття
        import quotes

        out = {}
        for sym, col in (("^TNX", "DGS10"), ("2YY=F", "DGS2")):
            p, c = quotes.quote(sym, ttl=600)
            prev = p / (1 + c / 100) if c > -100 else p
            out[col] = {"v": p, "d": round((p - prev) * 100), "date": datetime.now(timezone.utc).strftime("%Y-%m-%d")}
        _cache["fred"] = (time.time() - 2 * 3600, out)  # наступна спроба FRED — за годину
        return out
    except Exception as e:  # noqa: BLE001
        log(f"[macro] yields Yahoo: {str(e)[:120]}")
        return {}


# ---------------------------------------------------------------- VIX / MOVE
def vol() -> dict:
    import quotes

    out = {}
    for sym, name in (("^VIX", "VIX"), ("^MOVE", "MOVE")):
        try:
            p, c = quotes.quote(sym, ttl=600)
            out[name] = (p, c)
        except Exception as e:  # noqa: BLE001
            log(f"[macro] {name}: {str(e)[:80]}")
    return out


def vix_word(v: float) -> str:
    return "спокій" if v < 15 else "звичайна нервовість" if v < 20 else "підвищений страх" if v < 30 else "паніка"


# ---------------------------------------------------------------- стейблкоїни
def stables() -> dict:
    def f():
        a = requests.get("https://stablecoins.llama.fi/stablecoincharts/all", headers=UA, timeout=20).json()
        last = a[-1]["totalCirculating"]["peggedUSD"]
        wk = a[-8]["totalCirculating"]["peggedUSD"] if len(a) >= 8 else None
        mo = a[-31]["totalCirculating"]["peggedUSD"] if len(a) >= 31 else None
        return {"total": last, "w": (last - wk) if wk else None, "m": (last - mo) if mo else None}
    try:
        return cached("stables", 3 * 3600, f)
    except Exception as e:  # noqa: BLE001
        log(f"[macro] stables: {str(e)[:120]}")
        return {}


# ---------------------------------------------------------------- потоки в біткоїн-ETF (Farside)
def etf_flows() -> dict:
    """Останній день із даними, сума за 5 торгових днів (млн $)."""
    def f():
        r = requests.get("https://farside.co.uk/bitcoin-etf-flow-all-data/", headers=UA, timeout=25)
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        days = []
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", r.text, re.S):
            cells = [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)]
            if len(cells) < 3 or not re.match(r"\d{2} \w{3} \d{4}", cells[0]):
                continue
            tot = cells[-1].replace(",", "")
            if tot in ("-", ""):
                continue
            neg = tot.startswith("(")
            try:
                v = float(tot.strip("()"))
            except ValueError:
                continue
            # день без торгів має «-» у всіх фондах і 0.0 у сумі — пропускаємо
            if v == 0 and all(c in ("-", "") for c in cells[1:-1]):
                continue
            days.append((cells[0], -v if neg else v))
        if not days:
            raise RuntimeError("таблиця не знайдена")
        last5 = days[-5:]
        return {"day": days[-1][0], "last": days[-1][1], "sum5": sum(v for _, v in last5), "n5": len(last5)}
    try:
        return cached("etf", 3 * 3600, f)
    except Exception as e:  # noqa: BLE001
        log(f"[macro] ETF flows: {str(e)[:120]}")
        return {}


# ---------------------------------------------------------------- Kalshi: що ринок чекає від ФРС
def kalshi_fed() -> dict:
    def f():
        r = requests.get("https://api.elections.kalshi.com/trade-api/v2/events",
                         params={"series_ticker": "KXFEDDECISION", "status": "open", "with_nested_markets": "true", "limit": 3},
                         headers=UA, timeout=20).json()
        evs = sorted(r.get("events") or [], key=lambda e: min(m.get("close_time", "9") for m in e.get("markets") or [{}]))
        if not evs:
            return {}
        e = evs[0]
        probs = []
        for m in e.get("markets") or []:
            bid, ask = float(m.get("yes_bid_dollars") or 0), float(m.get("yes_ask_dollars") or 0)
            p = (bid + ask) / 2 if ask else float(m.get("last_price_dollars") or 0)
            probs.append((m.get("yes_sub_title", ""), round(p * 100)))
        probs.sort(key=lambda x: -x[1])
        close = min(m.get("close_time", "") for m in e["markets"])
        return {"date": close[:10], "probs": probs}
    try:
        return cached("kalshi", 1800, f)
    except Exception as e:  # noqa: BLE001
        log(f"[macro] Kalshi: {str(e)[:120]}")
        return {}


FED_UK = {"Fed maintains rate": "без змін", "Hike 25bps": "підвищення на 0,25%", "Hike >25bps": "підвищення більше ніж на 0,25%",
          "Cut 25bps": "зниження на 0,25%", "Cut >25bps": "зниження більше ніж на 0,25%"}


def fed_line() -> str:
    k = kalshi_fed()
    if not k.get("probs"):
        return ""
    d = datetime.fromisoformat(k["date"])
    top = [f"{FED_UK.get(n, n)} — {p}%" for n, p in k["probs"] if p >= 5][:3]
    return f"Ставка ФРС {d:%d.%m} (ймовірності Kalshi): " + ", ".join(top)


# ---------------------------------------------------------------- блок для аналізу
def _bn(x: float) -> str:
    return f"${x / 1e9:,.1f} млрд".replace(",", " ")


def block_uk() -> tuple[list[str], list[str]]:
    """(рядки HTML для поста, сухі факти англ./цифрами для промпту ШІ)."""
    lines, facts = [], []
    y = yields()
    if y.get("DGS10") and y.get("DGS2"):
        t10, t2 = y["DGS10"], y["DGS2"]
        spread = (t10["v"] - t2["v"]) * 100
        s = (f"Облігації США: 10 років {t10['v']:.2f}% ({t10['d']:+d} б.п.), 2 роки {t2['v']:.2f}% ({t2['d']:+d} б.п.), "
             f"різниця {spread:+.0f} б.п.")
        if y.get("T10YIE"):
            s += f"; очікувана інфляція на 10 років {y['T10YIE']['v']:.2f}%"
        lines.append(html.escape(s) + f" (дані за {y['DGS10']['date'][8:10]}.{y['DGS10']['date'][5:7]})")
        facts.append(f"US10Y {t10['v']:.2f}% ({t10['d']:+d}bp), US2Y {t2['v']:.2f}% ({t2['d']:+d}bp)")
    v = vol()
    if v.get("VIX"):
        p, c = v["VIX"]
        s = f"VIX {p:.1f} ({c:+.1f}%) — {vix_word(p)}"
        if v.get("MOVE"):
            s += f"; MOVE {v['MOVE'][0]:.0f} (нервовість на ринку облігацій)"
        lines.append(html.escape(s))
        facts.append(f"VIX {p:.1f} ({c:+.1f}%)" + (f", MOVE {v['MOVE'][0]:.0f}" if v.get("MOVE") else ""))
    fl = fed_line()
    if fl:
        lines.append(html.escape(fl))
        facts.append(fl)
    e = etf_flows()
    if e:
        try:
            dd = datetime.strptime(e["day"], "%d %b %Y").strftime("%d.%m")
        except ValueError:
            dd = e["day"]
        m = lambda x: f"{x:+,.0f}".replace(",", " ") + " млн $"  # noqa: E731
        s = f"Біткоїн-ETF: {m(e['last'])} за {dd}, {m(e['sum5'])} за останні {e['n5']} торг. дн."
        s += " — гроші заходять" if e["sum5"] > 0 else " — гроші виходять"
        lines.append(html.escape(s))
        facts.append(f"BTC ETF flows: {e['last']:+.0f}m last day, {e['sum5']:+.0f}m over {e['n5']} days")
    st = stables()
    if st.get("total"):
        s = f"Стейблкоїни: {_bn(st['total'])}"
        if st.get("w") is not None:
            s += f", за тиждень {'+' if st['w'] >= 0 else '−'}{_bn(abs(st['w']))[1:]}"
        lines.append(html.escape(s))
        facts.append(f"stablecoin supply {st['total'] / 1e9:.0f}bn, 7d {(st.get('w') or 0) / 1e9:+.1f}bn")
    return lines, facts


# ---------------------------------------------------------------- індикатори з поясненням простими словами
def ddmm(day: str) -> str:
    try:
        return datetime.strptime(day, "%d %b %Y").strftime("%d.%m")
    except ValueError:
        return day


def _fmt_bn(x: float) -> str:
    return f"${abs(x) / 1e9:.{2 if abs(x) < 10e9 else 1}f} млрд" if abs(x) >= 1e9 else f"${abs(x) / 1e6:.0f} млн"


def explained_lines(moves: dict, only: tuple | None = None) -> tuple[list[str], list[str]]:
    """Індикатори з поясненням простими словами: (рядки HTML, факти для ШІ)."""
    out, facts = [], []
    stocks = moves.get("NQ=F", 0)
    v = vol() if not only or "vix" in only else {}
    if v.get("VIX"):
        p, c = v["VIX"]
        trend = "різко спав" if c <= -8 else "спадає" if c < -2 else "різко зріс" if c >= 8 else "росте" if c > 2 else "без змін"
        norm = ("нижче норми — на ринку спокійно" if p < 15 else "біля норми" if p < 20 else
                "вище норми (~15) — інвестори ще нервують" if p < 30 else "дуже високо — паніка")
        out.append(f"😨 <b>Страх (VIX {p:.1f}, {c:+.1f}%)</b> — страх за день {trend}; рівень {norm}.")
        facts.append(f"VIX {p:.1f} ({c:+.1f}% today)")
    y = yields() if not only or "rates" in only else {}
    if y.get("DGS10"):
        t10 = y["DGS10"]
        bp = t10["d"]
        if bp >= 3:
            why = "позичати дорожчає — це зазвичай тисне на акції й крипту"
            if stocks > 1:
                why += ", але сьогодні ринок це проігнорував"
        elif bp <= -3:
            why = "позичати дешевшає — це підтримує акції й крипту"
        else:
            why = "майже без змін"
        out.append(f"🏦 <b>Ставки</b> — 10-річні облігації США {t10['v']:.2f}% ({bp:+d} б.п.): {why}.")
        facts.append(f"US10Y {t10['v']:.2f}% ({bp:+d}bp)")
    k = kalshi_fed() if not only or "fed" in only else {}
    if k.get("probs"):
        name, p = k["probs"][0]
        d = datetime.fromisoformat(k["date"])
        what = FED_UK.get(name, name)
        risk = (" — для акцій і крипти це головний ризик" if "підвищення" in what else
                " — це підтримка для ринку" if "зниження" in what else "")
        out.append(f"🏛 <b>ФРС {d:%d.%m}</b> — ринок на {p}% чекає: <b>{html.escape(what)}</b>{risk} (ймовірності Kalshi).")
        facts.append(f"Fed {d:%d %b}: market prices {p}% '{name}' (Kalshi)")
    e = etf_flows() if not only or "etf" in only else {}
    if e:
        day, wk = e["last"] * 1e6, e["sum5"] * 1e6
        if wk < 0:
            tail = "великі інвестори поки забирають гроші — тиск на ціну BTC"
        else:
            tail = "великі інвестори докуповують — підтримка для BTC"
        out.append(f"₿ <b>Біткоїн-ETF</b> — за {ddmm(e['day'])} {'приплив' if day >= 0 else 'відтік'} {_fmt_bn(day)}, "
                   f"за {e['n5']} торг. дн. {'+' if wk >= 0 else '−'}{_fmt_bn(wk)}: {tail}.")
        facts.append(f"BTC ETF flows {e['last']:+.0f}m last day, {e['sum5']:+.0f}m over {e['n5']} days")
    st = stables() if not only or "stables" in only else {}
    if st.get("w") is not None:
        w = st["w"]
        tail = ("нові гроші заходять у крипту" if w > 0.5e9 else "свіжі гроші в крипту поки не заходять" if w < -0.2e9
                else "приплив грошей у крипту на паузі")
        out.append(f"💵 <b>Стейблкоїни</b> — {_fmt_bn(st['total'])}, за тиждень {'+' if w >= 0 else '−'}{_fmt_bn(w)}: {tail}.")
        facts.append(f"stablecoins 7d {w / 1e9:+.1f}bn")
    try:
        import derivs
        d = derivs.fetch("BTC") if not only or "lev" in only else None
        if d:
            f = d["f"] * 100
            word = ("перегріте — багато ставок на ріст у борг, можливий різкий відкат" if f >= 0.03 else
                    "багато ставок на падіння — можливий різкий виніс шортів угору" if f <= -0.01 else
                    "без перекосу")
            out.append(f"⚖️ <b>Плече на BTC</b> — фандинг {f:+.3f}%: {word}.")
            facts.append(f"BTC funding {f:+.3f}%/8h")
    except Exception:  # noqa: BLE001
        pass
    return out, facts
