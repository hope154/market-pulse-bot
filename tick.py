"""Диспетчер: запускається щогодини о :30 за Берліном (cron-job.org → GitHub Actions).

Кожен запуск сам вирішує, що робити:
- алерти (різкий рух цін, термінові новини, нагадування про події) — щоразу;
- огляд ринку — якщо зараз час перед сесією Азії/Європи/США (не більше одного разу на сесію);
  після огляду — «🎯 Прогноз» по активах бота, а перед США ще й «🤖 ШІ-акції в фокусі» (stocks.py);
- панель-картка з цінами — щогодини + коротка відповідь на неї зі сповіщенням («бот працює»);
- дані для Mini App (data.json) — щогодини, публікуються на GitHub Pages.
"""

import os
import re
import sys
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import bot
import design
import extras
import stocks
import webdata


def heartbeat(chat_ids: list[str], berlin: datetime, text: str, markup: dict):
    """Щогодини: коротка відповідь на закріплену панель (зі сповіщенням).
    Попередня така відповідь видаляється, щоб чат не засмічувався."""
    buttons = [b["text"] for row in markup["inline_keyboard"] for b in row]
    pick = [b for b in buttons if any(k in b for k in ("BTC", "ETH", "S&P 500", "Nasdaq"))]
    fng = re.search(r"Страх/жадібність, крипта: (\d+)/100 — ([^\n(]+)", text)
    vix = re.search(r"VIX \(індекс страху S&P\): ([\d.]+)", text)
    lines = [f"Оновлено {berlin:%H:%M} — бот працює", " · ".join(design.strip_emoji(p) for p in pick)]
    extra = []
    if fng:
        extra.append(f"Страх крипта {fng.group(1)} ({fng.group(2).strip()})")
    if vix:
        extra.append(f"VIX {vix.group(1)}")
    if extra:
        lines.append(" · ".join(extra))
    msg = "\n".join(lines)

    state = extras.load_state()
    hb = state.setdefault("heartbeat", {})
    for cid in chat_ids:
        pinned = bot.tg("getChat", chat_id=cid).get("pinned_message") or {}
        params = {"chat_id": cid, "text": msg, "disable_web_page_preview": True}
        if pinned.get("message_id"):
            params["reply_parameters"] = {"message_id": pinned["message_id"], "allow_sending_without_reply": True}
        sent = bot.tg("sendMessage", **params)
        old = hb.get(cid)
        if old:
            try:
                bot.tg("deleteMessage", chat_id=cid, message_id=old)
            except Exception as e:  # noqa: BLE001
                print(f"[heartbeat] не вдалося видалити старе: {e}", file=sys.stderr)
        hb[cid] = sent["message_id"]
    extras.save_state(state)
    print("Heartbeat надіслано")


def main():
    now = datetime.now(timezone.utc)
    berlin = now.astimezone(ZoneInfo("Europe/Berlin"))
    print(f"Тік: {berlin:%a %d.%m %H:%M} (Берлін)")
    failed = []

    try:  # опис бота, меню команд, кнопка Mini App — один раз після змін
        design.setup_profile()
    except Exception as e:  # noqa: BLE001
        print(f"[profile] {e}", file=sys.stderr)

    # 1) алерти — щоразу (extras сам читає і зберігає state.json)
    try:
        extras.main()
    except Exception as e:  # noqa: BLE001
        failed.append(f"алерти: {e}")

    # 2) огляд перед сесією
    state = extras.load_state()
    session = (os.environ.get("FORCE_SESSION") or "").strip().lower() or bot.detect_session(now)
    reported = False
    if session == "stocks":  # ручний запуск лише прогнозів (активи + ШІ-акції)
        for name, fn in (("прогноз", lambda ids: stocks.run_assets(ids, "")), ("ШІ-акції", stocks.run)):
            try:
                fn(bot.resolve_chat_ids())
            except Exception as e:  # noqa: BLE001
                failed.append(f"{name}: {e}")
        session = None
    if session:
        key = f"{berlin:%Y-%m-%d}-{session}"
        if os.environ.get("FORCE_SESSION") or state.get("last_report") != key:
            state["last_report"] = key
            extras.save_state(state)
            try:
                os.environ["SESSION"] = session
                bot.main()  # огляд + оновлення панелі
                reported = True
                try:  # після кожного огляду — прогноз по активах бота
                    stocks.run_assets(bot.resolve_chat_ids(), session)
                except Exception as e:  # noqa: BLE001
                    failed.append(f"прогноз: {e}")
                if session == "us":  # перед США — ще й ШІ-акції
                    try:
                        stocks.run(bot.resolve_chat_ids())
                    except Exception as e:  # noqa: BLE001
                        failed.append(f"ШІ-акції: {e}")
            except Exception as e:  # noqa: BLE001
                failed.append(f"огляд {session}: {e}")
        else:
            print(f"Огляд {key} уже надіслано — пропускаю")

    # 3) панель — щогодини + коротка відповідь на неї зі сповіщенням («бот працює»)
    try:
        text, markup = bot.build_panel(now)
        cached = (text, markup)
        bot.build_panel = lambda _now: cached  # щоб не тягнути ціни вдруге
        chat_ids = bot.resolve_chat_ids()
        if not reported:
            bot.update_panel(chat_ids)
        heartbeat(chat_ids, berlin, text, markup)
    except Exception as e:  # noqa: BLE001
        failed.append(f"панель: {e}")

    # 4) дані для Mini App (публікуються на GitHub Pages)
    try:
        webdata.build(text, list(bot.LAST_ROWS), now)
    except Exception as e:  # noqa: BLE001
        print(f"[site] {e}", file=sys.stderr)

    if failed:
        print("Помилки:\n" + "\n".join(failed), file=sys.stderr)
        sys.exit(1)
    print("Готово ✅")


if __name__ == "__main__":
    main()
