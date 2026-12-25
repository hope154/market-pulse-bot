"""Додатки до Market Pulse.

- Термінові алерти: різкий рух ціни за годину і важливі новини (запуск щогодини).
- Календар макроподій США та звітів великих компаній + нагадування за ~1 год.
- Індекс страху й жадібності для крипти (рядок на панелі).

Запуск алертів: python extras.py   (стан зберігається у state.json між запусками)
"""

import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import feedparser
import requests

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"}
BERLIN = ZoneInfo("Europe/Berlin")
STATE_FILE = "state.json"
ALERT_MODEL = os.environ.get("ALERT_MODEL", "claude-haiku-5-5")

# назва, джерело, символ, поріг руху за 1 год у %
PRICE_ALERTS = [
    ("BTC", "cg", "bitcoin", 2.5),
    ("ETH", "cg", "ethereum", 3.5),
    ("SOL", "cg", "solana", 4.5),
    ("XRP", "cg", "ripple", 4.5),
    ("S&P 500 (ф'ючерс)", "yf", "ES=F", 1.0),
    ("Nasdaq-100 (ф'ючерс)", "yf", "NQ=F", 1.3),
    ("Нафта WTI", "yf", "CL=F", 2.5),
    ("Золото", "yf", "GC=F", 1.5),
]
PRICE_COOLDOWN_H = 3  # не повторювати алерт по тому ж активу частіше

NEWS_FEEDS = {
    "Federal Reserve": "https://www.federalreserve.gov/feeds/press_all.xml",
    "CNBC": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114",
    "MarketWatch": "https://feeds.content.dowjones.io/public/rss/mw_topstories",
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "Cointelegraph": "https://cointelegraph.com/rss",
}
NEWS_KEYWORDS = re.compile(
    r"\b(fed|fomc|powell|rate cuts?|rate hikes?|interest rates?|cpi|inflation|pce|payrolls|jobs report|"
    r"unemployment|gdp|recession|tariffs?|sanctions?|sec|etf|hack(ed)?|exploit|bankrupt\w*|default|"
    r"halt\w*|crash\w*|plunge\w*|soar\w*|surge\w*|tumble\w*|war|opec|treasury|emergency|liquidat\w*)\b",
    re.I,
)

CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
EVENT_NAMES = {
    "CPI m/m": "Інфляція CPI м/м",
    "CPI y/y": "Інфляція CPI р/р",
    "Core CPI m/m": "Базова інфляція CPI м/м",
    "PPI m/m": "Ціни виробників PPI м/м",
    "Core PPI m/m": "Базовий PPI м/м",
    "Core PCE Price Index m/m": "Базовий PCE м/м",
    "Non-Farm Employment Change": "Зайнятість поза с/г (NFP)",
    "ADP Non-Farm Employment Change": "Зайнятість ADP",
    "Unemployment Rate": "Рівень безробіття",
    "Unemployment Claims": "Заявки на допомогу з безробіття",
    "JOLTS Job Openings": "Вакансії JOLTS",
    "Federal Funds Rate": "Рішення ФРС щодо ставки",
    "FOMC Statement": "Заява ФРС",
    "FOMC Press Conference": "Пресконференція ФРС",
    "FOMC Meeting Minutes": "Протокол засідання ФРС",
    "Fed Chair Powell Speaks": "Виступ голови ФРС",
    "Advance GDP q/q": "ВВП (попередня оцінка)",
    "Prelim GDP q/q": "ВВП (уточнена оцінка)",
    "Retail Sales m/m": "Роздрібні продажі",
    "Core Retail Sales m/m": "Базові роздрібні продажі",
    "ISM Manufacturing PMI": "Індекс ISM (виробництво)",
    "ISM Services PMI": "Індекс ISM (послуги)",
    "Average Hourly Earnings m/m": "Середня погодинна зарплата м/м",
    "Prelim UoM Consumer Sentiment": "Настрої споживачів (Мічиган)",
    "Final GDP q/q": "ВВП (фінальна оцінка)",
}
EARNINGS_MIN_MCAP = 200e9  # лише компанії дорожчі за $200 млрд


# ---------------------------------------------------------------- базове
CREDIT_LOW: list[str] = []  # помилки «закінчився баланс Anthropic» за цей запуск


