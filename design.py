"""Оформлення: HTML-повідомлення зі згортальними блоками, закріплена панель-картинка,
профіль бота (опис, меню команд, кнопка Mini App) і збереження останніх оглядів для Mini App.
"""

import html
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests

APP_URL = "https://hope154.github.io/market-pulse-bot/"
BERLIN = ZoneInfo("Europe/Berlin")
PROFILE_V = 1

# рядки, з яких починається новий розділ повідомлення
SECTION = re.compile(r"^\s*(🧭|📰|💬|👀|📅|📈|🎯|🔸|🔹|💡|🤔|🤖|⏰|📌)")
DISCLAIMER = re.compile(r"^\s*Не фінпорада")

# які розділи видно одразу, решта — у згортальному блоці «натисни, щоб розгорнути»
VISIBLE = {
    "report": ("🧭", "📰"),
    "forecast": ("🎯", "🤔"),
    "ai": ("🤖", "🤔"),
}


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


# ---------------------------------------------------------------- HTML-оформлення
def _bold_head(line: str) -> str:
    """Виділяє заголовок розділу жирним (line уже екранований)."""
    m = re.match(r"^(\s*\S+\s+)(.{1,45}?:)(.*)$", line)
    if m and not line.lstrip().startswith(("🔸", "🔹")):
        return f"{m.group(1)}<b>{m.group(2)}</b>{m.group(3)}"
    m = re.match(r"^(\s*(?:🔸|🔹)\s*)(.+?)(\s+\$.*|\s+—.*)?$", line)
    if m:
        return f"{m.group(1)}<b>{m.group(2)}</b>{m.group(3) or ''}"
    if len(line) <= 60:
        return f"<b>{line}</b>"
    return line


def summary_line(kind: str, text: str) -> str:
    """Коротке резюме, яке видно навіть у згорнутому вигляді."""
    if kind == "forecast":
        items = re.findall(r"🔸\s*(.+?)\s+\$[^\n]*?сценарій:\s*([↑↓↔])", text)
        if items:
            return "Коротко: " + " · ".join(f"{n.strip()} {a}" for n, a in items)
    if kind == "ai":
        items = re.findall(r"🔹\s*([A-Z]{1,5})\b", text)
        if items:
            return "Акції: " + ", ".join(dict.fromkeys(items))
    return ""


def to_html(text: str, kind: str = "report", title: str = "") -> str:
    lines = text.strip().split("\n")
    head, sections, footer = [], [], []
    for ln in lines:
        if DISCLAIMER.match(ln):
            footer.append(ln.strip())
        elif SECTION.match(ln):
            sections.append([ln])
        elif sections:
            sections[-1].append(ln)
        else:
            head.append(ln)

    visible = VISIBLE.get(kind, ())
    out, hidden = [], []

    def flush():
        if hidden:
            body = (hidden[0] + "\n" + "\n\n".join(hidden[1:])).strip("\n")
            out.append(f"<blockquote expandable>{body}</blockquote>")
            hidden.clear()

    head = [h for h in head if h.strip()]
    if title:
        out.append(f"<b>{html.escape(title)}</b>")
    for i, h in enumerate(head):
        e = html.escape(h)
        out.append(f"<b>{e}</b>" if i == 0 and not title else f"<i>{e}</i>" if "🕒" in h else e)
    summ = summary_line(kind, text)
    first = True
    for sec in sections:
        esc = [html.escape(x) for x in sec]
        esc[0] = _bold_head(esc[0])
        block = "\n".join(esc).strip("\n")
        is_visible = sec[0].lstrip().startswith(visible) if visible else True
        if is_visible:
            flush()
            out.append(("\n" if out else "") + block)
            if first and summ:
                out.append(f"<b>{html.escape(summ)}</b>")
        else:
            if not hidden:
                hidden.append("<b>▸ Детальніше</b>")
            hidden.append(block)
        first = False
    flush()
    if footer:
        out.append(f"\n<i>{html.escape(footer[0])}</i>")
    return "\n".join(out).replace("\n\n\n", "\n\n")


def remember(kind: str, text: str):
    """Зберігає останній огляд/прогноз у state.json — для Mini App і команд."""
    import extras

    state = extras.load_state()
    latest = state.setdefault("latest", {})
    latest[kind] = {"text": text, "ts": int(time.time())}
    extras.save_state(state)


def send_html(text: str, chat_ids: list[str], kind: str = "report", buttons=None, title: str = ""):
    """Надсилає повідомлення з HTML-оформленням і згортальними блоками.
    Якщо Telegram не прийняв HTML — надсилає простим текстом (старий спосіб)."""
    import bot

    try:
        remember(kind, text)
    except Exception as e:  # noqa: BLE001
        log(f"[design] remember: {e}")
    body = to_html(text, kind, title)
    markup = {"inline_keyboard": buttons} if buttons else None
    for cid in chat_ids:
        try:
            if len(body) > 4000:
                raise RuntimeError("задовге для одного повідомлення")
            params = {"chat_id": cid, "text": body, "parse_mode": "HTML", "disable_web_page_preview": True}
            if markup:
                params["reply_markup"] = markup
            tg("sendMessage", **params)
        except Exception as e:  # noqa: BLE001
            log(f"[design] HTML не пройшов ({e}) — надсилаю простим текстом")
            bot.send(((title + "\n\n") if title else "") + text, [cid])


