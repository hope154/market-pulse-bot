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
      try:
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
      except Exception as e:  # noqa: BLE001 — один недоступний акаунт не зупиняє інших
        print(f"[heartbeat] {cid}: {str(e)[:100]}", file=sys.stderr)
    extras.save_state(state)
    print("Heartbeat надіслано")


def restore_state():
    """Кеш GitHub Actions може зникнути — тоді беремо резервну копію стану з гілки data."""
    st = extras.load_state()
    if st.get("preds") or st.get("last_report"):
        return
    import userdata

    bak = userdata.load_state_backup()
    if bak:
        extras.save_state(bak)
        print(f"Стан відновлено з резервної копії: прогнозів {len(bak.get('preds', []))}")


def backup_state():
    """Зашифрована копія стану + публічний журнал прогнозів у гілці data (раз на запуск, лише якщо щось змінилось)."""
    import hashlib
    import json

    import accuracy
    import userdata

    st = extras.load_state()
    try:
        if userdata.save_state_backup(st):
            print("Резервну копію стану збережено")
        led = json.dumps(accuracy.ledger(st), ensure_ascii=False, indent=1)
        h = hashlib.sha256(led.encode()).hexdigest()
        if h != st.get("ledger_hash") and userdata.put_file(
                "ledger.json", led.encode(), "ledger: прогнози бота та їх результати"):
            st["ledger_hash"] = h
            extras.save_state(st)
            print("Публічний журнал прогнозів оновлено")
    except Exception as e:  # noqa: BLE001
        print(f"[backup] {e}", file=sys.stderr)


TRANSIENT = ("Connection aborted", "Connection reset", "ConnectionResetError", "RemoteDisconnected",
             "timed out", "Read timed out", "Max retries exceeded", "Bad Gateway", "Gateway Timeout",
             "Service Unavailable", "502", "503", "504", "Too Many Requests")


def is_transient(err: str) -> bool:
    return any(s in err for s in TRANSIENT)


def warn_credit():
    """Закінчився баланс Anthropic: одне зрозуміле повідомлення власнику на добу замість потоку «збоїв»."""
    import time

    st = extras.load_state()
    if time.time() - st.get("credit_note", 0) < 24 * 3600:
        return
    text = ("⚠️ Закінчився баланс Anthropic API.\n"
            "Ціни, графіки, деривативи й сайт працюють, але огляди, прогнози, аналіз новин і «Поясни простіше» "
            "на паузі, доки не поповниш баланс: console.anthropic.com → Billing.\n"
            "Після поповнення все запрацює саме з найближчого запуску.")
    try:
        bot.tg("sendMessage", chat_id=bot.resolve_chat_ids()[0], text=text, disable_web_page_preview=True)
        st["credit_note"] = time.time()
        extras.save_state(st)
    except Exception as e:  # noqa: BLE001
        print(f"[credit] {e}", file=sys.stderr)


def notify_owner(failed: list[str]):
    """Якщо щось зламалось — коротке повідомлення власнику (не частіше ніж раз на 6 год для тієї ж помилки)."""
    import time

    st = extras.load_state()
    note = st.get("fail_note") or {}
    if not failed:
        if st.pop("transient", None):
            extras.save_state(st)
        if note.get("sig"):
            st["fail_note"] = {}
            extras.save_state(st)
            try:
                bot.tg("sendMessage", chat_id=bot.resolve_chat_ids()[0], text="Бот знову працює без помилок.")
            except Exception:  # noqa: BLE001
                pass
        return
    sig = "|".join(sorted(f.split(":")[0] for f in failed))
    if all(is_transient(f) for f in failed) and st.get("transient") != sig:
        # разовий мережевий збій: не турбуємо, але якщо повториться наступного запуску — повідомимо
        st["transient"] = sig
        extras.save_state(st)
        open(".notified", "w").close()
        return
    st.pop("transient", None)
    if note.get("sig") == sig and time.time() - note.get("ts", 0) < 6 * 3600:
        open(".notified", "w").close()
        return
    try:
        text = "Збій у роботі бота:\n" + "\n".join("— " + design.strip_emoji(f)[:300] for f in failed)
        bot.tg("sendMessage", chat_id=bot.resolve_chat_ids()[0], text=text, disable_web_page_preview=True)
        st["fail_note"] = {"sig": sig, "ts": time.time()}
        extras.save_state(st)
        open(".notified", "w").close()  # щоб крок «Сповістити про збій» не дублював
    except Exception as e:  # noqa: BLE001
        print(f"[notify] {e}", file=sys.stderr)