def is_credit_error(msg) -> bool:
    return "credit balance is too low" in str(msg)


def log(msg: str):
    if is_credit_error(msg):
        CREDIT_LOW.append(msg)
    print(msg, file=sys.stderr)


def tg(method: str, **params):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    r = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=params, timeout=30)
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method}: {data}")
    return data["result"]


def chat_ids() -> list[str]:
    return [c.strip() for c in os.environ.get("TELEGRAM_CHAT_ID", "").split(",") if c.strip()]


def notify(text: str):
    """Алерти більше не надсилаються в Telegram — вони зберігаються і показуються на сайті."""
    state = load_state()
    alerts = state.setdefault("alerts", [])
    alerts.insert(0, {"text": text, "ts": int(time.time())})
    del alerts[40:]
    save_state(state)


def load_state() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return {}


def save_state(state: dict):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)


def h(s: str) -> str:
    return hashlib.sha1(s.strip().lower().encode()).hexdigest()[:16]


# ---------------------------------------------------------------- індекс страху/жадібності
FNG_UA = {
    "Extreme Fear": "екстремальний страх",
    "Fear": "страх",
    "Neutral": "нейтрально",
    "Greed": "жадібність",
    "Extreme Greed": "екстремальна жадібність",
}


CNN_UA = {
    "extreme fear": "екстремальний страх",
    "fear": "страх",
    "neutral": "нейтрально",
    "greed": "жадібність",
    "extreme greed": "екстремальна жадібність",
}


def fg_icon(v: float) -> str:
    return "😱" if v < 25 else "😟" if v < 45 else "😐" if v <= 55 else "🙂" if v <= 75 else "🤑"


def trend(now: float, before: float | None) -> str:
    if before is None:
        return ""
    d = round(now - before)
    return f" ({'↑' if d > 0 else '↓' if d < 0 else '='}{abs(d) if d else ''} за добу)"


def fear_greed():
    data = requests.get("https://api.alternative.me/fng/?limit=2", headers=UA, timeout=10).json()["data"]
    v = int(data[0]["value"])
    prev = int(data[1]["value"]) if len(data) > 1 else None
    return v, FNG_UA.get(data[0]["value_classification"], data[0]["value_classification"]), prev


def fear_greed_stocks():
    d = requests.get(
        "https://production.dataviz.cnn.io/index/fearandgreed/graphdata",
        headers={**UA, "Referer": "https://edition.cnn.com/", "Accept": "application/json"},
        timeout=10,
    ).json()["fear_and_greed"]
    return float(d["score"]), CNN_UA.get(str(d["rating"]).lower(), d["rating"]), d.get("previous_close")


def yahoo_price(sym: str) -> float:
    r = requests.get(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
        params={"range": "1d", "interval": "15m"}, headers=UA, timeout=15,
    )
    return float(r.json()["chart"]["result"][0]["meta"]["regularMarketPrice"])


def indicator_lines() -> list[str]:
    """Ринкові індикатори одним блоком. Кожен рядок окремо: якщо джерело недоступне — рядок пропускається."""
    lines = []
    try:
        v, label, prev = fear_greed()
        lines.append(f"{fg_icon(v)} Страх/жадібність, крипта: {v}/100 — {label}{trend(v, prev)}")
    except Exception as e:  # noqa: BLE001
        log(f"[ind] fng crypto: {e}")
    try:
        v, label, prev = fear_greed_stocks()
        lines.append(f"{fg_icon(v)} Страх/жадібність, акції США (CNN): {v:.0f}/100 — {label}{trend(v, prev)}")
    except Exception as e:  # noqa: BLE001
        log(f"[ind] fng stocks: {e}")
    try:
        vix = yahoo_price("^VIX")
        mood = "спокій" if vix < 15 else "норма" if vix < 20 else "підвищена тривога" if vix < 30 else "паніка"
        lines.append(f"🌡 VIX (індекс страху S&P): {vix:.1f} — {mood}")
    except Exception as e:  # noqa: BLE001
        log(f"[ind] vix: {e}")
    try:
        g = requests.get("https://api.coingecko.com/api/v3/global", headers=UA, timeout=15).json()["data"]
        dom = g["market_cap_percentage"]["btc"]
        cap = g["total_market_cap"]["usd"] / 1e12
        chg = g.get("market_cap_change_percentage_24h_usd", 0.0)
        lines.append(f"₿ Домінація BTC: {dom:.1f}% · вся крипта ${cap:.2f} трлн ({chg:+.1f}% за 24 год)")
    except Exception as e:  # noqa: BLE001
        log(f"[ind] global: {e}")
    try:
        tnx, dxy = yahoo_price("^TNX"), yahoo_price("DX-Y.NYB")
        lines.append(f"🏦 Дохідність 10Y США: {tnx:.2f}% · 💵 Індекс долара DXY: {dxy:.1f}")
    except Exception as e:  # noqa: BLE001
        log(f"[ind] rates: {e}")
    return lines + investor_lines()


