"""Збирає сайт (GitHub Pages): webapp/ + data.json + хромований заголовок title.png.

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
    import design
    import extras

    now_utc = now_utc or datetime.now(timezone.utc)
    berlin = now_utc.astimezone(ZoneInfo("Europe/Berlin"))
    markets = bot.open_markets(now_utc)
    us_open = "США" in markets
    state = extras.load_state()
    data = {
        "updated": int(time.time()),
        "updated_str": f"{berlin:%d.%m.%Y %H:%M}",
        "markets": markets,
        "futures": not us_open,
        "assets": [
            {"name": n, "price": p, "chg": round(c, 3), "url": u, "spark": [round(x, 6) for x in card.spark(n)]}
            for n, p, c, u in rows
        ],
        "indicators": [design.strip_emoji(l) for l in indicators_from(text)],
        "latest": {k: {**v, "text": design.strip_emoji(v.get("text", ""))} for k, v in state.get("latest", {}).items()},
        "alerts": [{**a, "text": design.strip_emoji(a.get("text", ""))} for a in state.get("alerts", [])][:40],
    }
    if os.path.exists(OUT):
        shutil.rmtree(OUT)
    shutil.copytree("webapp", OUT)
    with open(os.path.join(OUT, "data.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    try:
        card.title_png(os.path.join(OUT, "title.png"))
    except Exception as e:  # noqa: BLE001
        print(f"[site] title: {e}", file=sys.stderr)
    print(f"Сайт зібрано: {len(rows)} активів, огляди: {list(data['latest'])}, алертів: {len(data['alerts'])}")


if __name__ == "__main__":  # окремий запуск: python webdata.py
    import bot

    t, _ = bot.build_panel(datetime.now(timezone.utc))
    build(t, list(bot.LAST_ROWS))
