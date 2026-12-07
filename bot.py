"""Market Pulse — Telegram-бот з оглядом ринку перед торговими сесіями.

Збирає свіжі новини (RSS) і котирування, передає їх Claude для аналізу
і надсилає українською в Telegram.

Змінні середовища (GitHub Secrets):
  TELEGRAM_BOT_TOKEN  — токен від @BotFather
  ANTHROPIC_API_KEY   — ключ Claude API (console.anthropic.com)
  TELEGRAM_CHAT_ID    — ваш chat id (якщо не задано, бот спробує знайти його сам)
  SESSION             — asia | europe | us | auto (за замовчуванням auto)
"""

import os
import sys
import re
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import anthropic
import feedparser
import requests

MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
UA = {"User-Agent": "Mozilla/5.0 (MarketPulseBot)"}
NEWS_MAX_AGE_HOURS = 16
MAX_ITEMS_PER_FEED = 12

FEEDS = {
    # Акції США / загальний ринок
    "CNBC Top News": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114",
    "CNBC Markets": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=15839069",
    "MarketWatch": "https://feeds.content.dowjones.io/public/rss/mw_topstories",
    "Yahoo Finance": "https://finance.yahoo.com/news/rssindex",
    "Investing.com": "https://www.investing.com/rss/news_25.rss",
    # Макро / ФРС
    "Federal Reserve": "https://www.federalreserve.gov/feeds/press_all.xml",
    "CNBC Economy": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258",
    # Крипта
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "Cointelegraph": "https://cointelegraph.com/rss",
    "Decrypt": "https://decrypt.co/feed",
}

YAHOO_SYMBOLS = {
    "^GSPC": "S&P 500",
    "^NDX": "Nasdaq-100",
    "^DJI": "Dow Jones",
    "^VIX": "VIX",
    "ES=F": "S&P 500 ф'ючерс",
    "NQ=F": "Nasdaq-100 ф'ючерс",
    "^TNX": "US 10Y дохідність",
    "DX-Y.NYB": "Індекс долара DXY",
    "GC=F": "Золото",
    "CL=F": "Нафта WTI",
}

CRYPTO_IDS = {"bitcoin": "BTC", "ethereum": "ETH", "solana": "SOL", "binancecoin": "BNB", "ripple": "XRP"}

SESSIONS = {
    # назва, місто, локальний час відкриття
    "asia": ("Азійська сесія (Токіо)", "Asia/Tokyo", "09:00"),
    "europe": ("Європейська сесія (Лондон)", "Europe/London", "08:00"),
    "us": ("Американська сесія (Нью-Йорк)", "America/New_York", "09:30"),
}


# ---------------------------------------------------------------- сесія
def detect_session(now_utc: datetime) -> str | None:
    """Визначає, перед якою сесією зараз запуск (з урахуванням літнього часу
    і можливої затримки cron у GitHub до ~50 хв)."""
    windows = {
        "asia": ("Asia/Tokyo", (8, 15), (9, 5)),
        "europe": ("Europe/London", (7, 15), (8, 25)),
        "us": ("America/New_York", (8, 15), (9, 25)),
    }
    for name, (tz, start, end) in windows.items():
        local = now_utc.astimezone(ZoneInfo(tz))
        if local.weekday() >= 5:
            continue
        minutes = local.hour * 60 + local.minute
        if start[0] * 60 + start[1] <= minutes < end[0] * 60 + end[1]:
            return name
    return None


# ---------------------------------------------------------------- дані
def fetch_news() -> list[dict]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=NEWS_MAX_AGE_HOURS)
    seen, items = set(), []
    for source, url in FEEDS.items():
        try:
            resp = requests.get(url, headers=UA, timeout=20)
            feed = feedparser.parse(resp.content)
        except Exception as e:  # noqa: BLE001
            print(f"[news] {source}: {e}", file=sys.stderr)
            continue
        for entry in feed.entries[:MAX_ITEMS_PER_FEED]:
            title = (entry.get("title") or "").strip()
            if not title or title.lower() in seen:
                continue
            published = entry.get("published_parsed") or entry.get("updated_parsed")
            if published:
                dt = datetime.fromtimestamp(time.mktime(published), tz=timezone.utc)
                if dt < cutoff:
                    continue
                when = dt.strftime("%d.%m %H:%M UTC")
            else:
                when = "?"
            summary = (entry.get("summary") or "").replace("\n", " ")
            # прибрати HTML-теги з опису
            summary = re.sub(r"<[^>]+>", "", summary)[:300]
            seen.add(title.lower())
            items.append({"source": source, "title": title, "summary": summary, "when": when})
    print(f"[news] зібрано {len(items)} новин", file=sys.stderr)
    return items