# ---------------------------------------------------------------- думка інвесторів
PM_API = "https://gamma-api.polymarket.com/events"
MONTH_IN = {
    "January": "січні", "February": "лютому", "March": "березні", "April": "квітні", "May": "травні",
    "June": "червні", "July": "липні", "August": "серпні", "September": "вересні", "October": "жовтні",
    "November": "листопаді", "December": "грудні",
}
FED_OUT = {
    "No change": "без змін", "25 bps decrease": "зниження на 0,25%", "50+ bps decrease": "зниження на 0,5%+",
    "25 bps increase": "підвищення на 0,25%", "50+ bps increase": "підвищення на 0,5%+",
}


def pm_events(tag: str, limit: int = 5) -> list[dict]:
    return requests.get(
        PM_API,
        params={"closed": "false", "tag_slug": tag, "limit": limit, "order": "volume24hr", "ascending": "false"},
        headers=UA, timeout=15,
    ).json()


def pm_outcomes(ev: dict) -> list[tuple[str, float]]:
    res = []
    for m in ev.get("markets", []):
        if m.get("closed") or not m.get("active", True):
            continue
        try:
            p = float(json.loads(m["outcomePrices"])[0])
        except Exception:  # noqa: BLE001
            continue
        res.append(((m.get("groupItemTitle") or m.get("question") or "").strip(), p))
    return res


def fed_odds_line() -> str | None:
    evs = [e for e in pm_events("fed", 8) if e.get("title", "").startswith("Fed Decision in")]
    if not evs:
        return None
    ev = min(evs, key=lambda e: e.get("endDate", "9"))
    outs = sorted((o for o in pm_outcomes(ev) if o[1] >= 0.03), key=lambda o: -o[1])[:3]
    if not outs:
        return None
    month = ev["title"].replace("Fed Decision in", "").strip(" ?")
    parts = [f"{FED_OUT.get(t, t)} — {p * 100:.0f}%" for t, p in outs]
    return f"🎯 Ставки на рішення ФРС у {MONTH_IN.get(month, month)} (Polymarket): " + " · ".join(parts)


def deribit(method: str, **params):
    return requests.get(f"https://www.deribit.com/api/v2/public/{method}", params=params, headers=UA, timeout=15).json()["result"]


def options_line() -> tuple[str, float]:
    book = deribit("get_book_summary_by_currency", currency="BTC", kind="option")
    calls = sum(x["open_interest"] for x in book if x["instrument_name"].endswith("-C"))
    puts = sum(x["open_interest"] for x in book if x["instrument_name"].endswith("-P"))
    pcr = puts / calls if calls else 0
    mood = ("сильний оптимізм" if pcr < 0.6 else "більше ставок на зростання" if pcr < 0.9
            else "рівновага" if pcr <= 1.1 else "більше страховок від падіння")
    end = int(time.time() * 1000)
    dvol = deribit("get_volatility_index_data", currency="BTC", start_timestamp=end - 3 * 3600 * 1000,
                   end_timestamp=end, resolution="3600")["data"][-1][4]
    funding = deribit("ticker", instrument_name="BTC-PERPETUAL")["funding_8h"] * 100
    return (f"🧮 Опціони BTC (Deribit): put/call {pcr:.2f} — {mood} · очікувана волатильність DVOL {dvol:.0f}",
            funding)


def investor_lines() -> list[str]:
    """Короткі рядки для панелі/огляду: ставки на ФРС і позиціонування в опціонах BTC."""
    lines = []
    try:
        line = fed_odds_line()
        if line:
            lines.append(line)
    except Exception as e:  # noqa: BLE001
        log(f"[inv] fed: {e}")
    try:
        lines.append(options_line()[0])
    except Exception as e:  # noqa: BLE001
        log(f"[inv] options: {e}")
    return lines


