"""Прогнози: 🎯 по активах бота (після кожного огляду) і 🤖 ШІ-акції в фокусі (перед відкриттям США).

Для 3–5 акцій, про які зараз говорять новини (або які звітують сьогодні):
- що сталося;
- сценарії руху ціни на день (↑/↓ у %), прив'язані до типового денного руху акції;
- що кажуть аналітики: рейтинги купувати/тримати/продавати і середня цільова ціна;
- окремо: що відзначають аналітики (підвищення/зниження рейтингів, найбільший потенціал до цілі)
  і коротка думка бота.

Це огляд думок і сценаріїв, а не інвестиційна порада.
"""

import math
import os
import re
import statistics
import sys
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import feedparser
import requests

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"}
MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
MAX_STOCKS = 5

# ШІ-компанії, за якими стежимо; значення — як їх називають у новинах
WATCH = {
    "NVDA": r"nvidia", "MSFT": r"microsoft", "GOOGL": r"alphabet|google", "META": r"\bmeta\b",
    "AMZN": r"amazon|\baws\b", "AVGO": r"broadcom", "AMD": r"\bamd\b", "TSM": r"\btsmc\b|taiwan semiconductor",
    "PLTR": r"palantir", "ORCL": r"oracle", "ARM": r"\barm holdings\b", "MU": r"micron", "SMCI": r"supermicro|super micro",
}

# Активи, що вже є в боті (панель): назва, тикер Yahoo, як шукати в новинах
ASSETS = [
    ("BTC", "BTC-USD", r"bitcoin|\bbtc\b|crypto"),
    ("ETH", "ETH-USD", r"ether|\beth\b|crypto"),
    ("SOL", "SOL-USD", r"solana|\bsol\b"),
    ("XRP", "XRP-USD", r"\bxrp\b|ripple"),
    ("S&P 500 (ф'ючерс)", "ES=F", r"s&p|stocks|wall street|equities|\bfed\b"),
    ("Nasdaq-100 (ф'ючерс)", "NQ=F", r"nasdaq|tech stocks|\bai\b|chip"),
    ("Золото", "GC=F", r"\bgold\b"),
    ("Нафта WTI", "CL=F", r"\boil\b|crude|opec|brent|\bwti\b"),
]


def log(msg: str):
    print(msg, file=sys.stderr)


# ---------------------------------------------------------------- дані
def price_stats(sym: str) -> dict:
    """Ціна, зміна за день/5 днів, премаркет і типовий денний рух (1σ за 20 днів)."""
    r = requests.get(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
        params={"range": "2mo", "interval": "1d"}, headers=UA, timeout=15,
    ).json()["chart"]["result"][0]
    closes = [c for c in r["indicators"]["quote"][0]["close"] if c is not None]
    rets = [math.log(b / a) for a, b in zip(closes[-21:-1], closes[-20:])]
    sigma = statistics.pstdev(rets) * 100 if len(rets) > 5 else None
    last = closes[-1]
    out = {
        "price": last,
        "chg_1d": (closes[-1] / closes[-2] - 1) * 100 if len(closes) > 1 else None,
        "chg_5d": (closes[-1] / closes[-6] - 1) * 100 if len(closes) > 5 else None,
        "sigma": sigma,
        "premarket": None,
    }
    try:  # премаркет / позаторгові ціни
        rp = requests.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
            params={"range": "1d", "interval": "5m", "includePrePost": "true"}, headers=UA, timeout=15,
        ).json()["chart"]["result"][0]
        pts = [c for c in rp["indicators"]["quote"][0]["close"] if c is not None]
        if pts and abs(pts[-1] / last - 1) > 0.0001:
            out["premarket"] = (pts[-1] / last - 1) * 100
            out["price_now"] = pts[-1]
    except Exception as e:  # noqa: BLE001
        log(f"[stocks] {sym} premarket: {e}")
    return out


def _num(v):
    try:
        return float(re.sub(r"[^\d.\-]", "", str(v)))
    except ValueError:
        return None


def analyst_view(sym: str) -> dict | None:
    """Консенсус аналітиків (Nasdaq): середня/мін/макс ціль і кількість рейтингів."""
    r = requests.get(
        f"https://api.nasdaq.com/api/analyst/{sym}/targetprice",
        headers={**UA, "Accept": "application/json"}, timeout=15,
    ).json()
    data = (r or {}).get("data") or {}
    co = data.get("consensusOverview") or data
    flat = {k.lower(): v for k, v in co.items()} if isinstance(co, dict) else {}
    res = {
        "target": _num(flat.get("pricetarget")),
        "low": _num(flat.get("lowpricetarget")),
        "high": _num(flat.get("highpricetarget")),
        "buy": _num(flat.get("buy")),
        "hold": _num(flat.get("hold")),
        "sell": _num(flat.get("sell")),
    }
    return res if res["target"] or res["buy"] is not None else None


