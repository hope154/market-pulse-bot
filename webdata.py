"""Збирає сайт для Mini App (GitHub Pages): webapp/ + data.json зі свіжими даними.

Запускається в кінці кожного тіку; workflow публікує папку _site на GitHub Pages.
"""

import json
import os
import shutil
import sys
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

OUT = "_site"


def indicators_from(text: str) -> list[str]:
    lines, on = [], False
    for ln in text.split("\n"):
        if ln.startswith("📈 Індикатори"):
            on = True
            continue
        if on:
            if not ln.strip():
                break
            lines.append(ln)
    return lines


def build(text: str, rows, now_utc: datetime | None = None):
    import bot
    import card
    import extras

    now_utc = now_utc or datetime.now(timezone.utc)
    berlin = now_utc.astimezone(ZoneInfo("Europe/Berlin"))
    markets = bot.open_markets(now_utc)
    state = extras.load_state()
    data = {
        "updated": int(time.time()),
        "updated_str": f"{berlin:%d.%m.%Y %H:%M}",
        "markets": markets,
        "assets": [
            {"name": n, "price": p, "chg": round(c, 3), "url": u, "spark": [round(x, 6) for x in card.spark(n)]}
            for n, p, c, u in rows
        ],
        "indicators": indicators_from(text),
        "latest": state.get("latest", {}),
    }
    if os.path.exists(OUT):
        shutil.rmtree(OUT)
    shutil.copytree("webapp", OUT)
    with open(os.path.join(OUT, "data.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    print(f"Сайт зібрано: {len(rows)} активів, {len(data['indicators'])} індикаторів, огляди: {list(data['latest'])}")


if __name__ == "__main__":  # окремий запуск: python webdata.py
    import bot

    t, _ = bot.build_panel(datetime.now(timezone.utc))
    try:
        build(t, list(bot.LAST_ROWS))
    except Exception as e:  # noqa: BLE001
        print(f"[site] {e}", file=sys.stderr)
        raise
