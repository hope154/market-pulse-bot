"""Деривативи крипти простою мовою: фандинг, відкритий інтерес (OI), співвідношення лонгів і шортів.

Дані — з публічних API бірж без ключів. Біржі пробуються по черзі (OKX → Bybit → Binance → Hyperliquid),
бо частина з них блокує сервери в США, де працює GitHub Actions. Перша, що відповіла, і використовується.

Фандинг тут завжди приведений до 8 годин (як на більшості бірж): 0.01% — звичайний рівень.
Це опис стану ринку, а не порада купувати чи продавати.
"""

import sys
import time
from datetime import datetime, timezone

import requests

COINS = ["BTC", "ETH", "SOL"]
YF = {"BTC": "BTC-USD", "ETH": "ETH-USD", "SOL": "SOL-USD"}
UA = {"User-Agent": "Mozilla/5.0 (FGuideBot)"}
TTL = 900  # кеш 15 хв
_cache: dict = {}


def log(msg: str):
    print(msg, file=sys.stderr)


def _get(url, **kw):
    r = requests.get(url, headers=UA, timeout=8, **kw)
    r.raise_for_status()
    return r.json()


def _pct(now, then):
    return (now / then - 1) * 100 if then else None


# ---------------------------------------------------------------- біржі
def okx(coin: str) -> dict:
    inst = f"{coin}-USDT-SWAP"
    base = "https://www.okx.com/api/v5"
    f = float(_get(f"{base}/public/funding-rate", params={"instId": inst})["data"][0]["fundingRate"])
    oi = _get(f"{base}/rubik/stat/contracts/open-interest-volume", params={"ccy": coin, "period": "1H"})["data"]
    oi_now, oi_24 = float(oi[0][1]), (float(oi[24][1]) if len(oi) > 24 else None)
    ls = _get(f"{base}/rubik/stat/contracts/long-short-account-ratio", params={"ccy": coin, "period": "1H"})["data"]
    hist = _get(f"{base}/public/funding-rate-history", params={"instId": inst, "limit": 90})["data"]
    return {"f": f, "oi_usd": oi_now, "oc": _pct(oi_now, oi_24), "ls": float(ls[0][1]) if ls else None,
            "hist": [(int(h["fundingTime"]) / 1000, float(h["realizedRate"] or h["fundingRate"])) for h in hist]}


def bybit(coin: str) -> dict:
    sym, base = f"{coin}USDT", "https://api.bybit.com/v5/market"
    t = _get(f"{base}/tickers", params={"category": "linear", "symbol": sym})["result"]["list"][0]
    f = float(t["fundingRate"]) * 8 / float(t.get("fundingIntervalHour") or 8)
    oi = _get(f"{base}/open-interest", params={"category": "linear", "symbol": sym, "intervalTime": "1h", "limit": 25})["result"]["list"]
    oi_now, oi_24 = float(oi[0]["openInterest"]), (float(oi[24]["openInterest"]) if len(oi) > 24 else None)
    ls = _get(f"{base}/account-ratio", params={"category": "linear", "symbol": sym, "period": "1h", "limit": 1})["result"]["list"]
    hist = _get(f"{base}/funding/history", params={"category": "linear", "symbol": sym, "limit": 90})["result"]["list"]
    lsr = None
    if ls and float(ls[0]["sellRatio"]):
        lsr = float(ls[0]["buyRatio"]) / float(ls[0]["sellRatio"])
    return {"f": f, "oi_usd": float(t["openInterestValue"]), "oc": _pct(oi_now, oi_24), "ls": lsr,
            "hist": [(int(h["fundingRateTimestamp"]) / 1000, float(h["fundingRate"])) for h in hist]}


def binance(coin: str) -> dict:
    sym, base = f"{coin}USDT", "https://fapi.binance.com"
    p = _get(f"{base}/fapi/v1/premiumIndex", params={"symbol": sym})
    oi = _get(f"{base}/futures/data/openInterestHist", params={"symbol": sym, "period": "1h", "limit": 25})
    ls = _get(f"{base}/futures/data/globalLongShortAccountRatio", params={"symbol": sym, "period": "1h", "limit": 1})
    hist = _get(f"{base}/fapi/v1/fundingRate", params={"symbol": sym, "limit": 90})
    oi_now = float(oi[-1]["sumOpenInterestValue"]) if oi else None
    oi_24 = float(oi[0]["sumOpenInterestValue"]) if len(oi) >= 25 else None
    return {"f": float(p["lastFundingRate"]), "oi_usd": oi_now, "oc": _pct(oi_now, oi_24) if oi_now else None,
            "ls": float(ls[0]["longShortRatio"]) if ls else None,
            "hist": [(int(h["fundingTime"]) / 1000, float(h["fundingRate"])) for h in hist]}