def fetch_yahoo() -> list[str]:
    lines = []
    for sym, name in YAHOO_SYMBOLS.items():
        try:
            r = requests.get(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
                params={"range": "5d", "interval": "1d"},
                headers=UA,
                timeout=15,
            )
            meta = r.json()["chart"]["result"][0]["meta"]
            price = meta["regularMarketPrice"]
            prev = meta.get("chartPreviousClose") or meta.get("previousClose")
            chg = (price / prev - 1) * 100 if prev else 0
            lines.append(f"{name}: {price:,.2f} ({chg:+.2f}% за 5 днів)")
        except Exception as e:  # noqa: BLE001
            print(f"[yahoo] {sym}: {e}", file=sys.stderr)
    return lines


def fetch_crypto() -> list[str]:
    try:
        r = requests.get(
            "https://api.coingecko.com/api/v3/simple/price",
            params={
                "ids": ",".join(CRYPTO_IDS),
                "vs_currencies": "usd",
                "include_24hr_change": "true",
            },
            headers=UA,
            timeout=15,
        )
        data = r.json()
        return [
            f"{CRYPTO_IDS[k]}: ${v['usd']:,.2f} ({v.get('usd_24h_change', 0):+.2f}% за 24 год)"
            for k, v in data.items()
        ]
    except Exception as e:  # noqa: BLE001
        print(f"[crypto] {e}", file=sys.stderr)
        return []


# ---------------------------------------------------------------- аналіз
def analyze(session_key: str, news: list[dict], quotes: list[str], crypto: list[str]) -> str:
    title, tz, open_time = SESSIONS[session_key]
    now_local = datetime.now(ZoneInfo("Europe/Berlin")).strftime("%d.%m.%Y %H:%M")
    news_block = "\n".join(f"- [{n['source']}, {n['when']}] {n['title']} — {n['summary']}" for n in news) or "(новин не отримано)"

    prompt = f"""Ти — досвідчений ринковий аналітик. Зараз {now_local} (Берлін). Попереду: {title}, відкриття о {open_time} за місцевим часом.

КОТИРУВАННЯ:
{chr(10).join(quotes) or "(немає даних)"}

КРИПТА:
{chr(10).join(crypto) or "(немає даних)"}

СВІЖІ НОВИНИ (останні {NEWS_MAX_AGE_HOURS} год):
{news_block}

Напиши СТИСЛИЙ огляд для Telegram УКРАЇНСЬКОЮ (фокус: крипта, акції США, макро/ФРС). Максимум 1300 символів.
Формат (рівно так, без зайвих розділів):
🧭 Настрій: одне речення, 2–3 ключові цифри.
📰 Головне:
• подія → вплив: актив ↑/↓ (слабко/помірно/сильно)
(3–4 пункти, кожен — один рядок до 110 символів; крипту і ФРС включай сюди, якщо важливо)
👀 Сьогодні: 2 пункти, по одному короткому рядку. Перед ним додай розділ «💬 Інвестори:» — 2 пункти: що прогнозують банки й аналітики (з новин) і на що ставлять гроші ринки прогнозів та трейдери (рядки ІНВЕСТОРИ).

Правила: лише факти з наданих даних, нічого не вигадуй. Без вступів, пояснень і застережень про якість даних. Простий текст з емодзі, без Markdown (*, #, _). Останній рядок: «Не фінпорада.»"""

    client = anthropic.Anthropic()
    msg = client.messages.create(
        model=MODEL,
        max_tokens=8000,
        messages=[{"role": "user", "content": prompt}],
    )
    body = "".join(b.text for b in msg.content if b.type == "text").strip()
    header = f"📊 FGuide — {title}\n🕒 {now_local} (Берлін)\n\n"
    return header + body


# ---------------------------------------------------------------- Telegram
def tg(method: str, **params):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    url = f"https://api.telegram.org/bot{token}/{method}"
    for attempt in range(3):  # короткі мережеві збої (обрив з'єднання) — повторюємо
        try:
            r = requests.post(url, json=params, timeout=30)
            break
        except (requests.exceptions.ConnectionError, requests.exceptions.ConnectTimeout):
            if attempt == 2:
                raise
            time.sleep(3 * (attempt + 1))
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method}: {data}")
    return data["result"]


