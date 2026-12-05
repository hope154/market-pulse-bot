"""Оформлення: у Telegram — лише закріплена картка з цінами й щогодинне оновлення (без емодзі).
Огляди, прогнози, ШІ-акції й алерти зберігаються в state.json і публікуються на сайті (Mini App).
"""

import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests

APP_URL = "https://hope154.github.io/market-pulse-bot/?v=3"
BERLIN = ZoneInfo("Europe/Berlin")
PROFILE_V = 7

EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\U0001F1E6-\U0001F1FF☀-➿⬀-⯿⌀-⏿"
    "️‍⃣←-↙↩-↪⤴⤵〰〽]"
)
ARROWS_KEEP = {"↑", "→", "↓", "↔"}  # стрілки ↑ → ↓ ↔ — це текст, лишаємо


def strip_emoji(text: str) -> str:
    out = EMOJI.sub(lambda m: m.group(0) if m.group(0) in ARROWS_KEEP else "", text)
    out = re.sub(r"(?m)^[ \t]+", "", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out.strip()


def log(msg: str):
    print(msg, file=sys.stderr)


def tg(method: str, files=None, **params):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    url = f"https://api.telegram.org/bot{token}/{method}"
    if files:
        data = {k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v) for k, v in params.items()}
        r = requests.post(url, data=data, files=files, timeout=60)
    else:
        r = requests.post(url, json=params, timeout=60)
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method}: {data.get('description')}")
    return data["result"]


# ---------------------------------------------------------------- огляди → сайт
def translate(text: str, state: dict | None = None) -> str:
    """Переклад українського ринкового тексту англійською (Haiku, дешево). Кешується в state["tr"]."""
    import hashlib

    import extras

    if not text.strip() or not os.environ.get("ANTHROPIC_API_KEY"):
        return ""
    st = state if state is not None else extras.load_state()
    cache = st.setdefault("tr", {})
    key = hashlib.sha1(text.encode()).hexdigest()[:16]
    if key in cache:
        return cache[key]
    try:
        import anthropic

        msg = anthropic.Anthropic().messages.create(
            model=os.environ.get("ALERT_MODEL", "claude-haiku-5-5"), max_tokens=3000,
            messages=[{"role": "user", "content": (
                "Translate this Ukrainian financial market text into natural, concise English. Keep line breaks, "
                "numbers, tickers, $ prices, % and arrows (↑ ↓ ↔ →) exactly. No emoji. Output only the translation.\n\n"
                + text)}])
        out = "".join(b.text for b in msg.content if b.type == "text").strip()
    except Exception as e:  # noqa: BLE001
        log(f"[design] translate: {str(e)[:120]}")
        return ""
    cache[key] = out
    for k in list(cache)[:-300]:
        cache.pop(k, None)
    if state is None:
        extras.save_state(st)
    return out


def remember(kind: str, text: str):
    """Зберігає останній огляд/прогноз (укр + англ) у state.json — його показує сайт."""
    import extras

    clean = strip_emoji(text)
    item = {"text": clean, "ts": int(time.time()), "text_en": translate(clean)}
    state = extras.load_state()
    state.setdefault("latest", {})[kind] = item
    extras.save_state(state)


def send_html(text: str, chat_ids: list[str], kind: str = "report", buttons=None, title: str = ""):
    """Раніше надсилало огляд у Telegram; тепер огляди живуть лише на сайті."""
    try:
        remember(kind, text)
        print(f"Збережено для сайту: {kind}")
    except Exception as e:  # noqa: BLE001
        log(f"[design] remember: {e}")
    if kind == "forecast":
        try:
            __import__("accuracy").record(text)
        except Exception as e:  # noqa: BLE001
            log(f"[design] accuracy: {e}")


def app_button(text: str = "Відкрити сайт"):
    return {"text": text, "web_app": {"url": APP_URL}}