def hyperliquid(coin: str) -> dict:
    r = requests.post("https://api.hyperliquid.xyz/info", json={"type": "metaAndAssetCtxs"}, headers=UA, timeout=8)
    r.raise_for_status()
    meta, ctxs = r.json()
    i = next(k for k, u in enumerate(meta["universe"]) if u["name"] == coin)
    c = ctxs[i]
    return {"f": float(c["funding"]) * 8, "oi_usd": float(c["openInterest"]) * float(c["markPx"]),
            "oc": None, "ls": None, "hist": []}


SOURCES = [("OKX", okx), ("Bybit", bybit), ("Binance", binance), ("Hyperliquid", hyperliquid)]


def fetch(coin: str) -> dict | None:
    key = "d:" + coin
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < TTL:
        return hit[1]
    errs = []
    for name, fn in SOURCES:
        try:
            d = fn(coin)
            d["src"] = name
            _cache[key] = (time.time(), d)
            return d
        except Exception as e:  # noqa: BLE001
            errs.append(f"{name}: {str(e)[:60]}")
    log(f"[derivs] {coin}: усі джерела недоступні — " + "; ".join(errs))
    return None


# ---------------------------------------------------------------- історія: що бувало після такого фандингу
def history_check(coin: str, d: dict) -> dict | None:
    """Дні з таким самим фандингом за ~30 днів -> як часто ціна падала/росла наступної доби."""
    f = d["f"]
    if -0.0001 < f < 0.0002 or len(d.get("hist") or []) < 30:
        return None
    try:
        import insights

        closes = {day: c for day, c in insights.daily(YF[coin], "3mo")}
    except Exception:  # noqa: BLE001
        return None
    by_day: dict = {}
    for ts, r in d["hist"]:
        day = datetime.fromtimestamp(ts, timezone.utc).date()
        by_day.setdefault(day, []).append(r)
    days = sorted(closes)
    high = f >= 0.0002
    n = down = 0
    for day, rs in by_day.items():
        avg = sum(rs) / len(rs)
        if (high and avg < 0.0002) or (not high and avg > -0.0001):
            continue
        nxt = [x for x in days if x > day]
        if day not in closes or not nxt:
            continue
        n += 1
        down += closes[nxt[0]] < closes[day]
    return {"kind": "high" if high else "neg", "n": n, "down": down} if n >= 4 else None


