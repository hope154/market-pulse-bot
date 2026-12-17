"""Функції, що роблять бота корисним, а не просто табло з цінами.

1. explain_move(sym)   — «Чому це рухається?»: шукає причину різкого руху в новинах і пояснює за 2–3 рядки.
2. event_reaction(...) — як актив зазвичай реагує на подію (CPI, NFP, ФРС…): середній рух у день
                         останніх ~12 таких подій і порівняння зі звичайним днем. Дати подій зберігаються
                         і самі доповнюються з календаря ForexFactory.
4. ask(question, ...)  — відповідь на питання звичайними словами з урахуванням свіжих даних.
5. risk(...)           — перевірка ризику портфеля: концентрація, що рухається разом, коливання, події.
6. digest(...)         — ранкове зведення по своїх активах.
7. regime()            — режим ринку: що з чим зараз рухається разом (кореляції простою мовою).
(3 — впевненість у прогнозах — в accuracy.py і stocks.py.)

Нічого тут не є порадою купувати чи продавати.
"""

import html
import json
import math
import os
import re
import sys
import time
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import feedparser
import requests

import quotes

BERLIN = ZoneInfo("Europe/Berlin")
NY = ZoneInfo("America/New_York")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}
SMART = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
FAST = os.environ.get("ALERT_MODEL", "claude-haiku-5-5")
SITE_DATA = "https://hope154.github.io/market-pulse-bot/data.json"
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


def claude(prompt: str, model: str = FAST, max_tokens: int = 1200, tools=None) -> str:
    import anthropic

    kw = {"model": model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]}
    if tools:
        kw["tools"] = tools
    msg = anthropic.Anthropic().messages.create(**kw)
    return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text").strip()


def looks_complete(text: str, min_len: int = 40) -> bool:
    """Чи відповідь ШІ схожа на завершений текст (не обірвана на півслові)."""
    t = (text or "").strip()
    return len(t) >= min_len and t[-1] in ".!?…»\")"


def is_crypto(sym: str) -> bool:
    return sym.endswith("-USD")


def kind(sym: str) -> str:
    if is_crypto(sym):
        return "crypto"
    if sym in ("ES=F", "NQ=F", "YM=F", "^GSPC", "^NDX", "^DJI", "^VIX"):
        return "index"
    if sym.endswith("=F") or sym == "DX-Y.NYB":
        return "commodity"
    return "stock"


KIND_NAME = {"uk": {"crypto": "крипта", "index": "індекси", "commodity": "сировина/долар", "stock": "акції"},
             "en": {"crypto": "crypto", "index": "indexes", "commodity": "commodities/dollar", "stock": "stocks"}}


# ---------------------------------------------------------------- ціни за днями
def daily(sym: str, rng: str = "2y") -> list[tuple[date, float]]:
    """[(дата, закриття)] з Yahoo; кеш 6 год."""
    def f():
        r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
                         params={"range": rng, "interval": "1d"}, headers=UA, timeout=20)
        res = r.json()["chart"]["result"][0]
        out = []
        for ts, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
            if c is not None:
                out.append((datetime.fromtimestamp(ts, NY if not is_crypto(sym) else timezone.utc).date(), float(c)))
        return out
    return cached(f"d:{sym}:{rng}", 6 * 3600, f)


def returns(sym: str, days: int = 90) -> dict:
    s = daily(sym)[-(days + 1):]
    return {s[i][0]: (s[i][1] / s[i - 1][1] - 1) * 100 for i in range(1, len(s))}


def corr(a: dict, b: dict) -> float | None:
    keys = sorted(set(a) & set(b))
    if len(keys) < 15:
        return None
    x, y = [a[k] for k in keys], [b[k] for k in keys]
    mx, my = sum(x) / len(x), sum(y) / len(y)
    sx = math.sqrt(sum((v - mx) ** 2 for v in x))
    sy = math.sqrt(sum((v - my) ** 2 for v in y))
    if not sx or not sy:
        return None
    return sum((p - mx) * (q - my) for p, q in zip(x, y)) / (sx * sy)


# ---------------------------------------------------------------- новини по активу
NEWS_Q = {
    "BTC-USD": "bitcoin", "ETH-USD": "ethereum", "SOL-USD": "solana crypto", "XRP-USD": "XRP ripple",
    "GC=F": "gold price", "SI=F": "silver price", "CL=F": "oil prices", "BZ=F": "brent oil",
    "ES=F": "stock market S&P 500", "NQ=F": "Nasdaq stocks", "YM=F": "Dow Jones", "DX-Y.NYB": "US dollar index",
}


def news(sym: str, n: int = 8) -> list[dict]:
    q = NEWS_Q.get(sym) or (sym.replace("-USD", "") + " crypto" if is_crypto(sym) else f"{sym} stock")

    def f():
        url = "https://news.google.com/rss/search?q=" + urllib.parse.quote(q + " when:1d") + "&hl=en-US&gl=US&ceid=US:en"
        feed = feedparser.parse(requests.get(url, headers=UA, timeout=15).content)
        out = []
        for e in feed.entries[: n * 2]:
            title = re.sub(r"\s+-\s+[^-]+$", "", (e.get("title") or "").strip())
            src = ((e.get("source") or {}).get("title")) or ""
            if title:
                out.append({"title": title, "source": src, "link": e.get("link", "")})
        return out[:n]
    try:
        return cached(f"n:{sym}", 900, f)
    except Exception as e:  # noqa: BLE001
        log(f"[insights] news {sym}: {str(e)[:80]}")
        return []


