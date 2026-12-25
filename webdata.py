"""Збирає сайт (GitHub Pages): webapp/ + data.json + хромований заголовок title.png.

data.json: ціни, індикатори, огляди/прогнози (укр + англ), алерти, календар подій тижня,
точність прогнозів. Запускається в кінці кожного тіку.
"""

import json
import os
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

OUT = "_site"
BERLIN = ZoneInfo("Europe/Berlin")

# чому подія важлива (ключ — англійська назва з ForexFactory)
WHY = {
    "CPI m/m": ("Головний показник інфляції. Вища за прогноз — ФРС довше тримає високі ставки, тиск на акції й крипту.",
                "Main inflation gauge. Hotter than expected means the Fed keeps rates high longer, pressure on stocks and crypto."),
    "CPI y/y": ("Річна інфляція. Від неї залежать очікування щодо ставки ФРС.",
                "Annual inflation. Drives expectations for the Fed rate path."),
    "Core CPI m/m": ("Інфляція без їжі й енергії — ФРС дивиться саме на неї.",
                     "Inflation excluding food and energy — the measure the Fed watches most."),
    "PPI m/m": ("Ціни виробників — ранній сигнал майбутньої інфляції.", "Producer prices — an early signal for future inflation."),
    "Core PPI m/m": ("Базові ціни виробників без їжі й енергії.", "Core producer prices excluding food and energy."),
    "Core PCE Price Index m/m": ("Улюблений показник інфляції ФРС.", "The Fed's preferred inflation measure."),
    "Non-Farm Employment Change": ("Нові робочі місця в США. Сильні дані — менше шансів на зниження ставки; найбільший рух ринку місяця.",
                                   "US jobs added. Strong data means fewer rate cuts; often the biggest market mover of the month."),
    "ADP Non-Farm Employment Change": ("Приватна оцінка зайнятості за 2 дні до NFP.", "Private payrolls estimate two days before NFP."),
    "Unemployment Rate": ("Безробіття. Зростання — сигнал охолодження економіки й можливого зниження ставки.",
                          "Unemployment. A rise signals a cooling economy and possible rate cuts."),
    "Unemployment Claims": ("Щотижневі заявки на допомогу — швидкий індикатор ринку праці.",
                            "Weekly jobless claims — a fast labor-market indicator."),
    "JOLTS Job Openings": ("Кількість вакансій — наскільки гарячий ринок праці.", "Job openings — how hot the labor market is."),
    "Federal Funds Rate": ("Рішення ФРС щодо ставки — головна подія для всіх ринків.",
                           "Fed rate decision — the key event for all markets."),
    "FOMC Statement": ("Заява ФРС: натяки на майбутні кроки зі ставкою.", "Fed statement: hints about future rate moves."),
    "FOMC Press Conference": ("Пресконференція голови ФРС — часто сильніше рухає ринок, ніж саме рішення.",
                              "Fed chair press conference — often moves markets more than the decision itself."),
    "FOMC Meeting Minutes": ("Протокол минулого засідання ФРС: як голосували й що обговорювали.",
                             "Minutes of the last Fed meeting: how members voted and what they discussed."),
    "Fed Chair Powell Speaks": ("Виступ голови ФРС: будь-який натяк на ставку рухає ринок.",
                                "Fed chair speech: any hint about rates moves markets."),
    "Advance GDP q/q": ("Перша оцінка зростання економіки США за квартал.", "First estimate of US quarterly economic growth."),
    "Prelim GDP q/q": ("Уточнена оцінка ВВП США.", "Revised estimate of US GDP."),
    "Retail Sales m/m": ("Витрати споживачів — 70% економіки США.", "Consumer spending — about 70% of the US economy."),
    "Core Retail Sales m/m": ("Роздрібні продажі без авто.", "Retail sales excluding autos."),
    "ISM Manufacturing PMI": ("Настрій у промисловості. Нижче 50 — спад.", "Manufacturing sentiment. Below 50 means contraction."),
    "ISM Services PMI": ("Настрій у сфері послуг — найбільшій частині економіки.", "Services sentiment — the largest part of the economy."),
}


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