def resolve_chat_ids() -> list[str]:
    raw = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if raw:
        return [c.strip() for c in raw.split(",") if c.strip()]
    # Якщо chat id не задано — шукаємо, хто писав боту (останні 24 год)
    me = tg("getMe")
    print(f"Токен належить боту: @{me.get('username')}")
    updates = tg("getUpdates")
    ids = []
    for u in updates:
        chat = (u.get("message") or {}).get("chat") or {}
        if chat.get("type") == "private" and str(chat["id"]) not in ids:
            ids.append(str(chat["id"]))
    if not ids:
        raise SystemExit(
            "Не знайдено chat id. Натисніть Start у боті, запустіть workflow вручну "
            "і збережіть показаний chat id у секрет TELEGRAM_CHAT_ID."
        )
    print(f"::notice::Знайдено chat id: {', '.join(ids)} — збережіть у секрет TELEGRAM_CHAT_ID")
    return ids


def send(text: str, chat_ids: list[str]):
    limit = 4000
    chunks, buf = [], ""
    for para in text.split("\n"):
        while len(para) > limit:  # надто довгий рядок — ріжемо примусово
            if buf.strip():
                chunks.append(buf)
                buf = ""
            chunks.append(para[:limit])
            para = para[limit:]
        if len(buf) + len(para) + 1 > limit:
            chunks.append(buf)
            buf = ""
        buf += para + "\n"
    if buf.strip():
        chunks.append(buf)
    chunks = [c for c in chunks if c.strip()]
    for chat_id in chat_ids:
        for chunk in chunks:
            tg("sendMessage", chat_id=chat_id, text=chunk, disable_web_page_preview=True)


# ---------------------------------------------------------------- панель з кнопками
PANEL_MARK = "📊 Пульс ринку"

# (назва, джерело, символ, посилання на графік)
PANEL_ASSETS = [
    ("BTC", "cg", "bitcoin", "https://www.tradingview.com/symbols/BTCUSD/"),
    ("ETH", "cg", "ethereum", "https://www.tradingview.com/symbols/ETHUSD/"),
    ("SOL", "cg", "solana", "https://www.tradingview.com/symbols/SOLUSD/"),
    ("XRP", "cg", "ripple", "https://www.tradingview.com/symbols/XRPUSD/"),
    ("S&P 500", "yf", "^GSPC", "https://www.tradingview.com/symbols/SPX/"),
    ("Nasdaq-100", "yf", "^NDX", "https://www.tradingview.com/symbols/NASDAQ-NDX/"),
    ("Золото", "yf", "GC=F", "https://www.tradingview.com/symbols/TVC-GOLD/"),
    ("Нафта", "yf", "CL=F", "https://www.tradingview.com/symbols/TVC-USOIL/"),
]

MARKET_HOURS = [  # біржа, часовий пояс, відкриття, закриття
    ("Азія", "Asia/Tokyo", (9, 0), (15, 0)),
    ("Європа", "Europe/London", (8, 0), (16, 30)),
    ("США", "America/New_York", (9, 30), (16, 0)),
]


def open_markets(now_utc: datetime) -> list[str]:
    result = []
    for name, tz, (oh, om), (ch, cm) in MARKET_HOURS:
        local = now_utc.astimezone(ZoneInfo(tz))
        m = local.hour * 60 + local.minute
        if local.weekday() < 5 and oh * 60 + om <= m < ch * 60 + cm:
            result.append(name)
    return result


def daily_change_yahoo(sym: str):
    """Ціна і зміна від закриття попереднього дня."""
    r = requests.get(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
        params={"range": "1d", "interval": "15m"},
        headers=UA,
        timeout=15,
    )
    meta = r.json()["chart"]["result"][0]["meta"]
    price = meta["regularMarketPrice"]
    prev = meta.get("chartPreviousClose") or meta.get("previousClose")
    return price, (price / prev - 1) * 100 if prev else 0.0


def fmt_price(p: float) -> str:
    if p >= 1000:
        return f"{p:,.0f}".replace(",", " ")
    return f"{p:,.2f}" if p >= 1 else f"{p:.4g}"


LAST_ROWS: list = []  # (назва, ціна, зміна %, url) — для картки