def ticker_news(sym: str, limit: int = 6) -> list[str]:
    feed = feedparser.parse(requests.get(
        "https://feeds.finance.yahoo.com/rss/2.0/headline",
        params={"s": sym, "region": "US", "lang": "en-US"}, headers=UA, timeout=15,
    ).content)
    out, cutoff = [], time.time() - 3 * 86400
    for e in feed.entries:
        pub = e.get("published_parsed")
        if pub and time.mktime(pub) < cutoff:
            continue
        out.append(e.get("title", "").strip())
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- вибір акцій
def pick_tickers(news: list[dict], earnings: list[str]) -> list[str]:
    counts = {}
    text = [f"{n.get('title', '')} {n.get('summary', '')}".lower() for n in news]
    for sym, pat in WATCH.items():
        rx = re.compile(pat + r"|\b" + sym.lower() + r"\b")
        c = sum(1 for t in text if rx.search(t))
        if c:
            counts[sym] = c
    picked = []
    for sym in earnings:  # ШІ-компанії, що звітують сьогодні, — у пріоритеті
        if sym in WATCH and sym not in picked:
            picked.append(sym)
    for sym, _ in sorted(counts.items(), key=lambda kv: -kv[1]):
        if sym not in picked:
            picked.append(sym)
    return picked[:MAX_STOCKS]


def fallback_movers(n: int) -> list[str]:
    moves = []
    for sym in WATCH:
        try:
            st = price_stats(sym)
            if st["chg_1d"] is not None:
                moves.append((abs(st["chg_1d"]), sym))
        except Exception:  # noqa: BLE001
            continue
    return [s for _, s in sorted(moves, reverse=True)[:n]]


# ---------------------------------------------------------------- аналіз
def build_dossier(sym: str, news: list[dict]) -> str:
    lines = [f"=== {sym} ==="]
    try:
        st = price_stats(sym)
        p = st.get("price_now", st["price"])
        parts = [f"закриття ${st['price']:,.2f}", f"зараз ${p:,.2f}"]
        if st["premarket"] is not None:
            parts.append(f"поза основною сесією {st['premarket']:+.2f}% від закриття")
        if st["chg_1d"] is not None:
            parts.append(f"вчора {st['chg_1d']:+.2f}%")
        if st["chg_5d"] is not None:
            parts.append(f"5 днів {st['chg_5d']:+.2f}%")
        if st["sigma"]:
            parts.append(f"типовий денний рух ±{st['sigma']:.1f}% (1σ за 20 днів)")
        lines.append("ЦІНА: " + ", ".join(parts))
    except Exception as e:  # noqa: BLE001
        log(f"[stocks] {sym} price: {e}")
        p = None
    try:
        av = analyst_view(sym)
        if av:
            parts = []
            if av["buy"] is not None:
                parts.append(f"купувати {av['buy']:.0f} / тримати {av['hold'] or 0:.0f} / продавати {av['sell'] or 0:.0f}")
            if av["target"]:
                up = f" ({(av['target'] / p - 1) * 100:+.0f}% від поточної)" if p else ""
                parts.append(f"середня ціль ${av['target']:,.2f}{up}")
            if av["low"] and av["high"]:
                parts.append(f"діапазон цілей ${av['low']:,.0f}–${av['high']:,.0f}")
            lines.append("АНАЛІТИКИ (консенсус Nasdaq): " + "; ".join(parts))
    except Exception as e:  # noqa: BLE001
        log(f"[stocks] {sym} analysts: {e}")
    heads = []
    try:
        heads = ticker_news(sym)
    except Exception as e:  # noqa: BLE001
        log(f"[stocks] {sym} news: {e}")
    pat = re.compile(WATCH.get(sym, re.escape(sym.lower())) + r"|\b" + sym.lower() + r"\b")
    heads += [f"{n['title']} — {n.get('summary', '')[:160]}" for n in news
              if pat.search(f"{n['title']} {n.get('summary', '')}".lower())][:5]
    if heads:
        lines.append("НОВИНИ:\n" + "\n".join(f"- {h}" for h in heads[:10]))
    return "\n".join(lines)


