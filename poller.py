"""Відповідає на команди й кнопки за кілька секунд (long polling).

У боті лише ціни: /prices — картка, «Оновити» — свіжа картка, решта — кнопка на сайт.
Запускається паралельно з кожним щогодинним тіком і працює ~58 хв; наступний запуск його змінює.
Логи не містять chat id чи імен.
"""

import os
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import bot
import design

RUN_SECONDS = int(os.environ.get("POLL_SECONDS", "3540"))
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


def card_kb():
    return {"inline_keyboard": [[{"text": "Оновити", "callback_data": "card:refresh"}, design.app_button("Сайт")]]}


def card_caption() -> str:
    text, _, _ = panel()
    return design.caption_from(text)


SITE_KB = {"inline_keyboard": [[design.app_button("Відкрити сайт")], [{"text": "Ціни", "callback_data": "prices"}]]}


def send(cid, text, markup=None):
    p = {"chat_id": cid, "text": text, "disable_web_page_preview": True}
    if markup:
        p["reply_markup"] = markup
    return tg("sendMessage", **p)


def do_start(cid):
    send(cid, "MARKET PULSE\n\n"
              "У боті — закріплена картка з цінами, яка оновлюється щогодини.\n"
              "Огляди перед сесіями, прогнози, ШІ-акції, індекси страху й алерти — на сайті.\n\n"
              "/prices — ціни зараз\n/site — відкрити сайт\n\nНе фінпорада.", SITE_KB)


def do_prices(cid):
    tg("sendChatAction", chat_id=cid, action="upload_photo")
    tg("sendPhoto", files={"photo": ("pulse.png", card(), "image/png")}, chat_id=cid,
       caption=card_caption(), reply_markup=card_kb())


def do_site(cid):
    send(cid, "Огляди, прогнози, ШІ-акції, індекси страху й алерти — на сайті.", SITE_KB)


COMMANDS = {"start": do_start, "help": do_start, "prices": do_prices, "price": do_prices, "site": do_site,
            "app": do_site, "report": do_site, "forecast": do_site, "ai": do_site, "fear": do_site}


def on_message(msg):
    cid = msg["chat"]["id"]
    text = (msg.get("text") or "").strip()
    if not text.startswith("/"):
        do_start(cid)
        return
    cmd = text[1:].split()[0].split("@")[0].lower()
    COMMANDS.get(cmd, do_start)(cid)


def on_callback(cq):
    data = cq.get("data") or ""
    msg = cq.get("message") or {}
    cid = msg.get("chat", {}).get("id")
    mid = msg.get("message_id")
    try:
        tg("answerCallbackQuery", callback_query_id=cq["id"], text="Оновлюю…" if "refresh" in data else "")
    except Exception:  # noqa: BLE001
        pass
    if cid is None:
        return
    if data == "refresh":  # кнопка на закріпленій панелі
        _cache.clear()
        bot.update_panel([str(cid)])
    elif data == "card:refresh" or data.startswith("cat:"):
        _cache.clear()
        tg("editMessageMedia", files={"card": ("pulse.png", card(), "image/png")}, chat_id=cid, message_id=mid,
           media={"type": "photo", "media": "attach://card", "caption": card_caption()}, reply_markup=card_kb())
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
    if offset:
        try:
            tg("getUpdates", offset=offset, timeout=0)
        except Exception:  # noqa: BLE001
            pass
    print(f"Поллер завершив роботу, оброблено подій: {handled}")


if __name__ == "__main__":
    main()