def investor_data() -> list[str]:
    """Сирі дані про очікування інвесторів для аналізу Claude (рядки з позначкою ІНВЕСТОРИ)."""
    out = [f"ІНВЕСТОРИ: {l}" for l in investor_lines()]
    try:
        out.append(f"ІНВЕСТОРИ: фандинг BTC-перпетуалу за 8 год {options_line()[1]:+.4f}% (плюс — лонги платять шортам)")
    except Exception as e:  # noqa: BLE001
        log(f"[inv] funding: {e}")
    horizon = time.time() + 60 * 86400
    for tag in ("bitcoin", "economy", "stocks"):
        try:
            for ev in pm_events(tag, 4):
                try:
                    end = datetime.fromisoformat(ev["endDate"].replace("Z", "+00:00")).timestamp()
                except Exception:  # noqa: BLE001
                    continue
                if end > horizon:
                    continue
                outs = pm_outcomes(ev)
                mid = [o for o in outs if 0.1 <= o[1] <= 0.9][:6] or sorted(outs, key=lambda o: -o[1])[:2]
                if mid:
                    out.append("ІНВЕСТОРИ: Polymarket «" + ev.get("title", "") + "»: "
                               + ", ".join(f"{t} {p * 100:.0f}%" for t, p in mid))
        except Exception as e:  # noqa: BLE001
            log(f"[inv] polymarket {tag}: {e}")
    return out


def panel_lines() -> list[str]:
    """Блок індикаторів для панелі. Ніколи не падає."""
    lines = indicator_lines()
    return ["", "📈 Індикатори:", *lines, ""] if lines else []


# ---------------------------------------------------------------- календар
def fetch_events(state: dict | None = None) -> list[dict]:
    """Важливі макроподії США цього тижня (з кешем у state на 6 год)."""
    now = time.time()
    if state is not None and now - state.get("cal_ts", 0) < 6 * 3600 and state.get("cal"):
        raw = state["cal"]
    else:
        raw = requests.get(CALENDAR_URL, headers=UA, timeout=20).json()
        if state is not None:
            state["cal"], state["cal_ts"] = raw, now
    events = []
    for e in raw:
        if e.get("country") != "USD" or e.get("impact") != "High":
            continue
        try:
            dt = datetime.fromisoformat(e["date"])
        except Exception:  # noqa: BLE001
            continue
        events.append({
            "title": EVENT_NAMES.get(e.get("title", ""), e.get("title", "")),
            "dt": dt,
            "forecast": e.get("forecast") or "",
            "previous": e.get("previous") or "",
        })
    return sorted(events, key=lambda x: x["dt"])


NASDAQ_HEADERS = {**UA, "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9",
                  "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"}


def nasdaq_json(url: str, params: dict, ttl: int = 12 * 3600) -> dict:
    """API Nasdaq часто не відповідає серверам GitHub: кеш відповідей (ttl) і пауза 3 год після збою,
    щоб не чекати щогодини. ttl=0 — не кешувати (великі відповіді), лише пауза після збою."""
    import json as _json

    st = load_state()
    cache = st.setdefault("nq", {})
    key = url + "?" + _json.dumps(params, sort_keys=True)
    hit = cache.get(key)
    now = time.time()
    if hit and now - hit["t"] < ttl:
        return hit["d"]
    if now - st.get("nq_fail", 0) < 3 * 3600:
        if hit:
            return hit["d"]
        raise RuntimeError("Nasdaq нещодавно не відповідав — пауза до 3 год")
    try:
        d = requests.get(url, params=params, headers=NASDAQ_HEADERS, timeout=(5, 15)).json()
    except Exception:
        st["nq_fail"] = now
        save_state(st)
        if hit:
            return hit["d"]
        raise
    st.pop("nq_fail", None)
    if ttl:
        cache[key] = {"t": now, "d": d}
        for k in sorted(cache, key=lambda k: cache[k]["t"])[:-30]:
            cache.pop(k, None)
    save_state(st)
    return d