def calendar(state: dict) -> dict:
    import extras

    out = {"events": [], "earnings": []}
    try:
        extras.fetch_events(state)  # оновлює кеш state["cal"]
        for e in state.get("cal") or []:
            if e.get("country") != "USD" or e.get("impact") != "High":
                continue
            try:
                dt = datetime.fromisoformat(e["date"])
            except Exception:  # noqa: BLE001
                continue
            title = e.get("title", "")
            why = WHY.get(title, ("", ""))
            out["events"].append({
                "ts": int(dt.timestamp()), "title_en": title, "title_uk": extras.EVENT_NAMES.get(title, title),
                "forecast": e.get("forecast") or "", "previous": e.get("previous") or "",
                "why_uk": why[0], "why_en": why[1],
            })
        out["events"].sort(key=lambda x: x["ts"])
    except Exception as ex:  # noqa: BLE001
        print(f"[site] calendar: {ex}", file=sys.stderr)
    try:
        ny = datetime.now(timezone.utc).astimezone(ZoneInfo("America/New_York"))
        for day in (ny, ny + timedelta(days=1 if ny.weekday() < 4 else 7 - ny.weekday())):
            items = extras.fetch_earnings(day)
            if items:
                out["earnings"].append({"date": f"{day:%d.%m}", "items_uk": items,
                                        "items_en": [s.replace("до відкриття", "before open").replace("після закриття", "after close")
                                                     for s in items]})
    except Exception as ex:  # noqa: BLE001
        print(f"[site] earnings: {ex}", file=sys.stderr)
    return out


def newsflash_data() -> dict:
    """Прогнози на термінові новини з публічного журналу (для сайту)."""
    try:
        import newsflash
        import quotes

        d = newsflash.load()
        items = []
        for it in sorted(d["items"], key=lambda x: -x["ts"])[:15]:
            it = {k: v for k, v in it.items() if k != "link"}
            for p in it["preds"]:
                p["label"] = quotes.label(p["sym"], "uk")
            items.append(it)
        return {"items": items, "stats": newsflash.stats(d)}
    except Exception as e:  # noqa: BLE001
        print(f"[site] newsflash: {e}", file=sys.stderr)
        return {}


