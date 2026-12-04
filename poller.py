"""Відповідає на команди й кнопки за кілька секунд (long polling).

Запускається паралельно з кожним щогодинним тіком і працює ~58 хв;
наступний запуск автоматично його змінює. Логи не містять chat id чи імен.
"""

import html
import os
import sys
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests

import bot
import design
import extras
import webdata

RUN_SECONDS = int(os.environ.get("POLL_SECONDS", "3540"))
DATA_URL = design.APP_URL + "data.json"
BERLIN = ZoneInfo("Europe/Berlin")
tg = design.tg

_cache: dict = {}


def cached(key, ttl, fn):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    val = fn()
    _cache[key] = (time.time(), val)
    return val


def panel():
    def f():
        text, markup = bot.build_panel(datetime.now(timezone.utc))
        return text, markup, list(bot.LAST_ROWS)
    return cached("panel", 90, f)


def card():
    text, _, rows = panel()
    return cached("png", 90, lambda: design.card_png(rows, text))


def site_data():
    return cached("data", 120, lambda: requests.get(DATA_URL, params={"t": int(time.time())}, timeout=15).json())


# ---------------------------------------------------------------- клавіатури
MENU = {"inline_keyboard": [
    [{"text": "📊 Ціни", "callback_data": "prices"}, {"text": "😱 Страх", "callback_data": "fear"}],
    [{"text": "📰 Огляд", "callback_data": "report"}, {"text": "🎯 Прогноз", "callback_data": "forecast"}],
    [{"text": "🤖 ШІ-акції", "callback_data": "ai"}, design.app_button("📱 Додаток")],
]}

CATS = {
    "crypto": ("🪙 Крипта", ("BTC", "ETH", "SOL", "XRP"), ("крипта", "BTC", "Домінація")),
    "stocks": ("📈 Акції США", ("S&P 500", "Nasdaq-100"), ("акції", "VIX", "ФРС")),
    "macro": ("🌍 Макро", ("Золото", "Нафта"), ("10Y", "DXY", "ФРС")),
}


def card_kb(active: str | None = None):
    row = [{"text": ("• " if k == active else "") + v[0], "callback_data": "cat:" + k} for k, v in CATS.items()]
    return {"inline_keyboard": [row, [{"text": "🔄 Оновити", "callback_data": "card:refresh"},
                                      design.app_button("📱 Додаток")]]}


def card_caption(key: str | None = None) -> str:
    text, _, rows = panel()
    now = datetime.now(BERLIN)
    if not key:
        return f"<b>📊 Пульс ринку</b> · {now:%d.%m %H:%M} (Берлін)\nОбери розділ 👇"
    title, names, words = CATS[key]
    lines = [f"<b>{title}</b> · {now:%H:%M}"]
    for n, p, c, _ in rows:
        if n in names:
            icon = "🟢" if c >= 0.05 else "🔴" if c <= -0.05 else "⚪"
            usd = "$" if bot.src_is_usd(n) else ""
            lines.append(f"{icon} <b>{html.escape(n)}</b>: {usd}{bot.fmt_price(p)}  <code>{c:+.2f}%</code>")
    extra = [html.escape(l) for l in webdata.indicators_from(text) if any(w in l for w in words)]
    if extra:
        lines += ["", *extra]
    return "\n".join(lines)[:1024]