def build_panel(now_utc: datetime):
    cg = {}
    try:
        ids = ",".join(a[2] for a in PANEL_ASSETS if a[1] == "cg")
        cg = requests.get(
            "https://api.coingecko.com/api/v3/simple/price",
            params={"ids": ids, "vs_currencies": "usd", "include_24hr_change": "true"},
            headers=UA,
            timeout=15,
        ).json()
    except Exception as e:  # noqa: BLE001
        print(f"[panel] coingecko: {e}", file=sys.stderr)

    # поза основною сесією США індекси стоять на вчорашньому закритті — показуємо ф'ючерси
    us_open = "США" in open_markets(now_utc)
    futures = {"^GSPC": "ES=F", "^NDX": "NQ=F"}
    rows = []  # (назва, ціна, зміна %, url)
    for name, src, sym, url in PANEL_ASSETS:
        try:
            if src == "cg":
                price, chg = cg[sym]["usd"], cg[sym].get("usd_24h_change", 0.0)
            else:
                if not us_open and sym in futures:
                    sym = futures[sym]
                __import__("card").YF[name] = sym  # графік на картці — по тому ж символу
                price, chg = daily_change_yahoo(sym)
            rows.append((name, price, chg, url))
        except Exception as e:  # noqa: BLE001
            print(f"[panel] {name}: {e}", file=sys.stderr)
    if not rows:
        raise RuntimeError("Не вдалося отримати жодної ціни для панелі")
    LAST_ROWS[:] = rows

    def icon(c):
        return "🟢" if c >= 0.05 else "🔴" if c <= -0.05 else "⚪"

    berlin = now_utc.astimezone(ZoneInfo("Europe/Berlin"))
    markets = open_markets(now_utc)
    status = "🟢 Відкриті: " + ", ".join(markets) if markets else "🌙 Біржі акцій закриті · крипта 24/7"
    mover = max(rows, key=lambda r: abs(r[2]))
    interval = "3" if berlin.weekday() < 5 else "4"

    lines = [
        f"{PANEL_MARK} · {berlin:%d.%m %H:%M} (Берлін)",
        status,
        "",
        *[f"{icon(c)} {n}: {'$' if src_is_usd(n) else ''}{fmt_price(p)}" for n, p, c, _ in rows],
        "",
        f"⚡ Найбільший рух: {mover[0]} {mover[2]:+.2f}%", *__import__("extras").panel_lines(),
        "Крипта — за 24 год, акції/товари — від учорашнього закриття"
        + ("" if us_open else "; S&P і Nasdaq — ф'ючерси (біржа США закрита)") + ". Оновлюється щогодини.",
    ]
    text = "\n".join(lines)

    buttons = [
        {"text": f"{icon(c)} {n} {c:+.2f}%", "url": url} for n, p, c, url in rows
    ]
    keyboard = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    return text, {"inline_keyboard": keyboard}


def src_is_usd(name: str) -> bool:
    return name in {"BTC", "ETH", "SOL", "XRP", "Золото", "Нафта"}


def update_panel(chat_ids: list[str]):
    text, markup = build_panel(datetime.now(timezone.utc))
    try:  # основний варіант — chrome-картка з цінами
        __import__("design").update_panel_photo(chat_ids, text, markup, list(LAST_ROWS))
        return
    except Exception as e:  # noqa: BLE001
        print(f"[panel] картка не вийшла, текстова панель: {e}", file=sys.stderr)
    for chat_id in chat_ids:
        pinned = tg("getChat", chat_id=chat_id).get("pinned_message") or {}
        is_ours = (pinned.get("from") or {}).get("is_bot") and (pinned.get("text") or "").startswith(PANEL_MARK)
        if is_ours:
            try:
                tg("editMessageText", chat_id=chat_id, message_id=pinned["message_id"],
                   text=text, reply_markup=markup, disable_web_page_preview=True)
                print("Панель оновлено")
                continue
            except RuntimeError as e:
                if "not modified" in str(e):
                    continue
                print(f"[panel] не вдалося відредагувати, створюю нову: {e}", file=sys.stderr)
        msg = tg("sendMessage", chat_id=chat_id, text=text, reply_markup=markup,
                 disable_web_page_preview=True, disable_notification=True)
        tg("pinChatMessage", chat_id=chat_id, message_id=msg["message_id"], disable_notification=True)
        print("Панель створено і закріплено")


# ---------------------------------------------------------------- main
def main():
    if os.environ.get("MODE", "report").strip().lower() == "panel":
        update_panel(resolve_chat_ids())
        return

    session = os.environ.get("SESSION", "auto").strip().lower() or "auto"
    if session == "auto":
        session = detect_session(datetime.now(timezone.utc))
        if session is None:
            print("Зараз не час перед сесією (інший запуск cron для літнього/зимового часу) — пропускаю.")
            return
    if session not in SESSIONS:
        raise SystemExit(f"Невідома сесія: {session}")

    chat_ids = resolve_chat_ids()
    news = fetch_news()
    quotes = fetch_yahoo()
    crypto = fetch_crypto() + __import__("extras").investor_data()
    report = analyze(session, news, quotes, crypto) + __import__("extras").calendar_block(session)
    print(report)
    __import__("design").send_html(report, chat_ids, "report")
    print("Надіслано ✅")
    try:  # на початку кожної сесії панель теж оновлюється
        update_panel(chat_ids)
    except Exception as e:  # noqa: BLE001
        print(f"[panel] {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