# ---------------------------------------------------------------- панель-картинка
def gauges_from(text: str):
    g = []
    m = re.search(r"Страх/жадібність, крипта: (\d+)/100 — ([^\n(]+)", text)
    if m:
        g.append(("Страх/жадібність · крипта", float(m.group(1)), 0, 100, m.group(2).strip()))
    m = re.search(r"Страх/жадібність, акції США \(CNN\): (\d+)/100 — ([^\n(]+)", text)
    if m:
        g.append(("Страх/жадібність · акції", float(m.group(1)), 0, 100, m.group(2).strip()))
    m = re.search(r"VIX \(індекс страху S&P\): ([\d.]+) — ([^\n]+)", text)
    if m:
        g.append(("VIX · S&P 500", float(m.group(1)), 10, 40, m.group(2).strip()))
    return g


def card_png(rows, text: str, now_utc: datetime | None = None) -> bytes:
    import bot
    import card

    now_utc = now_utc or datetime.now(timezone.utc)
    berlin = now_utc.astimezone(BERLIN)
    markets = bot.open_markets(now_utc)
    status = "Відкриті: " + ", ".join(markets) if markets else "Біржі закриті · крипта 24/7"
    data = [(n, p, c, card.spark(n)) for n, p, c, _ in rows]
    return card.render(data, gauges_from(text), f"{berlin:%d.%m.%Y · %H:%M} Берлін", status)


def caption_from(text: str) -> str:
    """Підпис до картки: найбільший рух + ціни коротко, без емодзі."""
    lines = []
    for ln in text.split("\n"):
        if re.match(r"^(🟢|🔴|⚪) [^:]+: ", ln) or ln.startswith(("📈 Індикатори", "Крипта —")):
            continue
        if "Страх/жадібність" in ln or "VIX" in ln or "Домінація" in ln or "10Y" in ln or "Ставки" in ln or "Опціони" in ln:
            continue
        lines.append(ln)
    cap = strip_emoji(re.sub(r"\n{3,}", "\n\n", "\n".join(lines)))
    cap = cap.replace("Пульс ринку", "ПУЛЬС РИНКУ", 1)
    return (cap + "\n\nОгляди, прогнози й алерти — на сайті.")[:1024]


def panel_markup(markup: dict) -> dict:
    kb = [[{**b, "text": strip_emoji(b["text"])} for b in row] for row in markup["inline_keyboard"]]
    kb.append([{"text": "Оновити зараз", "callback_data": "refresh"}, app_button("Сайт")])
    return {"inline_keyboard": kb}


def is_panel(msg: dict) -> bool:
    cap = msg.get("caption") or msg.get("text") or ""
    return bool((msg.get("from") or {}).get("is_bot")) and (cap.startswith("ПУЛЬС РИНКУ") or "Пульс ринку" in cap[:20])


def update_panel_photo(chat_ids: list[str], text: str, markup: dict, rows) -> None:
    """Закріплена панель-картка. Редагує існуючу або створює нову і закріплює."""
    png = card_png(rows, text)
    cap = caption_from(text)
    kb = panel_markup(markup)
    for cid in chat_ids:
        pinned = tg("getChat", chat_id=cid).get("pinned_message") or {}
        ours = is_panel(pinned)
        if ours and pinned.get("photo"):
            try:
                tg("editMessageMedia", files={"card": ("pulse.png", png, "image/png")}, chat_id=cid,
                   message_id=pinned["message_id"],
                   media={"type": "photo", "media": "attach://card", "caption": cap}, reply_markup=kb)
                print("Панель-картку оновлено")
                continue
            except RuntimeError as e:
                if "not modified" in str(e):
                    continue
                log(f"[panel] не вдалося відредагувати: {e}")
        msg = tg("sendPhoto", files={"photo": ("pulse.png", png, "image/png")}, chat_id=cid, caption=cap,
                 reply_markup=kb, disable_notification=True)
        tg("pinChatMessage", chat_id=cid, message_id=msg["message_id"], disable_notification=True)
        if ours:
            for m in ("unpinChatMessage", "deleteMessage"):
                try:
                    tg(m, chat_id=cid, message_id=pinned["message_id"])
                except Exception as e:  # noqa: BLE001
                    log(f"[panel] {m}: {e}")
        print("Панель-картку створено і закріплено")