def explain_move(sym: str, chg: float, lang: str = "uk") -> str:
    """2–3 рядки: чому актив рухається. Кеш 1 год на актив і мову."""
    def f():
        heads = news(sym)
        listing = "\n".join(f"- {h['title']} ({h['source']})" for h in heads) or "(новин не знайдено)"
        name = quotes.label(sym, "en")
        language = "українською" if lang == "uk" else "in English"
        prompt = f"""{name} ({sym}) рухається {chg:+.1f}% за день. Свіжі заголовки за добу:
{listing}

Поясни {language} за 2–3 короткі речення: яка найімовірніша причина руху (спирайся лише на заголовки),
і чи це схоже на разову новину чи на ширший тренд/настрій ринку. Якщо в заголовках причини не видно — так і скажи
і назви, що зазвичай рухає цей актив. Без порад купувати чи продавати, без емодзі, без markdown."""
        for attempt in range(2):
            text = claude(prompt, FAST, 600)
            if looks_complete(text):
                return text
            log(f"[insights] why {sym}: обірвана відповідь ({text[:40]!r}), спроба {attempt + 1}")
        raise RuntimeError("модель двічі дала обірвану відповідь")
    try:
        return cached(f"why:{sym}:{lang}:{round(chg)}", 3600, f)
    except Exception as e:  # noqa: BLE001
        log(f"[insights] why {sym}: {str(e)[:120]}")
        return ""


MOVE_THR = {"crypto": 5.0, "index": 1.5, "commodity": 3.0, "stock": 4.0}


def move_bucket(sym: str, chg: float) -> int:
    """0 — звичайний рух; 1, 2, … — кожен наступний поріг (5%, 10%… для крипти)."""
    thr = MOVE_THR[kind(sym)]
    return int(abs(chg) // thr) * (1 if chg >= 0 else -1)


# ---------------------------------------------------------------- реакція на події
EVENT_GROUP = {
    "CPI m/m": "CPI", "CPI y/y": "CPI", "Core CPI m/m": "CPI",
    "Non-Farm Employment Change": "NFP", "Unemployment Rate": "NFP", "Average Hourly Earnings m/m": "NFP",
    "Federal Funds Rate": "FOMC", "FOMC Statement": "FOMC", "FOMC Press Conference": "FOMC",
    "PPI m/m": "PPI", "Core PPI m/m": "PPI", "Core PCE Price Index m/m": "PCE",
    "Retail Sales m/m": "RETAIL", "Core Retail Sales m/m": "RETAIL", "Advance GDP q/q": "GDP",
    "ISM Manufacturing PMI": "ISM", "ISM Services PMI": "ISMS", "JOLTS Job Openings": "JOLTS",
    "FOMC Meeting Minutes": "MINUTES",
}
GROUP_DESC = {
    "CPI": "US CPI inflation report release (BLS)", "NFP": "US Employment Situation / Non-Farm Payrolls report release (BLS)",
    "FOMC": "FOMC interest rate decision announcement (second day of meeting)", "PPI": "US PPI producer prices release (BLS)",
    "PCE": "US Personal Income and Outlays / PCE price index release (BEA)", "RETAIL": "US Advance Retail Sales release (Census)",
    "GDP": "US GDP advance estimate release (BEA)", "ISM": "ISM Manufacturing PMI release", "ISMS": "ISM Services PMI release",
    "JOLTS": "JOLTS job openings release (BLS)", "MINUTES": "FOMC meeting minutes release",
}
GROUP_NAME = {
    "uk": {"CPI": "Інфляція CPI", "NFP": "Зайнятість NFP", "FOMC": "Рішення ФРС", "PPI": "Ціни виробників PPI",
           "PCE": "Інфляція PCE", "RETAIL": "Роздрібні продажі", "GDP": "ВВП", "ISM": "ISM виробництво",
           "ISMS": "ISM послуги", "JOLTS": "Вакансії JOLTS", "MINUTES": "Протокол ФРС"},
    "en": {"CPI": "CPI inflation", "NFP": "Jobs report (NFP)", "FOMC": "Fed decision", "PPI": "PPI", "PCE": "PCE inflation",
           "RETAIL": "Retail sales", "GDP": "GDP", "ISM": "ISM manufacturing", "ISMS": "ISM services",
           "JOLTS": "JOLTS openings", "MINUTES": "Fed minutes"},
}
REACT_ASSETS = ["BTC-USD", "NQ=F", "ES=F", "GC=F", "CL=F"]


def _seed_dates(group: str) -> list[str]:
    """Дати останніх ~14 таких подій: Claude з веб-пошуком (якщо доступний), перевірка — лише будні дні."""
    today = datetime.now(NY).date()
    prompt = (f"List the exact US release dates (America/New_York calendar date) of the last 14 occurrences of: "
              f"{GROUP_DESC[group]}, strictly before {today:%Y-%m-%d}. Use official schedules. "
              f"Answer ONLY with a JSON array of strings in YYYY-MM-DD format, newest first, no other text.")
    text = ""
    try:
        text = claude(prompt, FAST, 2000, tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}])
    except Exception as e:  # noqa: BLE001
        log(f"[events] пошук {group}: {str(e)[:120]}")
    if not re.search(r"\d{4}-\d{2}-\d{2}", text or ""):
        try:
            text = claude(prompt, FAST, 800)
        except Exception as e:  # noqa: BLE001
            log(f"[events] {group}: {str(e)[:120]}")
            return []
    out = []
    for d in re.findall(r"\d{4}-\d{2}-\d{2}", text):
        try:
            dd = date.fromisoformat(d)
        except ValueError:
            continue
        if dd < today and dd.weekday() < 5 and d not in out:
            out.append(d)
    return sorted(out)[-14:]