def app_button(text: str = "📱 Відкрити додаток"):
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
    status = "🟢 Відкриті: " + ", ".join(markets) if markets else "🌙 Біржі закриті · крипта 24/7"
    data = [(n, p, c, card.spark(n)) for n, p, c, _ in rows]
    return card.render(data, gauges_from(text), f"{berlin:%d.%m.%Y · %H:%M} Берлін", status)


def caption_from(text: str) -> str:
    """Підпис до картинки: без рядків з цінами (вони на картинці), до 1024 символів."""
    keep = [ln for ln in text.split("\n") if not re.match(r"^(🟢|🔴|⚪) [^:]+: ", ln)]
    cap = re.sub(r"\n{3,}", "\n\n", "\n".join(keep)).strip()
    while len(cap) > 1000 and "\n" in cap:
        lines = cap.split("\n")
        # прибираємо найдовший рядок індикаторів, поки не влізе
        idx = max(range(1, len(lines) - 1), key=lambda i: len(lines[i]))
        lines.pop(idx)
        cap = "\n".join(lines)
    return cap[:1024]


def panel_markup(markup: dict) -> dict:
    kb = [row[:] for row in markup["inline_keyboard"]]
    kb.append([{"text": "🔄 Оновити зараз", "callback_data": "refresh"}, app_button("📱 Додаток")])
    return {"inline_keyboard": kb}


def update_panel_photo(chat_ids: list[str], text: str, markup: dict, rows) -> None:
    """Закріплена панель як картинка. Редагує існуючу або створює нову і закріплює."""
    import bot

    png = card_png(rows, text)
    cap = caption_from(text)
    kb = panel_markup(markup)
    for cid in chat_ids:
        pinned = tg("getChat", chat_id=cid).get("pinned_message") or {}
        ours = (pinned.get("from") or {}).get("is_bot") and (
            (pinned.get("caption") or pinned.get("text") or "").startswith(bot.PANEL_MARK))
        if ours and pinned.get("photo"):
            try:
                tg("editMessageMedia", files={"card": ("pulse.png", png, "image/png")}, chat_id=cid,
                   message_id=pinned["message_id"],
                   media={"type": "photo", "media": "attach://card", "caption": cap}, reply_markup=kb)
                print("Панель-картинку оновлено")
                continue
            except RuntimeError as e:
                if "not modified" in str(e):
                    continue
                log(f"[panel] не вдалося відредагувати: {e}")
        msg = tg("sendPhoto", files={"photo": ("pulse.png", png, "image/png")}, chat_id=cid, caption=cap,
                 reply_markup=kb, disable_notification=True)
        tg("pinChatMessage", chat_id=cid, message_id=msg["message_id"], disable_notification=True)
        if ours:  # стара текстова панель — прибрати
            for m in ("unpinChatMessage", "deleteMessage"):
                try:
                    tg(m, chat_id=cid, message_id=pinned["message_id"])
                except Exception as e:  # noqa: BLE001
                    log(f"[panel] {m}: {e}")
        print("Панель-картинку створено і закріплено")


# ---------------------------------------------------------------- профіль бота
COMMANDS = [
    ("prices", "📊 Ціни зараз (картка)"),
    ("fear", "😱 Індекси страху та індикатори"),
    ("report", "📰 Останній огляд ринку"),
    ("forecast", "🎯 Останній прогноз по активах"),
    ("ai", "🤖 ШІ-акції в фокусі"),
    ("app", "📱 Відкрити додаток"),
    ("help", "❓ Що вміє бот"),
]

DESCRIPTION = (
    "📊 Market Pulse — пульс ринку в Telegram.\n\n"
    "• Огляд перед кожною сесією: Азія, Європа, США\n"
    "• Прогнози по BTC, ETH, SOL, XRP, S&P 500, Nasdaq, золоту й нафті\n"
    "• ШІ-акції: NVDA, MSFT, AMD та інші\n"
    "• Індекси страху, VIX, ставки на ФРС\n"
    "• Алерти про різкі рухи й важливі новини\n\n"
    "Не фінпорада."
)
SHORT = "Огляди ринку, прогнози, індекси страху й алерти: крипта, акції США, макро."


def setup_profile(force: bool = False):
    import extras

    state = extras.load_state()
    if not force and state.get("profile_v") == PROFILE_V:
        return
    tg("setMyCommands", commands=[{"command": c, "description": d} for c, d in COMMANDS])
    tg("setMyDescription", description=DESCRIPTION)
    tg("setMyShortDescription", short_description=SHORT)
    tg("setChatMenuButton", menu_button={"type": "web_app", "text": "📱 Пульс", "web_app": {"url": APP_URL}})
    state = extras.load_state()
    state["profile_v"] = PROFILE_V
    extras.save_state(state)
    print("Профіль бота оновлено (опис, команди, кнопка меню)")
