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
PROFILE_V = 3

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
def remember(kind: str, text: str):
    """Зберігає останній огляд/прогноз у state.json — його показує сайт."""
    import extras

    state = extras.load_state()
    state.setdefault("latest", {})[kind] = {"text": strip_emoji(text), "ts": int(time.time())}
    extras.save_state(state)


def send_html(text: str, chat_ids: list[str], kind: str = "report", buttons=None, title: str = ""):
    """Раніше надсилало огляд у Telegram; тепер огляди живуть лише на сайті."""
    try:
        remember(kind, text)
        print(f"Збережено для сайту: {kind}")
    except Exception as e:  # noqa: BLE001
        log(f"[design] remember: {e}")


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
    ("prices", "Ціни зараз"),
    ("site", "Огляди, прогнози, алерти"),
]
DESCRIPTION = (
    "MARKET PULSE — ціни ринку щогодини.\n\n"
    "У боті: закріплена картка з цінами BTC, ETH, SOL, XRP, S&P 500, Nasdaq, золота й нафти "
    "та щогодинне оновлення.\n\n"
    "На сайті: огляди перед сесіями, прогнози, ШІ-акції, індекси страху й алерти.\n\n"
    "Не фінпорада."
)
SHORT = "Ціни ринку щогодини. Огляди, прогнози й алерти — на сайті."


def setup_profile(force: bool = False):
    import extras

    state = extras.load_state()
    if not force and state.get("profile_v") == PROFILE_V:
        return
    tg("setMyCommands", commands=[{"command": c, "description": d} for c, d in COMMANDS])
    tg("setMyDescription", description=DESCRIPTION)
    tg("setMyShortDescription", short_description=SHORT)
    tg("setChatMenuButton", menu_button={"type": "web_app", "text": "Сайт", "web_app": {"url": APP_URL}})
    state = extras.load_state()
    state["profile_v"] = PROFILE_V
    extras.save_state(state)
    print("Профіль бота оновлено (опис, команди, кнопка меню)")