WS_PER_DAY = 2  # не більше пошуків в інтернеті на добу (кожен коштує грошей)


def search_allowed(state: dict) -> bool:
    """Денний ліміт пошуків з веб-пошуком; рахує спробу, якщо дозволено."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    day, n = state.get("ws_day") or ["", 0]
    n = n if day == today else 0
    if n >= WS_PER_DAY:
        return False
    state["ws_day"] = [today, n + 1]
    return True


def needs_seed(rec: dict | None) -> bool:
    """Шукати дати знову: раз на 45 днів після успіху, раз на 14 днів після невдалої спроби."""
    if not rec:
        return True
    last_try = max(rec.get("seeded", 0), rec.get("tried", 0))
    return time.time() - rec.get("seeded", 0) > 45 * 86400 and time.time() - last_try > 14 * 86400


def event_dates(state: dict, group: str) -> list[str]:
    ev = state.setdefault("evdates", {})
    g = ev.get(group)
    if needs_seed(g) and search_allowed(state):
        seeded = _seed_dates(group)
        known = set((g or {}).get("dates", [])) | set(seeded)
        ev[group] = g = {"dates": sorted(known)[-16:], "tried": time.time(),
                         "seeded": time.time() if seeded else (g or {}).get("seeded", 0)}
    return (g or {}).get("dates", [])


def learn_dates(state: dict):
    """Події з календаря ForexFactory, що вже відбулися, додаються в історію (точні дати)."""
    ev = state.setdefault("evdates", {})
    now = datetime.now(timezone.utc)
    for e in state.get("cal") or []:
        g = EVENT_GROUP.get(e.get("title", ""))
        if not g or e.get("country") != "USD":
            continue
        try:
            dt = datetime.fromisoformat(e["date"])
        except Exception:  # noqa: BLE001
            continue
        if dt < now:
            d = dt.astimezone(NY).date().isoformat()
            rec = ev.setdefault(g, {"dates": [], "seeded": 0})
            if d not in rec["dates"]:
                rec["dates"] = sorted(rec["dates"] + [d])[-16:]


def reaction(sym: str, dates: list[str]) -> dict | None:
    """Середній рух у день події проти звичайного дня."""
    try:
        s = daily(sym)
    except Exception as e:  # noqa: BLE001
        log(f"[events] {sym}: {str(e)[:80]}")
        return None
    idx = {d: i for i, (d, _) in enumerate(s)}
    moves = []
    for ds in dates:
        d = date.fromisoformat(ds)
        i = idx.get(d)
        if i is None and is_crypto(sym):
            i = idx.get(d + timedelta(days=0))
        if i is None or i == 0:
            continue
        moves.append((s[i][1] / s[i - 1][1] - 1) * 100)
    if len(moves) < 4:
        return None
    allm = [abs(s[i][1] / s[i - 1][1] - 1) * 100 for i in range(max(1, len(s) - 250), len(s))]
    return {"n": len(moves), "avg_abs": sum(abs(m) for m in moves) / len(moves),
            "up": sum(m > 0 for m in moves), "avg": sum(moves) / len(moves),
            "normal": sum(allm) / len(allm) if allm else 0.0}


def event_reactions(state: dict, group: str, syms: list[str] | None = None) -> dict:
    dates = event_dates(state, group)
    out = {}
    for sym in syms or REACT_ASSETS:
        r = reaction(sym, dates)
        if r:
            out[sym] = r
    return out


def reaction_line(sym: str, r: dict, lang: str = "uk") -> str:
    ratio = r["avg_abs"] / r["normal"] if r["normal"] else 1
    up = f"{'вгору' if lang == 'uk' else 'up'} {r['up']}/{r['n']}"
    norm = f"{'звичайний день' if lang == 'uk' else 'normal day'} ±{r['normal']:.1f}%"
    tag = ""
    if ratio >= 1.4:
        tag = " · " + ("рухається помітно сильніше" if lang == "uk" else "moves notably more")
    return f"{quotes.label(sym, lang)}: ±{r['avg_abs']:.1f}% ({up}; {norm}){tag}"


# ---------------------------------------------------------------- режим ринку
PAIRS = [("BTC-USD", "NQ=F"), ("BTC-USD", "GC=F"), ("GC=F", "DX-Y.NYB"), ("NQ=F", "DX-Y.NYB"), ("CL=F", "ES=F"), ("ETH-USD", "BTC-USD")]


def _strength(c: float, lang: str) -> str:
    a = abs(c)
    if lang == "uk":
        s = "сильно" if a >= 0.6 else "помірно" if a >= 0.3 else "майже не"
        return s + (" разом" if c > 0 and a >= 0.3 else " в протилежні боки" if a >= 0.3 else " пов'язані")
    s = "strongly" if a >= 0.6 else "moderately" if a >= 0.3 else "barely"
    return s + (" together" if c > 0 and a >= 0.3 else " in opposite directions" if a >= 0.3 else " linked")


def regime() -> list[dict]:
    """Кореляції 30 днів (і зміна проти 90 днів) з поясненням."""
    out = []
    for a, b in PAIRS:
        try:
            c30 = corr(returns(a, 30), returns(b, 30))
            c90 = corr(returns(a, 90), returns(b, 90))
        except Exception as e:  # noqa: BLE001
            log(f"[regime] {a}/{b}: {str(e)[:80]}")
            continue
        if c30 is None:
            continue
        item = {"a": a, "b": b, "c30": round(c30, 2), "c90": round(c90, 2) if c90 is not None else None}
        for lang in ("uk", "en"):
            txt = f"{quotes.label(a, lang)} – {quotes.label(b, lang)}: {_strength(c30, lang)} ({c30:+.2f})"
            if c90 is not None and abs(c30 - c90) >= 0.25:
                up = abs(c30) > abs(c90)
                txt += (" · зв'язок " + ("посилився" if up else "послабшав") if lang == "uk"
                        else " · link " + ("strengthened" if up else "weakened")) + f" ({c90:+.2f} → {c30:+.2f})"
            item[lang] = txt
        out.append(item)
    return out


REGIME_NOTE = {
    "uk": "Кореляція за 30 днів: +1 — завжди разом, 0 — незалежно, −1 — завжди навпаки. Допомагає зрозуміти, що зараз рухає ринок.",
    "en": "30-day correlation: +1 always together, 0 independent, −1 always opposite. Helps see what is driving the market now.",
}


# ---------------------------------------------------------------- ризик портфеля
def earnings_soon(syms: list[str], days: int = 7) -> dict:
    """{символ: 'дд.мм до відкриття/після закриття'} — звіти найближчих днів (Nasdaq), кеш 6 год."""
    stocks = {s for s in syms if kind(s) == "stock"}
    if not stocks:
        return {}

    def f():
        found = {}
        d = datetime.now(NY)
        for i in range(days + 1):
            day = d + timedelta(days=i)
            if day.weekday() >= 5:
                continue
            try:
                r = requests.get("https://api.nasdaq.com/api/calendar/earnings", params={"date": f"{day:%Y-%m-%d}"},
                                 headers={**UA, "Accept": "application/json"}, timeout=15)
                for row in ((r.json().get("data") or {}).get("rows")) or []:
                    found.setdefault(row.get("symbol"), (f"{day:%d.%m}", row.get("time") or ""))
            except Exception as e:  # noqa: BLE001
                log(f"[earnings] {str(e)[:80]}")
        return found
    allf = cached("earn7", 6 * 3600, f)
    return {s: allf[s] for s in stocks if s in allf}


def risk(holdings: dict, lang: str = "uk", events: list[dict] | None = None) -> str:
    """holdings: {символ: вартість у $}. Текст перевірки ризику (без порад)."""
    uk = lang == "uk"
    total = sum(holdings.values())
    if total <= 0:
        return ""
    w = {s: v / total for s, v in holdings.items()}
    lines = []
    top = sorted(w.items(), key=lambda x: -x[1])
    lines.append(("СКЛАД: " if uk else "MIX: ") + ", ".join(f"{quotes.label(s, lang)} {p * 100:.0f}%" for s, p in top[:6]))
    by_kind = {}
    for s, p in w.items():
        by_kind[kind(s)] = by_kind.get(kind(s), 0) + p
    lines.append(("За типом: " if uk else "By type: ") + ", ".join(f"{KIND_NAME[lang][k]} {p * 100:.0f}%" for k, p in sorted(by_kind.items(), key=lambda x: -x[1])))
    notes = []
    if top[0][1] >= 0.4:
        notes.append((f"{quotes.label(top[0][0], lang)} — {top[0][1] * 100:.0f}% портфеля: його рух майже повністю визначає результат."
                      if uk else f"{quotes.label(top[0][0], lang)} is {top[0][1] * 100:.0f}% of the portfolio: its moves largely decide the result."))
    # що рухається разом
    rets = {}
    for s in w:
        try:
            rets[s] = returns(s, 90)
        except Exception:  # noqa: BLE001
            pass
    syms = list(rets)
    for i in range(len(syms)):
        for j in range(i + 1, len(syms)):
            c = corr(rets[syms[i]], rets[syms[j]])
            if c is not None and c >= 0.7 and w[syms[i]] + w[syms[j]] >= 0.3:
                a, b = quotes.label(syms[i], lang), quotes.label(syms[j], lang)
                notes.append(f"{a} і {b} рухаються майже разом ({c:+.2f}) — це по суті одна ставка, разом {(w[syms[i]] + w[syms[j]]) * 100:.0f}%."
                             if uk else f"{a} and {b} move almost together ({c:+.2f}) — effectively one bet, {(w[syms[i]] + w[syms[j]]) * 100:.0f}% combined.")
    # історичні коливання портфеля за 90 днів
    days = set.intersection(*[set(r) for r in rets.values()]) if rets else set()
    if len(days) >= 30 and len(rets) == len(w):
        pr = sorted((d, sum(w[s] * rets[s][d] for s in w)) for d in days)
        vals = [v for _, v in pr]
        m = sum(vals) / len(vals)
        sd = math.sqrt(sum((v - m) ** 2 for v in vals) / len(vals))
        worst = min(pr, key=lambda x: x[1])
        lines.append((f"Коливання: звичайний день ±{sd:.1f}% (≈ ${total * sd / 100:,.0f}); найгірший день за 90 днів {worst[1]:+.1f}% ({worst[0]:%d.%m})"
                      if uk else f"Volatility: typical day ±{sd:.1f}% (≈ ${total * sd / 100:,.0f}); worst day in 90 days {worst[1]:+.1f}% ({worst[0]:%d.%m})").replace(",", " "))
    # події
    soon = earnings_soon(list(w))
    for s, (d, tm) in soon.items():
        when = {"time-pre-market": "до відкриття" if uk else "before open", "time-after-hours": "після закриття" if uk else "after close"}.get(tm, "")
        notes.append((f"Звіт {s} {d} {when} — це {w[s] * 100:.0f}% портфеля, у дні звітів акції часто рухаються на 5–10%."
                      if uk else f"{s} reports {d} {when} — {w[s] * 100:.0f}% of the portfolio; stocks often move 5–10% on earnings days.").replace("  ", " "))
    for e in events or []:
        notes.append(e)
    if notes:
        lines.append("")
        lines.append("НА ЩО ЗВЕРНУТИ УВАГУ:" if uk else "WORTH NOTING:")
        lines += [f"— {n}" for n in notes[:7]]
    lines.append("")
    lines.append("Це статистика, не порада." if uk else "Statistics, not advice.")
    return "\n".join(lines)


# ---------------------------------------------------------------- дані сайту (для питань і зведень)
def site_data() -> dict:
    def f():
        return requests.get(SITE_DATA, params={"t": int(time.time())}, headers=UA, timeout=15).json()
    try:
        return cached("site", 600, f)
    except Exception as e:  # noqa: BLE001
        log(f"[insights] site data: {str(e)[:80]}")
        return {}


def week_events(lang: str = "uk") -> list[dict]:
    """Події календаря (з сайту) з групою реакції, лише майбутні."""
    now = time.time()
    out = []
    for e in (site_data().get("calendar") or {}).get("events", []):
        if e.get("ts", 0) < now - 1800:
            continue
        out.append({**e, "group": EVENT_GROUP.get(e.get("title_en", "")), "title": e.get("title_uk" if lang == "uk" else "title_en")})
    return out


# ---------------------------------------------------------------- питання звичайними словами
UA_STEMS = {  # відмінки: «біткоїном», «золота», «нафтою»…
    "БІТКО": "BTC-USD", "БИТКО": "BTC-USD", "БІТОК": "BTC-USD", "ЕФІР": "ETH-USD", "ЕТЕРІ": "ETH-USD", "СОЛАН": "SOL-USD",
    "ЗОЛОТ": "GC=F", "НАФТ": "CL=F", "СРІБЛ": "SI=F", "ДОЛАР": "DX-Y.NYB", "НАСДАК": "NQ=F", "НВІДІ": "NVDA",
    "ТЕСЛ": "TSLA", "ЕПЛ": "AAPL", "ЕППЛ": "AAPL",
}
def ask(question: str, syms: list[str], lang: str = "uk", holdings: dict | None = None, history: list | None = None) -> str:
    uk = lang == "uk"
    found = []
    ctx = question + " " + " ".join(h[0] for h in (history or [])[-2:])
    for tok in re.findall(r"[A-Za-zА-Яа-яІіЇїЄєҐґ$&\-]{2,12}", ctx):
        up = tok.upper().lstrip("$")
        r = quotes.ALIASES.get(up) or next((v for k, v in UA_STEMS.items() if up.startswith(k)), None)
        if r:
            found.append(r)
        elif tok.isupper() and tok.isascii() and 2 <= len(tok) <= 5:
            found.append(tok.upper())
    look = list(dict.fromkeys(found + syms))[:10]
    prices = []
    for s in look:
        try:
            p, c = quotes.quote(s)
            prices.append(f"{quotes.label(s, 'en')} ({s}): {quotes.money(s, p)} ({c:+.2f}% today)")
        except Exception:  # noqa: BLE001
            pass
    heads = []
    for s in list(dict.fromkeys(found))[:3] or look[:2]:
        heads += [f"[{quotes.label(s, 'en')}] {h['title']} ({h['source']})" for h in news(s, 5)]
    sd = site_data()
    latest = sd.get("latest") or {}
    report = (latest.get("report") or {}).get("text", "")[:2500]
    forecast = (latest.get("forecast") or {}).get("text", "")[:2500]
    ev = "\n".join(f"{datetime.fromtimestamp(e['ts'], BERLIN):%a %d.%m %H:%M} {e['title_en']} (forecast {e.get('forecast') or '-'}, prev {e.get('previous') or '-'})"
                   for e in (sd.get("calendar") or {}).get("events", []) if e["ts"] > time.time() - 3600)
    ind = "\n".join(sd.get("indicators") or [])
    pf = ""
    if holdings:
        tot = sum(holdings.values()) or 1
        pf = "User portfolio weights: " + ", ".join(f"{quotes.label(s, 'en')} {v / tot * 100:.0f}%" for s, v in holdings.items())
    now = datetime.now(BERLIN)
    dialog = ""
    if history:
        dialog = "Попередні повідомлення цієї розмови (для контексту уточнювальних питань):\n" + "\n".join(
            f"Користувач: {q}\nБот: {a}" for q, a, *_ in history[-4:]) + "\n\n"
    prompt = f"""Ти — помічник ринкового Telegram-бота FGuide. Зараз {now:%A %d.%m.%Y %H:%M} (Берлін).