def fetch_earnings(day: datetime) -> list[str]:
    j = nasdaq_json("https://api.nasdaq.com/api/calendar/earnings", {"date": day.strftime("%Y-%m-%d")})
    rows = ((j.get("data") or {}).get("rows")) or []
    result = []
    for row in rows:
        try:
            mcap = float(re.sub(r"[^\d.]", "", row.get("marketCap") or "0") or 0)
        except ValueError:
            mcap = 0
        if mcap < EARNINGS_MIN_MCAP:
            continue
        when = {"time-pre-market": "до відкриття", "time-after-hours": "після закриття"}.get(row.get("time"), "")
        result.append((mcap, f"{row.get('symbol')} ({row.get('name', '').split(' ')[0]}){' — ' + when if when else ''}"))
    return [s for _, s in sorted(result, reverse=True)][:8]


def fmt_event(e: dict) -> str:
    extra = []
    if e["forecast"]:
        extra.append(f"прогноз {e['forecast']}")
    if e["previous"]:
        extra.append(f"було {e['previous']}")
    return f"{e['dt'].astimezone(BERLIN):%H:%M} {e['title']}" + (f" ({', '.join(extra)})" if extra else "")


def calendar_block(session: str = "") -> str:
    """Блок «📅 Сьогодні» для огляду. Ніколи не падає; порожній, якщо подій немає."""
    now = datetime.now(timezone.utc)
    today = now.astimezone(BERLIN).date()
    lines = []
    try:
        lines += [f"• {fmt_event(e)}" for e in fetch_events()
                  if e["dt"].astimezone(BERLIN).date() == today and e["dt"] >= now - timedelta(minutes=5)]
    except Exception as e:  # noqa: BLE001
        log(f"[calendar] {e}")
    try:
        ny_day = now.astimezone(ZoneInfo("America/New_York"))
        earnings = fetch_earnings(ny_day)
        if earnings:
            lines.append("• Звіти: " + ", ".join(earnings))
    except Exception as e:  # noqa: BLE001
        log(f"[earnings] {e}")
    out = ""
    if lines:
        out += "\n\n📅 Сьогодні (час за Берліном):\n" + "\n".join(lines)
    ind = indicator_lines()
    if ind:
        out += "\n\n📈 Індикатори:\n" + "\n".join(ind)
    return out


def event_reminders(state: dict) -> list[str]:
    now = datetime.now(timezone.utc)
    reminded = set(state.get("reminded", []))
    out = []
    for e in fetch_events(state):
        mins = (e["dt"] - now).total_seconds() / 60
        key = h(e["title"] + e["dt"].isoformat())
        if 25 <= mins <= 110 and key not in reminded:
            reminded.add(key)
            out.append(f"⏰ Через ~{round(mins / 5) * 5} хв: {fmt_event(e)}\nМожлива різка волатильність акцій, долара і крипти.")
    state["reminded"] = list(reminded)[-200:]
    return out


# ---------------------------------------------------------------- різкий рух ціни
def hourly_change_yahoo(sym: str):
    r = requests.get(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
        params={"range": "1d", "interval": "5m"},
        headers=UA,
        timeout=15,
    )
    res = r.json()["chart"]["result"][0]
    ts = res["timestamp"]
    closes = res["indicators"]["quote"][0]["close"]
    pts = [(t, c) for t, c in zip(ts, closes) if c is not None]
    if len(pts) < 2:
        return None
    last_t, last = pts[-1]
    if time.time() - last_t > 20 * 60:  # ринок не торгується
        return None
    past = [c for t, c in pts if t <= last_t - 3600]
    if not past:
        return None
    return last, (last / past[-1] - 1) * 100