def main():
    now = datetime.now(timezone.utc)
    berlin = now.astimezone(ZoneInfo("Europe/Berlin"))
    print(f"Тік: {berlin:%a %d.%m %H:%M} (Берлін)")
    failed = []
    restore_state()

    try:  # раз на добу: перевірка, що моделі Claude відповідають (і яка саме спрацювала)
        import ai
        st = extras.load_state()
        day = f"{berlin:%Y-%m-%d}"
        if st.get("ai_check") != day:
            for m in (ai.TOP, ai.SMART):
                txt, stop = ai.ask("Відповідай одним словом: OK", m, 20)
                print(f"[ai] перевірка {m}: {txt[:20]!r} ({stop})")
            st["ai_check"] = day
            extras.save_state(st)
    except Exception as e:  # noqa: BLE001
        print(f"[ai] перевірка: {str(e)[:150]}", file=sys.stderr)

    try:  # раз на добу: перевірка рівнів ліквідності на реальних даних (без ШІ)
        import levels
        st = extras.load_state()
        day = f"{berlin:%Y-%m-%d}"
        if st.get("lv_check") != day:
            for q in ("BTC", "NQ", "EURUSD"):
                r = levels.analyze(levels.resolve(q))
                up, dn = levels.targets(r)
                print(f"[levels] перевірка {q}: ціна {r['price']:.4g}, вгорі {[round(x[0], 4) for x in up]}, "
                      f"внизу {[round(x[0], 4) for x in dn]}, стіни {len(r['walls'].get('asks') or [])}/{len(r['walls'].get('bids') or [])}")
            st["lv_check"] = day
            extras.save_state(st)
    except Exception as e:  # noqa: BLE001
        print(f"[levels] перевірка: {str(e)[:200]}", file=sys.stderr)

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
    if session == "weekend":  # ручний запуск прогнозу вихідних
        state["last_report"] = f"{berlin:%Y-%m-%d}-weekend"
        extras.save_state(state)
        try:
            stocks.run_assets(bot.resolve_chat_ids(), "weekend")
        except Exception as e:  # noqa: BLE001
            failed.append(f"прогноз вихідних: {e}")
        session = None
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
    elif not os.environ.get("FORCE_SESSION") and berlin.weekday() >= 5 and (9, 15) <= (berlin.hour, berlin.minute) < (10, 25):
        # вихідні: біржі закриті, але крипта торгується — свіжий прогноз раз на день
        wkey = f"{berlin:%Y-%m-%d}-weekend"
        state = extras.load_state()
        if state.get("last_report") != wkey:
            state["last_report"] = wkey
            extras.save_state(state)
            try:
                stocks.run_assets(bot.resolve_chat_ids(), "weekend")
            except Exception as e:  # noqa: BLE001
                failed.append(f"прогноз вихідних: {e}")

    # 3) панель — щогодини + коротка відповідь на неї зі сповіщенням («бот працює»)
    try:
        text, markup = bot.build_panel(now)
        cached = (text, markup)
        bot.build_panel = lambda _now: cached  # щоб не тягнути ціни вдруге
        chat_ids = bot.resolve_chat_ids()
        try:  # інші акаунти, які ввімкнули панель (/panel або кнопка «Оновити зараз»)
            import userdata
            users = userdata.Store().load().data
            chat_ids += [c for c, u in users.items() if u.get("panel") and not u.get("off") and c not in chat_ids]
        except Exception as e:  # noqa: BLE001
            print(f"[panel] список акаунтів: {e}", file=sys.stderr)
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
        failed.append(f"сайт: {e}")

    backup_state()
    credit = [f for f in failed if extras.is_credit_error(f)]
    if credit or extras.CREDIT_LOW:
        warn_credit()
        failed = [f for f in failed if not extras.is_credit_error(f)]
        if failed:
            notify_owner(failed)
        else:
            open(".notified", "w").close()
    else:
        notify_owner(failed)
    if failed and all(is_transient(f) for f in failed):
        print("Разовий мережевий збій (не критично):\n" + "\n".join(failed), file=sys.stderr)
        failed = []
    if failed:
        print("Помилки:\n" + "\n".join(failed), file=sys.stderr)
        sys.exit(1)
    print("Готово ✅")


if __name__ == "__main__":
    main()