def build(text: str, rows, now_utc: datetime | None = None):
    import accuracy
    import bot
    import card
    import design
    import extras

    try:
        accuracy.evaluate()
        accuracy.review()
    except Exception as e:  # noqa: BLE001
        print(f"[site] accuracy: {e}", file=sys.stderr)

    now_utc = now_utc or datetime.now(timezone.utc)
    berlin = now_utc.astimezone(BERLIN)
    markets = bot.open_markets(now_utc)
    state = extras.load_state()

    ind = [design.strip_emoji(l) for l in indicators_from(text)]
    ind_en = design.translate("\n".join(ind), state).split("\n") if ind else []
    if len(ind_en) != len(ind):
        ind_en = []
    latest = {}
    for k, v in state.get("latest", {}).items():
        txt = design.strip_emoji(v.get("text", ""))
        latest[k] = {**v, "text": txt, "text_en": v.get("text_en") or design.translate(txt, state)}
    alerts = []
    for a in state.get("alerts", [])[:40]:
        txt = design.strip_emoji(a.get("text", ""))
        alerts.append({**a, "text": txt, "text_en": design.translate(txt, state)})

    cal = calendar(state)
    reactions, regime, surprise = {}, [], {}
    try:
        import insights

        insights.learn_dates(state)
        groups = []
        for e in cal["events"]:  # спершу групи подій цього тижня
            g = insights.EVENT_GROUP.get(e["title_en"])
            if g and g not in groups:
                groups.append(g)
        groups += [g for g in insights.GROUP_DESC if g not in groups]
        seeded = 0
        for g in groups:
            rec = state.get("evdates", {}).get(g)
            if insights.needs_seed(rec):
                if seeded >= 1:  # не більше 3 нових пошуків дат за один запуск
                    continue
                seeded += 1
            r = insights.event_reactions(state, g)
            if r:
                reactions[g] = {k: {kk: round(vv, 3) if isinstance(vv, float) else vv for kk, vv in v.items()} for k, v in r.items()}
        for e in cal["events"]:
            g = insights.EVENT_GROUP.get(e["title_en"])
            if g in reactions:
                e["group"] = g
                e["react_uk"] = [insights.reaction_line(sym, r, "uk") for sym, r in reactions[g].items()]
                e["react_en"] = [insights.reaction_line(sym, r, "en") for sym, r in reactions[g].items()]
                e["react_n"] = max(r["n"] for r in reactions[g].values())
        # сюрприз: факт вище/нижче прогнозу — пошук не більше одного разу за запуск
        budget = max(0, 1 - seeded)
        for g in insights.SURPRISE_DESC:
            if budget <= 0:
                break
            if insights.seed_surprises(state, g):
                budget -= 1
        for g, rec in (state.get("surprise") or {}).items():
            labels = rec.get("labels") or {}
            rs = {sym: r for sym in insights.REACT_ASSETS if (r := insights.surprise_reaction(sym, labels))}
            if rs:
                surprise[g] = rs
        # 10 років пам'яті (факт проти прогнозу з 2015) точніші за кілька знайдених у пошуку випадків
        try:
            with open("data/memory.json", encoding="utf-8") as f:
                mev = json.load(f).get("events") or {}
            code = {"NQ=F": "NQ", "ES=F": "ES", "BTC-USD": "BTC", "GC=F": "GOLD", "EURUSD=X": "EURUSD", "CL=F": "OIL", "ETH-USD": "ETH"}
            for g in ("CPI", "NFP"):
                rs = {}
                for sym in insights.REACT_ASSETS:
                    x = ((mev.get(g) or {}).get("assets") or {}).get(code.get(sym, ""))
                    if x and x.get("hot") and x.get("cool"):
                        rs[sym] = {side: {"n": x[k]["n"], "up": round(x[k]["up"] * x[k]["n"]), "avg": round(x[k]["avg"], 2), "since": 2015}
                                   for side, k in (("above", "hot"), ("below", "cool"))}
                if rs:
                    surprise[g] = rs
        except Exception as e:  # noqa: BLE001
            design.log(f"[site] пам'ять сюрпризів: {str(e)[:100]}")
        for e in cal["events"]:
            g = insights.EVENT_GROUP.get(e["title_en"])
            if g in surprise:
                e["surp_uk"] = [insights.surprise_line(sym, r, "uk") for sym, r in surprise[g].items()]
                e["surp_en"] = [insights.surprise_line(sym, r, "en") for sym, r in surprise[g].items()]
        regime = insights.regime()
    except Exception as e:  # noqa: BLE001
        print(f"[site] insights: {e}", file=sys.stderr)

    data = {
        "updated": int(time.time()),
        "updated_str": f"{berlin:%d.%m.%Y %H:%M}",
        "markets": markets,
        "futures": "США" not in markets,
        "assets": [
            {"name": n, "price": p, "chg": round(c, 3), "url": u, "spark": [round(x, 6) for x in card.spark(n)]}
            for n, p, c, u in rows
        ],
        "indicators": ind,
        "indicators_en": ind_en,
        "latest": latest,
        "alerts": alerts,
        "calendar": cal,
        "reactions": reactions,
        "evdates": {g: v.get("dates", []) for g, v in state.get("evdates", {}).items()},
        "regime": regime,
        "surprise": surprise,
        "newsflash": newsflash_data(),
        "ledger_url": "https://github.com/hope154/market-pulse-bot/commits/data/ledger.json",
        "accuracy": accuracy.summary(state),
    }
    try:  # додаткові джерела (ставки, VIX/MOVE, Kalshi, ETF, стейблкоїни) — і перевірка, що вони доступні
        import macro
        ml, mf = macro.block_uk()
        data["macro"] = {"uk": ml, "facts": mf}
        print(f"[site] макро-джерел: {len(mf)} з 5")
    except Exception as e:  # noqa: BLE001
        print(f"[site] macro: {e}", file=sys.stderr)
    try:  # торговий режим сайту: рівні й ліквідність
        import levels
        data["levels"] = levels.site_all(state)
        data["playbook"] = (levels.research().get("playbook") or "")[:4000]
        data["research_ts"] = levels.research().get("updated")
        print(f"[site] рівні: {len(data['levels'])} активів")
    except Exception as e:  # noqa: BLE001
        print(f"[site] levels: {e}", file=sys.stderr)
    extras.save_state(state)  # кеш перекладів і календаря
    if os.path.exists(OUT):
        shutil.rmtree(OUT)
    shutil.copytree("webapp", OUT)
    with open(os.path.join(OUT, "data.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    try:
        card.title_png(os.path.join(OUT, "title.png"))
    except Exception as e:  # noqa: BLE001
        print(f"[site] title: {e}", file=sys.stderr)
    print(f"Сайт зібрано: {len(rows)} активів, огляди: {list(latest)}, алертів: {len(alerts)}, "
          f"подій: {len(data['calendar']['events'])}, реакцій: {len(reactions)}, кореляцій: {len(regime)}, перевірено прогнозів: {data['accuracy']['month']['total']}")


if __name__ == "__main__":  # окремий запуск: python webdata.py
    import bot

    t, _ = bot.build_panel(datetime.now(timezone.utc))
    build(t, list(bot.LAST_ROWS))