def analyze(dossiers: list[str], earnings: list[str]) -> str:
    import anthropic

    now = datetime.now(ZoneInfo("Europe/Berlin")).strftime("%d.%m.%Y %H:%M")
    prompt = f"""Ти — досвідчений аналітик ринку ШІ-компаній США. Зараз {now} (Берлін), скоро відкриття торгів у Нью-Йорку.
Сьогодні звітують: {", ".join(earnings) or "немає даних"}.

ДАНІ ПО АКЦІЯХ:
{chr(10).join(dossiers)}

Напиши повідомлення для Telegram УКРАЇНСЬКОЮ. Формат рівно такий (простий текст з емодзі, без Markdown *, #, _):

🤖 ШІ-акції в фокусі

Для кожної акції (до 5):
🔹 ТИКЕР $ціна «зараз» (зміна поза основною сесією ±x%, якщо є); сценарії рахуй від ціни «зараз»
Що сталося: одне речення з новин.
Сценарії на сьогодні: ↑ до +a% — якщо ...; ↓ до −b% — якщо ... (тобто ціна ≈ $X / $Y)
Аналітики: купувати/тримати/продавати і середня ціль з потенціалом у % — лише якщо ці дані є; якщо є свіже підвищення/зниження рейтингу в новинах — згадай.

💡 Що відзначають аналітики: 2–3 пункти — свіжі зміни рейтингів і цілей з новин; у яких акцій зі списку найбільший потенціал до середньої цілі за консенсусом.

🤔 Думка бота: 2–3 речення твого власного аналізу — який загальний настрій, де бачиш найбільше можливостей і найбільші ризики, і чому. Будь збалансованим: для кожної можливості назви ризик.

Правила:
- Сценарії прив'язуй до «типового денного руху» акції: зазвичай від 0,5σ до 1,5σ; у день звіту — до 2–3σ. Не вигадуй точність, округлюй до 0,5%.
- Цифри аналітиків і новини бери ЛИШЕ з наданих даних, нічого не вигадуй. Якщо даних немає — так і напиши або пропусти.
- Не давай прямих вказівок «купуйте/продавайте». Пиши «аналітики рекомендують…», «на мою оцінку…».
- До 1800 символів.
- Останній рядок: «Не фінпорада: сценарії — оцінка ймовірних рухів, а не прогноз.»"""
    msg = anthropic.Anthropic().messages.create(
        model=MODEL, max_tokens=8000, messages=[{"role": "user", "content": prompt}]
    )
    return "".join(b.text for b in msg.content if b.type == "text").strip()


def run(chat_ids: list[str], news: list[dict] | None = None):
    import bot
    import extras

    if news is None:
        news = bot.fetch_news()
    earnings = []
    try:
        ny = datetime.now(timezone.utc).astimezone(ZoneInfo("America/New_York"))
        earnings = [s.split(" ")[0] for s in extras.fetch_earnings(ny)]
    except Exception as e:  # noqa: BLE001
        log(f"[stocks] earnings: {e}")
    tickers = pick_tickers(news, earnings)
    if len(tickers) < 4:
        tickers += [s for s in fallback_movers(MAX_STOCKS) if s not in tickers][: MAX_STOCKS - len(tickers)]
    log(f"[stocks] обрано: {tickers}")
    if not tickers:
        return
    dossiers = [build_dossier(s, news) for s in tickers]
    text = analyze(dossiers, earnings)
    print(text)
    __import__("design").send_html(text, chat_ids, "ai")
    print("ШІ-акції надіслано ✅")


# ---------------------------------------------------------------- прогноз по активах бота
SESSION_TITLES = {"asia": "азійську сесію", "europe": "європейську сесію", "us": "американську сесію",
                  "weekend": "вихідні (найближчу добу)"}
WEEKEND_NOTE = ("Зараз вихідні: торгується лише крипта. Біржі акцій, золота й нафти закриті до неділі 23:00 (Берлін) — "
                "для S&P 500, Nasdaq-100, Золота й Нафти дай сценарій на відкриття тижня (ці прогнози не зараховуються в точність).")


def assets_dossier(news: list[dict]) -> str:
    out = []
    for name, sym, pat in ASSETS:
        lines = [f"=== {name} ==="]
        try:
            st = price_stats(sym)
            p = st.get("price_now", st["price"])
            parts = [f"зараз ${p:,.2f}"]
            if st["chg_1d"] is not None:
                parts.append(f"за добу {st['chg_1d']:+.2f}%")
            if st["chg_5d"] is not None:
                parts.append(f"5 днів {st['chg_5d']:+.2f}%")
            if st["sigma"]:
                parts.append(f"типовий денний рух ±{st['sigma']:.1f}% (1σ за 20 днів)")
            lines.append("ЦІНА: " + ", ".join(parts))
        except Exception as e:  # noqa: BLE001
            log(f"[assets] {name}: {e}")
        rx = re.compile(pat)
        heads = [f"- {n['title']}" for n in news if rx.search(f"{n['title']} {n.get('summary', '')}".lower())][:6]
        if heads:
            lines.append("НОВИНИ:\n" + "\n".join(heads))
        out.append("\n".join(lines))
    return "\n".join(out)