# ---------------------------------------------------------------- текст
def describe(coin: str, d: dict, price_chg: float | None, lang: str = "uk") -> list[str]:
    uk = lang == "uk"
    f, oc, ls = d["f"], d.get("oc"), d.get("ls")
    fp = f * 100
    if f >= 0.0005:
        fw = ("дуже високий: лонги сильно переплачують, ринок перегрітий" if uk
              else "very high: longs are paying a lot, the market is overheated")
    elif f >= 0.0002:
        fw = ("підвищений: охочих купувати з плечем більше, ніж зазвичай" if uk
              else "elevated: more traders than usual are buying with leverage")
    elif f <= -0.0002:
        fw = ("від'ємний: шорти платять лонгам, багато ставок на падіння" if uk
              else "negative: shorts are paying longs, many bets on a drop")
    elif f < 0:
        fw = "трохи від'ємний, ставок на падіння трохи більше" if uk else "slightly negative, slightly more bets on a drop"
    else:
        fw = "звичайний, перекосу немає" if uk else "normal, no imbalance"
    lines = [(f"Фандинг {fp:+.3f}% — {fw}." if uk else f"Funding {fp:+.3f}% — {fw}.")]
    if oc is not None:
        oil = (f"Відкритий інтерес за добу {oc:+.1f}%" if uk else f"Open interest 24h {oc:+.1f}%")
        why = ""
        if price_chg is not None:
            if price_chg > 1 and oc > 3:
                why = "ріст іде з новими позиціями з плечем" if uk else "the rise comes with new leveraged positions"
            elif price_chg > 1 and oc < -3:
                why = ("ріст переважно через закриття шортів, нових грошей мало" if uk
                       else "the rise is mostly shorts closing, little new money")
            elif price_chg < -1 and oc > 3:
                why = "на падінні відкривають нові шорти" if uk else "new shorts are being opened into the drop"
            elif price_chg < -1 and oc < -3:
                why = "лонги закриваються або їх ліквідують" if uk else "longs are closing or being liquidated"
        lines.append(oil + (f": {why}." if why else "."))
    if ls:
        if ls >= 2.5:
            lines.append((f"Натовп у лонгах: на 1 рахунок у шорті — {ls:.1f} у лонгах." if uk
                          else f"The crowd is long: {ls:.1f} long accounts per short."))
        elif ls <= 0.8:
            lines.append("Більшість рахунків ставить на падіння." if uk else "Most accounts are betting on a drop.")
    if f >= 0.0003 and ((ls or 0) >= 2 or (oc or 0) >= 5):
        lines.append(("Обережно: коли плече так перекошене в лонги, ринок часто різко «вибиває» їх униз." if uk
                      else "Caution: when leverage is this skewed to longs, the market often flushes them out sharply."))
    elif f <= -0.0001 and (oc or 0) >= 5:
        lines.append(("Обережно: багато шортів з плечем — можливий різкий рух угору, коли їх почнуть «вибивати»." if uk
                      else "Caution: many leveraged shorts — a sharp squeeze up is possible."))
    h = history_check(coin, d)
    if h:
        if h["kind"] == "high":
            lines.append((f"За ~30 днів після днів із таким фандингом ціна наступної доби падала {h['down']} раз(и) з {h['n']}." if uk
                          else f"Over ~30 days, after days with funding like this the price fell next day {h['down']} of {h['n']} times."))
        else:
            up = h["n"] - h["down"]
            lines.append((f"За ~30 днів після днів із від'ємним фандингом ціна наступної доби росла {up} раз(и) з {h['n']}." if uk
                          else f"Over ~30 days, after negative-funding days the price rose next day {up} of {h['n']} times."))
    return lines


def price_chg(coin: str):
    try:
        import quotes

        return quotes.quote(YF[coin], ttl=300)[1]
    except Exception:  # noqa: BLE001
        return None


def report(lang: str = "uk", coins=None) -> str:
    """Повний розбір для команди / кнопки в меню (HTML)."""
    import html

    uk = lang == "uk"
    parts = ["<b>" + ("КРИПТА: ПЛЕЧЕ І ФАНДИНГ" if uk else "CRYPTO: LEVERAGE & FUNDING") + "</b>"]
    srcs = set()
    for coin in coins or COINS:
        d = fetch(coin)
        if not d:
            continue
        srcs.add(d["src"])
        ch = price_chg(coin)
        head = f"<b>{coin}</b>" + (f" {ch:+.1f}% " + ("за добу" if uk else "24h") if ch is not None else "")
        parts.append(head + "\n" + "\n".join("— " + html.escape(x, quote=False) for x in describe(coin, d, ch, lang)))
    if len(parts) == 1:
        return ("Дані бірж зараз недоступні, спробуй трохи пізніше." if uk else "Exchange data is unavailable right now, try later.")
    parts.append(html.escape(
        ("Фандинг — плата між лонгами й шортами раз на 8 год; звичайний рівень +0.01%. "
         "Відкритий інтерес — скільки грошей у відкритих ф'ючерсах. " if uk else
         "Funding is the fee between longs and shorts every 8h; +0.01% is normal. "
         "Open interest is how much money sits in open futures. ")
        + ("Джерело: " if uk else "Source: ") + ", ".join(sorted(srcs)) + ". "
        + ("Опис стану ринку, не фінпорада." if uk else "A description of the market, not financial advice."), quote=False))
    return "\n\n".join(parts)


def short_line(lang: str = "uk") -> str:
    """Один рядок про BTC для ранкового зведення (HTML), або ''."""
    import html

    d = fetch("BTC")
    if not d:
        return ""
    lines = describe("BTC", d, price_chg("BTC"), lang)
    keep = [lines[0]] + [x for x in lines[1:] if x.startswith(("Обережно", "Caution"))]
    return ("<b>" + ("ПЛЕЧЕ НА РИНКУ BTC" if lang == "uk" else "BTC LEVERAGE") + "</b>\n" + html.escape(" ".join(keep), quote=False))


if __name__ == "__main__":
    print(report("uk"))