def price_alerts(state: dict) -> list[str]:
    cg = {}
    ids = ",".join(a[2] for a in PRICE_ALERTS if a[1] == "cg")
    try:
        data = requests.get(
            "https://api.coingecko.com/api/v3/coins/markets",
            params={"vs_currency": "usd", "ids": ids, "price_change_percentage": "1h"},
            headers=UA,
            timeout=15,
        ).json()
        cg = {d["id"]: (d["current_price"], d.get("price_change_percentage_1h_in_currency")) for d in data}
    except Exception as e:  # noqa: BLE001
        log(f"[alerts] coingecko: {e}")

    last_alert = state.setdefault("price_alert", {})
    lines = []
    for name, src, sym, threshold in PRICE_ALERTS:
        try:
            if src == "cg":
                price, chg = cg.get(sym, (None, None))
            else:
                res = hourly_change_yahoo(sym)
                price, chg = res if res else (None, None)
            if price is None or chg is None or abs(chg) < threshold:
                continue
            if time.time() - last_alert.get(name, 0) < PRICE_COOLDOWN_H * 3600:
                continue
            last_alert[name] = time.time()
            arrow = "🟢📈" if chg > 0 else "🔴📉"
            p = f"{price:,.0f}".replace(",", " ") if price >= 1000 else f"{price:,.2f}"
            lines.append(f"{arrow} {name}: {chg:+.2f}% за годину → {p}")
        except Exception as e:  # noqa: BLE001
            log(f"[alerts] {name}: {e}")
    if not lines:
        return []
    return ["🚨 Різкий рух ринку\n" + "\n".join(lines)]


# ---------------------------------------------------------------- термінові новини
def news_alerts(state: dict) -> list[str]:
    now = time.time()
    since = max(state.get("news_since", now - 75 * 60), now - 3 * 3600)
    seen = set(state.get("seen", []))
    candidates = []
    for source, url in NEWS_FEEDS.items():
        try:
            feed = feedparser.parse(requests.get(url, headers=UA, timeout=20).content)
        except Exception as e:  # noqa: BLE001
            log(f"[news] {source}: {e}")
            continue
        for entry in feed.entries[:20]:
            title = (entry.get("title") or "").strip()
            pub = entry.get("published_parsed") or entry.get("updated_parsed")
            if not title or not pub or time.mktime(pub) < since or h(title) in seen:
                continue
            seen.add(h(title))
            if source == "Federal Reserve" or NEWS_KEYWORDS.search(title):
                summary = re.sub(r"<[^>]+>", "", entry.get("summary") or "")[:250]
                candidates.append({"source": source, "title": title, "summary": summary, "link": entry.get("link", "")})
    state["news_since"] = now
    state["seen"] = list(seen)[-600:]
    log(f"[news] кандидатів: {len(candidates)}")
    if not candidates or not os.environ.get("ANTHROPIC_API_KEY"):
        return []

    import anthropic

    listing = "\n".join(f"{i}. [{c['source']}] {c['title']} — {c['summary']}" for i, c in enumerate(candidates))
    prompt = f"""Ти — редактор термінових ринкових новин. Ось свіжі заголовки за останню годину:

{listing}

Обери ЛИШЕ ті, що можуть відчутно рухнути ринок прямо зараз (рішення/заяви ФРС, несподівані макродані, великі регуляторні рішення, злами бірж на сотні мільйонів, банкрутства великих компаній, геополітичні шоки). Звичайні огляди, думки аналітиків і дрібні новини — НЕ обирай. Зазвичай обраних 0, рідко 1–2, максимум 3.

Відповідай ЛИШЕ JSON-масивом: [{{"i": номер, "impact": "один рядок українською: що сталося → вплив на активи ↑/↓"}}]. Якщо нічого важливого — [] ."""
    try:
        msg = anthropic.Anthropic().messages.create(
            model=ALERT_MODEL, max_tokens=1500, messages=[{"role": "user", "content": prompt}]
        )
        text = "".join(b.text for b in msg.content if b.type == "text")
        picked = json.loads(re.search(r"\[.*\]", text, re.S).group(0))
    except Exception as e:  # noqa: BLE001
        log(f"[news] аналіз: {e}")
        return []
    out = []
    for p in picked[:3]:
        try:
            c = candidates[int(p["i"])]
        except (KeyError, ValueError, IndexError, TypeError):
            continue
        out.append(f"⚡ Термінова новина ({c['source']})\n{p.get('impact', c['title'])}\n{c['link']}")
    return out


# ---------------------------------------------------------------- main
def main():
    if not chat_ids():
        raise SystemExit("Не задано TELEGRAM_CHAT_ID")
    state = load_state()
    messages = []
    for name, fn in (("нагадування", event_reminders), ("ціни", price_alerts), ("новини", news_alerts)):
        try:
            messages += fn(state)
        except Exception as e:  # noqa: BLE001
            log(f"[{name}] {e}")
    save_state(state)
    for m in messages:
        notify(m)
    print(f"Алертів для сайту: {len(messages)}")


if __name__ == "__main__":
    main()