{dialog}Питання користувача: «{question}»

СВІЖІ ДАНІ (використовуй їх, а не пам'ять, для всього, що стосується теперішнього):
Ціни:
{chr(10).join(prices) or '-'}
Індикатори настрою:
{ind or '-'}
Календар подій США цього тижня:
{ev or '-'}
{pf}
Заголовки новин за добу:
{chr(10).join(heads[:15]) or '-'}
Останній огляд бота:
{report or '-'}
Останній прогноз бота:
{forecast or '-'}

Відповідай {'українською' if uk else 'in English'}, коротко (до ~120 слів), по суті, простою мовою, звичайним текстом без markdown і без емодзі.
Якщо даних для відповіді немає — чесно скажи, чого не знаєш. Не давай порад купувати, продавати чи тримати і не називай цільових цін для угод;
можна пояснювати, що відбувається, які є сценарії і на що звертають увагу. Останній рядок: «{'Не фінпорада.' if uk else 'Not financial advice.'}»"""
    return claude(prompt, SMART, 900)


# ---------------------------------------------------------------- ранкове зведення
def _morning_ai(lang: str, mv: list[str], facts: list[str], heads: list[str], today_txt: str) -> dict:
    uk = lang == "uk"
    prompt = (("Ти аналітик Telegram-бота FGuide для звичайних людей. Напиши ранкове зведення українською — просто, "
               "конкретно, без жаргону і без порад купувати/продавати. Спирайся ЛИШЕ на ці дані, нічого не вигадуй; "
               "якщо причину руху не видно з новин — так і скажи.\n\n") if uk else
              ("You write the morning brief of the FGuide Telegram bot for ordinary people. Plain English, concrete, "
               "no jargon, no buy/sell advice. Use ONLY this data, invent nothing; if the reason for a move is not "
               "in the headlines, say so.\n\n"))
    prompt += (f"Changes over 24h: {', '.join(mv)}\nIndicators: {'; '.join(facts) or '-'}\n"
                f"Headlines: {' | '.join(dict.fromkeys(heads)) or '-'}\nToday's US events/earnings: {today_txt}\n\n")
    prompt += ('Answer ONLY JSON: {"verdict": "<one sentence: the mood this morning, max 120 chars>", '
               '"story": "<2-3 sentences: what happened since yesterday and the main reason>", '
               '"watch": ["<what to watch today, short>", "<one more>"]}' +
               (" — усі значення українською." if uk else ""))
    for model in (SMART, FAST):
        try:
            raw = claude(prompt, model, 800)
            m = re.search(r"\{[\s\S]*\}", raw or "")
            d = json.loads(m.group(0)) if m else {}
            if looks_complete(d.get("story", ""), 60) and d.get("verdict"):
                return d
            log(f"[digest] ai: неповна відповідь ({(raw or '')[:60]!r})")
        except Exception as e:  # noqa: BLE001
            log(f"[digest] ai: {str(e)[:100]}")
    return {}


def digest(syms: list[str], lang: str = "uk", holdings: dict | None = None) -> str:
    uk = lang == "uk"
    rows, moves, mv = [], {}, []
    for s in syms:
        try:
            p, c = quotes.quote(s)
        except Exception:  # noqa: BLE001
            continue
        moves[s] = c
        rows.append(html.escape(f"{quotes.label(s, lang):<10} {quotes.money(s, p):>11} {c:+6.2f}%"))
        mv.append(f"{quotes.label(s, 'en')} {c:+.2f}%")
    # події та звіти сьогодні
    evs = week_events(lang)
    today = datetime.now(BERLIN).date()
    todays = [e for e in evs if datetime.fromtimestamp(e["ts"], BERLIN).date() == today]
    ev_lines, ev_txt = [], []
    seen_t = set()
    for e in todays:
        g = e.get("group")
        key = (e["ts"], g or e.get("title"))
        if key in seen_t:
            continue
        seen_t.add(key)
        name = (GROUP_NAME[lang].get(g) if g else None) or e.get("title") or ""
        line = f"{datetime.fromtimestamp(e['ts'], BERLIN):%H:%M} <b>{html.escape(name)}</b>"
        if e.get("forecast"):
            line += f" — {'прогноз' if uk else 'forecast'} {html.escape(e['forecast'])}"
        rs = (site_data().get("reactions") or {}).get(g) if g else None
        if rs:
            pick = [s for s in syms if s in rs] or [s for s in ("NQ=F", "BTC-USD") if s in rs]
            line += ("\n   " + ("зазвичай рух за день: " if uk else "usual daily move: ") +
                     ", ".join(f"{quotes.label(s, lang)} ±{rs[s]['avg_abs']:.1f}%" for s in pick[:3]))
        ev_lines.append(line)
        ev_txt.append(f"{name} at {datetime.fromtimestamp(e['ts'], BERLIN):%H:%M} Berlin")
        if len(ev_lines) >= 5:
            break
    soon = earnings_soon(syms, 1)
    if soon:
        ev_lines.append(("Звіти компаній: " if uk else "Earnings: ") + ", ".join(f"{s} ({d})" for s, (d, _) in soon.items()))
        ev_txt.append("earnings: " + ", ".join(soon))
    # індикатори з поясненням (лише українською)
    ind, facts = [], []
    if uk:
        try:
            import macro
            only = ("vix", "fed", "rates") + (("etf", "lev") if any(is_crypto(s) for s in syms) else ())
            ind, facts = macro.explained_lines(moves, only)
        except Exception as e:  # noqa: BLE001
            log(f"[digest] indicators: {str(e)[:100]}")
    heads = []
    for s in (["NQ=F"] + [s for s in ("BTC-USD",) if any(is_crypto(x) for x in syms)]):
        try:
            heads += [h["title"] for h in news(s)[:5]]
        except Exception:  # noqa: BLE001
            pass
    ai = cached(f"morning:{lang}:{','.join(sorted(syms))}:{datetime.now(BERLIN):%Y%m%d%H}", 3600,
                lambda: _morning_ai(lang, mv, facts, heads, "; ".join(ev_txt) or "none"))
    head = f"☀️ <b>{'ДОБРОГО РАНКУ' if uk else 'GOOD MORNING'} · {datetime.now(BERLIN):%d.%m}</b>"
    parts = [head]
    if ai.get("verdict"):
        parts.append(f"<b>{'Коротко' if uk else 'In short'}:</b> {html.escape(ai['verdict'], quote=False)}")
    if ai.get("story"):
        parts.append(f"📰 <b>{'Що сталося' if uk else 'What happened'}</b>\n{html.escape(ai['story'], quote=False)}")
    parts.append("<pre>" + "\n".join(rows) + "</pre>")
    if ev_lines:
        parts.append(f"🗓 <b>{'Сьогодні' if uk else 'Today'}</b> ({'час Берлін' if uk else 'Berlin time'})\n" + "\n".join(ev_lines))
    else:
        parts.append("🗓 " + ("Сьогодні важливих даних США немає — ринок рухатимуть новини й настрій." if uk
                              else "No major US data today — news and mood will drive the market."))
    if ind:
        parts.append("🔎 <b>Що кажуть індикатори</b>\n" + "\n\n".join(ind))
    watch = [w for w in (ai.get("watch") or []) if isinstance(w, str) and w.strip()][:3]
    if watch:
        parts.append(f"👀 <b>{'На що дивитися' if uk else 'What to watch'}</b>\n" +
                     "\n".join(f"• {html.escape(w.strip(), quote=False)}" for w in watch))
    parts.append("Не фінпорада · /digest off — вимкнути" if uk else "Not financial advice · /digest off — turn off")
    return "\n\n".join(parts)


# ---------------------------------------------------------------- реакція на сюрприз (факт проти прогнозу)
SURPRISE_DESC = {
    "NFP": "US Non-Farm Payrolls headline number (actual vs consensus forecast)",
    "CPI": "US CPI m/m headline (actual vs consensus forecast)",
    "PPI": "US PPI m/m headline (actual vs consensus forecast)",
    "PCE": "US Core PCE Price Index m/m (actual vs consensus forecast)",
    "RETAIL": "US Retail Sales m/m headline (actual vs consensus forecast)",
}
SURPRISE_WORD = {
    "uk": {"above": "вище прогнозу", "below": "нижче прогнозу"},
    "en": {"above": "above forecast", "below": "below forecast"},
}


def seed_surprises(state: dict, group: str) -> bool:
    """Для кожної відомої дати події: факт вийшов вище, нижче чи на рівні прогнозу (Claude з веб-пошуком).
    Оновлюється раз на 45 днів. Повертає True, якщо був пошук."""
    if group not in SURPRISE_DESC:
        return False
    sp = state.setdefault("surprise", {})
    rec = sp.get(group) or {}
    dates = (state.get("evdates", {}).get(group) or {}).get("dates", [])
    if rec and time.time() - rec.get("ts", 0) < 45 * 86400:  # раз на 45 днів, навіть якщо частину дат не знайшли
        return False
    if len(dates) < 6 or not search_allowed(state):
        return False
    prompt = (f"For each of these release dates of the {SURPRISE_DESC[group]}, say whether the actual headline figure came in "
              f"ABOVE, BELOW or INLINE with the consensus forecast at the time of release: {', '.join(dates)}. "
              f"Use reliable sources (official releases and major financial news). "
              f"Answer ONLY with a JSON object mapping each date (YYYY-MM-DD) to \"above\", \"below\" or \"inline\"; "
              f"use null if you cannot verify a date.")
    text = ""
    try:
        text = claude(prompt, FAST, 2500, tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}])
    except Exception as e:  # noqa: BLE001
        log(f"[surprise] {group}: {str(e)[:120]}")
        return True
    m = re.search(r"\{[\s\S]*\}", text or "")
    labels = dict(rec.get("labels", {}))
    if m:
        try:
            for d, v in json.loads(m.group(0)).items():
                if d in dates and v in ("above", "below", "inline"):
                    labels[d] = v
        except Exception as e:  # noqa: BLE001
            log(f"[surprise] {group} json: {str(e)[:80]}")
    sp[group] = {"labels": labels, "ts": time.time()}
    return True


def surprise_reaction(sym: str, labels: dict) -> dict | None:
    """Середній рух у день події окремо для «вище прогнозу» і «нижче прогнозу»."""
    try:
        s = daily(sym)
    except Exception:  # noqa: BLE001
        return None
    idx = {d: i for i, (d, _) in enumerate(s)}
    out = {}
    for side in ("above", "below"):
        moves = []
        for ds, lab in labels.items():
            if lab != side:
                continue
            i = idx.get(date.fromisoformat(ds))
            if i:
                moves.append((s[i][1] / s[i - 1][1] - 1) * 100)
        if len(moves) >= 3:
            out[side] = {"n": len(moves), "up": sum(m > 0 for m in moves), "avg": round(sum(moves) / len(moves), 2)}
    return out if len(out) == 2 else None


def surprise_line(sym: str, r: dict, lang: str = "uk") -> str:
    parts = []
    for side in ("above", "below"):
        x = r[side]
        down = x["n"] - x["up"]
        arrow, k = ("↑", x["up"]) if x["up"] >= down else ("↓", down)
        parts.append(f"{SURPRISE_WORD[lang][side]} → {arrow} {k}/{x['n']} ({x['avg']:+.1f}%)")
    return f"{quotes.label(sym, lang)}: " + " · ".join(parts)


# ---------------------------------------------------------------- підсумок тижня
def week_change(sym: str) -> float | None:
    try:
        s = daily(sym)
    except Exception:  # noqa: BLE001
        return None
    if len(s) < 6:
        return None
    last_d = s[-1][0]
    base = next((c for d, c in reversed(s) if (last_d - d).days >= 7), None)
    return (s[-1][1] / base - 1) * 100 if base else None


def weekly(syms: list[str], lang: str = "uk", pf: dict | None = None) -> str:
    uk = lang == "uk"
    rows = []
    for s in syms:
        c = week_change(s)
        if c is not None:
            rows.append((c, s))
    rows.sort(reverse=True)
    today = datetime.now(BERLIN).date()
    parts = [f"<b>{'ПІДСУМОК ТИЖНЯ' if uk else 'WEEKLY RECAP'}</b> · {(today - timedelta(days=6)):%d.%m}–{today:%d.%m}"]
    if rows:
        parts.append("<pre>" + "\n".join(html.escape(f"{quotes.label(s, lang):<12} {c:+6.1f}%") for c, s in rows) + "</pre>")
    if pf:
        now_v = then_v = 0.0
        for s, h in pf.items():
            try:
                ser = daily(s)
                last_d = ser[-1][0]
                base = next((c for d, c in reversed(ser) if (last_d - d).days >= 7), None)
                if base:
                    now_v += ser[-1][1] * h["qty"]
                    then_v += base * h["qty"]
            except Exception:  # noqa: BLE001
                pass
        if then_v:
            d = now_v - then_v
            parts.append((f"Портфель за тиждень: {d:+,.0f}$ ({d / then_v * 100:+.1f}%)" if uk
                          else f"Portfolio this week: {d:+,.0f}$ ({d / then_v * 100:+.1f}%)").replace(",", " "))
    acc = (site_data().get("accuracy") or {})
    wk, base = acc.get("week") or {}, ((acc.get("base") or {}).get("simple") or {})
    if wk.get("total"):
        line = (f"Прогнози бота за тиждень: {wk['hits']}/{wk['total']} влучних ({wk['hits'] / wk['total'] * 100:.0f}%)" if uk
                else f"Bot forecasts this week: {wk['hits']}/{wk['total']} correct ({wk['hits'] / wk['total'] * 100:.0f}%)")
        if base.get("total"):
            line += (f"; проста стратегія за місяць — {base['hits'] / base['total'] * 100:.0f}%" if uk
                     else f"; simple rule over the month — {base['hits'] / base['total'] * 100:.0f}%")
        parts.append(line)
    evs = [e for e in week_events(lang) if e.get("group")]
    if evs:
        seen, lines = set(), []
        days = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Нд"] if uk else ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        for e in evs:
            if e["group"] in seen:
                continue
            seen.add(e["group"])
            dt = datetime.fromtimestamp(e["ts"], BERLIN)
            lines.append(f"{days[dt.weekday()]} {dt:%H:%M} {html.escape(e['title'] or '')}")
        parts.append(("<b>ГОЛОВНЕ НАСТУПНОГО ТИЖНЯ</b>\n" if uk else "<b>KEY EVENTS NEXT WEEK</b>\n") + "\n".join(lines[:6]))
    parts.append("Не фінпорада · /events — як активи реагують на ці події" if uk
                 else "Not financial advice · /events — how assets react to these events")
    return "\n\n".join(parts)