def run_assets(chat_ids: list[str], session: str = "", news: list[dict] | None = None):
    """🎯 Прогноз по активах бота: сценарії руху і що думають інвестори."""
    import anthropic
    import bot
    import extras

    if news is None:
        news = bot.fetch_news()
    dossier = assets_dossier(news)
    context = []
    for fn in (extras.indicator_lines, extras.investor_data):
        try:
            context += fn()
        except Exception as e:  # noqa: BLE001
            log(f"[assets] context: {e}")
    now = datetime.now(ZoneInfo("Europe/Berlin")).strftime("%d.%m.%Y %H:%M")
    horizon = SESSION_TITLES.get(session, "найближчу добу")
    weekend_note = WEEKEND_NOTE if session == "weekend" else ""
    prompt = f"""Ти — досвідчений аналітик ринків (крипта, індекси США, сировина). Зараз {now} (Берлін). Горизонт прогнозу — на {horizon} (~8–24 год).

ДАНІ ПО АКТИВАХ:
{dossier}

НАСТРІЙ І ОЧІКУВАННЯ ІНВЕСТОРІВ:
{chr(10).join(context) or "(немає даних)"}

{__import__("accuracy").lessons_prompt()}
Напиши повідомлення для Telegram УКРАЇНСЬКОЮ (простий текст з емодзі, без Markdown *, #, _). Формат:

🎯 Прогноз на {horizon}
{weekend_note}
Коротко: ОДИН рядок простими словами для новачка — що ймовірніше з криптою, акціями, золотом і нафтою і головна причина (без цін і без значка $; рядок починай словом «Коротко:»).

Для кожного активу (BTC, ETH, SOL, XRP, S&P 500, Nasdaq-100, Золото, Нафта) — 2 рядки:
🔸 НАЗВА $ціна — базовий сценарій: ↑/↓/↔ (ймовірніше зростання / падіння / боковик), впевненість: висока/середня/низька
   ↑ до +a% ($X), якщо …; ↓ до −b% ($Y), якщо … · Інвестори: що показують ставки/опціони/індекси страху/прогнози банків з новин (коротко, лише з даних)

💡 Що радять і на що ставлять інвестори: 2–3 пункти — що прогнозують банки й аналітики (з новин), на що ставлять гроші ринки прогнозів, куди тече капітал.

🤔 Думка бота: 2–3 речення власного аналізу — який актив виглядає найсильніше і найслабше зараз і чому, головний ризик.

Правила:
- Межі руху прив'язуй до «типового денного руху» активу: зазвичай 0,5–1,5σ. Округлюй до 0,5%. Ціни в дужках рахуй від «зараз».
- Базовий сценарій обирай на основі новин, імпульсу (зміна за добу/5 днів) і настрою інвесторів; якщо сигнали суперечливі — ↔.
- Впевненість чесна: «висока» — лише коли сигнали явно збігаються; при суперечливих даних або перед важливою подією — «низька». Бот перевіряє, чи впевнені прогнози справді точніші.
- Факти, цифри й прогнози банків бери ЛИШЕ з наданих даних; нічого не вигадуй.
- Не пиши «купуйте/продавайте»; пиши «інвестори ставлять на…», «аналітики очікують…», «на мою оцінку…».
- До 2000 символів.
- Останній рядок: «Не фінпорада: сценарії — оцінка ймовірних рухів, а не прогноз.»"""
    text = ""
    for attempt in range(3):  # якщо відповідь обірвалася — перепитати
        msg = anthropic.Anthropic().messages.create(
            model=MODEL, max_tokens=8000, messages=[{"role": "user", "content": prompt}]
        )
        text = "".join(b.text for b in msg.content if b.type == "text").strip()
        log(f"[assets] спроба {attempt + 1}: stop={msg.stop_reason}, {len(text)} символів")
        if msg.stop_reason == "end_turn" and len(text) > 800 and text.count("🔸") >= 6:
            break
    print(text)
    __import__("design").send_html(text, chat_ids, "forecast")
    print("Прогноз по активах надіслано ✅")


if __name__ == "__main__":
    import bot

    run(bot.resolve_chat_ids())
