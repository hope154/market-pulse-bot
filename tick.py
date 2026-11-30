"""Диспетчер: запускається щогодини о :30 за Берліном (cron-job.org → GitHub Actions).

Кожен запуск сам вирішує, що робити:
- алерти (різкий рух цін, термінові новини, нагадування про події) — щоразу;
- огляд ринку — якщо зараз час перед сесією Азії/Європи/США (не більше одного разу на сесію);
- панель з цінами — у будні кожні 3 год, у вихідні кожні 4 год (і після кожного огляду).
"""

import os
import sys
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import bot
import extras


def main():
    now = datetime.now(timezone.utc)
    berlin = now.astimezone(ZoneInfo("Europe/Berlin"))
    print(f"Тік: {berlin:%a %d.%m %H:%M} (Берлін)")
    failed = []

    # 1) алерти — щоразу (extras сам читає і зберігає state.json)
    try:
        extras.main()
    except Exception as e:  # noqa: BLE001
        failed.append(f"алерти: {e}")

    # 2) огляд перед сесією
    state = extras.load_state()
    session = (os.environ.get("FORCE_SESSION") or "").strip().lower() or bot.detect_session(now)
    reported = False
    if session:
        key = f"{berlin:%Y-%m-%d}-{session}"
        if os.environ.get("FORCE_SESSION") or state.get("last_report") != key:
            state["last_report"] = key
            extras.save_state(state)
            try:
                os.environ["SESSION"] = session
                bot.main()  # огляд + оновлення панелі
                reported = True
            except Exception as e:  # noqa: BLE001
                failed.append(f"огляд {session}: {e}")
        else:
            print(f"Огляд {key} уже надіслано — пропускаю")

    # 3) панель
    every = 3 if berlin.weekday() < 5 else 4
    if not reported and berlin.hour % every == 0:
        try:
            bot.update_panel(bot.resolve_chat_ids())
        except Exception as e:  # noqa: BLE001
            failed.append(f"панель: {e}")

    if failed:
        print("Помилки:\n" + "\n".join(failed), file=sys.stderr)
        sys.exit(1)
    print("Готово ✅")


if __name__ == "__main__":
    main()