# ---------------------------------------------------------------- профіль бота
COMMANDS = [
    ("prices", "Картка з твоїм списком"),
    ("list", "Мій список активів"),
    ("add", "Додати актив: /add NVDA"),
    ("alert", "Алерт: /alert BTC < 50000"),
    ("alerts", "Мої алерти"),
    ("portfolio", "Мій портфель"),
    ("hold", "Портфель: /hold BTC 0.05 60000"),
    ("why", "Чому рухається: /why NVDA"),
    ("events", "Події тижня і реакція твоїх активів"),
    ("risk", "Перевірка ризику портфеля"),
    ("regime", "Що з чим рухається разом"),
    ("weekly", "Підсумок тижня"),
    ("news", "Прогнози на термінові новини вкл/викл"),
    ("digest", "Ранкове зведення вкл/викл"),
    ("moves", "Сповіщення про різкі рухи вкл/викл"),
    ("site", "Огляди, прогнози, календар"),
    ("lang", "Мова / Language"),
    ("help", "Що вміє бот"),
]
COMMANDS_EN = [
    ("prices", "Card with your list"),
    ("list", "My watchlist"),
    ("add", "Add asset: /add NVDA"),
    ("alert", "Alert: /alert BTC < 50000"),
    ("alerts", "My alerts"),
    ("portfolio", "My portfolio"),
    ("hold", "Portfolio: /hold BTC 0.05 60000"),
    ("why", "Why it's moving: /why NVDA"),
    ("events", "This week's events and your assets' reaction"),
    ("risk", "Portfolio risk check"),
    ("regime", "What moves together now"),
    ("weekly", "Weekly recap"),
    ("news", "Breaking-news forecasts on/off"),
    ("digest", "Morning briefing on/off"),
    ("moves", "Sharp-move alerts on/off"),
    ("site", "Reviews, forecasts, calendar"),
    ("lang", "Language / Мова"),
    ("help", "What the bot can do"),
]
DESCRIPTION = (
    "MARKET PULSE — ринок простою мовою. Пояснюю, чому рухаються ціни, і чесно показую свою точність: "
    "кожен прогноз записується в публічний журнал разом із помилками.\n\n"
    "У боті: картка з цінами, свій список, алерти, портфель, пояснення різких рухів, реакція активів на події, "
    "перевірка ризику, ранкове зведення. Можна просто написати питання.\n\n"
    "На сайті: огляди перед сесіями, прогнози і їхня точність, ШІ-акції, календар подій, індекси страху.\n\n"
    "Не фінпорада."
)
SHORT = "Чому рухається ринок, як твої активи реагують на події, і чесна перевірена статистика прогнозів."
DESCRIPTION_EN = (
    "MARKET PULSE — the market in plain words. I explain why prices move and honestly show my accuracy: "
    "every forecast goes into a public log, misses included.\n\n"
    "In the bot: price card, watchlist, alerts, portfolio, explanations of sharp moves, how assets react to events, "
    "risk check, morning briefing. You can just type a question.\n\n"
    "On the site: pre-session reviews, forecasts and their accuracy, AI stocks, event calendar, fear indexes.\n\n"
    "Not financial advice."
)
SHORT_EN = "Why markets move, how your assets react to events, and an honest, verifiable forecast track record."


def setup_profile(force: bool = False):
    import extras

    state = extras.load_state()
    if not force and state.get("profile_v") == PROFILE_V:
        return
    tg("setMyCommands", commands=[{"command": c, "description": d} for c, d in COMMANDS])
    tg("setMyCommands", commands=[{"command": c, "description": d} for c, d in COMMANDS_EN], language_code="en")
    tg("setMyDescription", description=DESCRIPTION)
    tg("setMyDescription", description=DESCRIPTION_EN, language_code="en")
    tg("setMyShortDescription", short_description=SHORT)
    tg("setMyShortDescription", short_description=SHORT_EN, language_code="en")
    tg("setChatMenuButton", menu_button={"type": "web_app", "text": "Сайт", "web_app": {"url": APP_URL}})
    state = extras.load_state()
    state["profile_v"] = PROFILE_V
    extras.save_state(state)
    print("Профіль бота оновлено (опис, команди, кнопка меню)")