# ---------------------------------------------------------------- відповіді
def send(cid, text, markup=None):
    p = {"chat_id": cid, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if markup:
        p["reply_markup"] = markup
    return tg("sendMessage", **p)


def do_start(cid):
    send(cid, "<b>📊 Market Pulse</b>\n\n"
              "Я надсилаю огляд ринку перед кожною сесією (Азія, Європа, США), прогнози по активах, "
              "ШІ-акції, індекси страху й алерти про різкі рухи.\n\n"
              "<b>Команди</b>\n"
              "/prices — картка з цінами\n/fear — індекси страху й індикатори\n"
              "/report — останній огляд\n/forecast — останній прогноз\n/ai — ШІ-акції\n/app — додаток\n\n"
              "<i>Не фінпорада.</i>", MENU)


def do_prices(cid):
    tg("sendChatAction", chat_id=cid, action="upload_photo")
    tg("sendPhoto", files={"photo": ("pulse.png", card(), "image/png")}, chat_id=cid,
       caption=card_caption(), parse_mode="HTML", reply_markup=card_kb())


def do_fear(cid):
    lines = cached("fear", 300, extras.indicator_lines)
    body = "\n".join(html.escape(l) for l in lines) or "Дані тимчасово недоступні."
    send(cid, f"<b>😱 Настрій ринку</b> · {datetime.now(BERLIN):%H:%M}\n\n{body}",
         {"inline_keyboard": [[{"text": "📊 Ціни", "callback_data": "prices"}, design.app_button("📱 Додаток")]]})


TITLES = {"report": "📰 Огляд", "forecast": "🎯 Прогноз", "ai": "🤖 ШІ-акції"}


def do_latest(cid, kind):
    try:
        item = (site_data().get("latest") or {}).get(kind)
    except Exception as e:  # noqa: BLE001
        design.log(f"[poller] data.json: {e}")
        item = None
    if not item:
        send(cid, f"{TITLES[kind]}: ще немає збереженого. Наступний прийде перед найближчою сесією "
                  "(Азія ~01:00, Європа ~08:30, США ~14:30 за Берліном).", MENU)
        return
    when = datetime.fromtimestamp(item["ts"], BERLIN)
    body = design.to_html(item["text"], kind)
    body += f"\n\n<i>🕒 Надіслано {when:%d.%m %H:%M} (Берлін)</i>"
    send(cid, body[:4096], {"inline_keyboard": [[design.app_button("📱 Детальніше в додатку")]]})


def do_app(cid):
    send(cid, "📱 <b>Market Pulse</b> — графіки, індикатори й останні огляди в одному місці.",
         {"inline_keyboard": [[design.app_button("📱 Відкрити додаток")]]})


COMMANDS = {
    "start": do_start, "help": do_start, "menu": do_start, "prices": do_prices, "price": do_prices,
    "fear": do_fear, "app": do_app,
    "report": lambda c: do_latest(c, "report"), "forecast": lambda c: do_latest(c, "forecast"),
    "ai": lambda c: do_latest(c, "ai"),
}


def on_message(msg):
    cid = msg["chat"]["id"]
    text = (msg.get("text") or "").strip()
    if not text.startswith("/"):
        send(cid, "Обери, що показати 👇", MENU)
        return
    cmd = text[1:].split()[0].split("@")[0].lower()
    COMMANDS.get(cmd, do_start)(cid)


def on_callback(cq):
    data = cq.get("data") or ""
    msg = cq.get("message") or {}
    cid = msg.get("chat", {}).get("id")
    mid = msg.get("message_id")
    try:
        tg("answerCallbackQuery", callback_query_id=cq["id"],
           text="Оновлюю…" if "refresh" in data else "")
    except Exception:  # noqa: BLE001
        pass
    if cid is None:
        return
    if data == "refresh":  # кнопка на закріпленій панелі
        _cache.clear()
        bot.update_panel([str(cid)])
    elif data.startswith("cat:"):
        tg("editMessageCaption", chat_id=cid, message_id=mid, caption=card_caption(data[4:]),
           parse_mode="HTML", reply_markup=card_kb(data[4:]))
    elif data == "card:refresh":
        _cache.clear()
        tg("editMessageMedia", files={"card": ("pulse.png", card(), "image/png")}, chat_id=cid, message_id=mid,
           media={"type": "photo", "media": "attach://card", "caption": card_caption(), "parse_mode": "HTML"},
           reply_markup=card_kb())
    elif data in COMMANDS:
        COMMANDS[data](cid)


def main():
    deadline = time.time() + RUN_SECONDS
    offset, handled = None, 0
    print(f"Поллер запущено на {RUN_SECONDS // 60} хв")
    while time.time() < deadline:
        try:
            params = {"timeout": 50, "allowed_updates": ["message", "callback_query"]}
            if offset:
                params["offset"] = offset
            updates = tg("getUpdates", **params)
        except Exception as e:  # noqa: BLE001
            # «Conflict» — попередній поллер ще не зупинився
            design.log(f"[poller] getUpdates: {str(e)[:120]}")
            time.sleep(5)
            continue
        for u in updates:
            offset = u["update_id"] + 1
            try:
                if "message" in u:
                    on_message(u["message"])
                elif "callback_query" in u:
                    on_callback(u["callback_query"])
                handled += 1
            except Exception as e:  # noqa: BLE001
                design.log(f"[poller] помилка обробки: {str(e)[:200]}")
    if offset:  # підтвердити останні оброблені події, щоб наступний поллер їх не повторив
        try:
            tg("getUpdates", offset=offset, timeout=0)
        except Exception:  # noqa: BLE001
            pass
    print(f"Поллер завершив роботу, оброблено подій: {handled}")


if __name__ == "__main__":
    main()
