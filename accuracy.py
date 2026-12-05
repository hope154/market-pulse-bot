"""Чесна статистика прогнозів: що бот передбачив і що сталося насправді.

record(text) — після кожного прогнозу запам'ятовує базовий сценарій (↑/↓/↔) і ціну на той момент.
evaluate()   — через 12 год порівнює з реальною ціною.
  ↑ — влучив, якщо ціна вища; ↓ — якщо нижча; ↔ — якщо рух менший за поріг (крипта 1,5%, решта 0,5%).
summary()    — відсоток влучань за 7 і 30 днів, по активах, останні прогнози (для сайту).
review()     — розбір помилок: Claude порівнює свій прогноз з тим, що сталося, і новинами за цей час,
               пояснює, що пропустив, і формулює короткі правила. Правила (до 8) додаються в наступні прогнози.
               Лише для покращення якості аналізу, не торгова система.
"""

import re
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

ASSET_SYM = {  # назва в тексті прогнозу -> символ Yahoo
    "BTC": "BTC-USD", "ETH": "ETH-USD", "SOL": "SOL-USD", "XRP": "XRP-USD",
    "S&P 500": "ES=F", "Nasdaq-100": "NQ=F", "Золото": "GC=F", "Нафта": "CL=F",
}
FLAT_THR = {"BTC-USD": 1.5, "ETH-USD": 1.5, "SOL-USD": 1.5, "XRP-USD": 1.5}
HORIZON_H = 12
LINE = re.compile(r"^\W*(BTC|ETH|SOL|XRP|S&P 500|Nasdaq-100|Золото|Нафта)\b[^\n]*?\$[^\n]*?([↑↓↔])", re.M)


def log(msg: str):
    print(msg, file=sys.stderr)


def record(text: str):
    import extras
    import quotes

    found, conf = {}, {}
    for m in LINE.finditer(text):
        name, arrow = m.group(1), m.group(2)
        if name in found:
            continue
        found[name] = arrow  # перша стрілка в рядку активу — базовий сценарій
        line = text[m.start(): text.find("\n", m.end()) if text.find("\n", m.end()) > 0 else len(text)]
        c = re.search(r"впевненість:?\s*(висок|середн|низьк)", line, re.I)
        if c:
            conf[name] = {"висок": "high", "середн": "mid", "низьк": "low"}[c.group(1).lower()]
    if not found:
        log("[accuracy] у прогнозі не знайдено сценаріїв")
        return
    state = extras.load_state()
    preds = state.setdefault("preds", [])
    now = int(time.time())
    hist = state.setdefault("fc_hist", [])
    hist.append({"ts": now, "text": text[:4000]})
    del hist[:-12]
    for name, arrow in found.items():
        sym = ASSET_SYM[name]
        try:
            p0, m0 = quotes.quote(sym, ttl=0)
        except Exception as e:  # noqa: BLE001
            log(f"[accuracy] {name}: {e}")
            continue
        if datetime.now(ZoneInfo("Europe/Berlin")).weekday() >= 5 and not sym.endswith("-USD"):
            continue  # вихідні: біржі закриті — рахуємо лише крипту
        thr = FLAT_THR.get(sym, 0.5)  # проста стратегія для порівняння: «як рухалось за добу — так і далі»
        base = "↑" if m0 > thr else "↓" if m0 < -thr else "↔"
        preds.append({"ts": now, "asset": name, "sym": sym, "dir": arrow, "p0": p0, "fc": now, "conf": conf.get(name),
                      "base": base})
    del preds[:-400]
    extras.save_state(state)
    print(f"Записано прогнозів для перевірки: {len(found)}")


def evaluate():
    import extras
    import quotes

    state = extras.load_state()
    changed = 0
    for p in state.get("preds", []):
        if "hit" in p or time.time() - p["ts"] < HORIZON_H * 3600:
            continue
        try:
            p1, _ = quotes.quote(p["sym"])
        except Exception as e:  # noqa: BLE001
            log(f"[accuracy] {p['asset']}: {e}")
            continue
        chg = (p1 / p["p0"] - 1) * 100
        thr = FLAT_THR.get(p["sym"], 0.5)
        def judge(d):
            return chg > 0 if d == "↑" else chg < 0 if d == "↓" else abs(chg) < thr
        p.update({"p1": p1, "chg": round(chg, 2), "hit": bool(judge(p["dir"])), "checked": int(time.time())})
        if p.get("base"):
            p["base_hit"] = bool(judge(p["base"]))
        changed += 1
    if changed:
        extras.save_state(state)
        print(f"Перевірено прогнозів: {changed}")


def summary(state: dict) -> dict:
    done = [p for p in state.get("preds", []) if "hit" in p]
    now = time.time()

    def rate(items):
        return {"hits": sum(p["hit"] for p in items), "total": len(items)}

    week = [p for p in done if now - p["ts"] < 7 * 86400]
    month = [p for p in done if now - p["ts"] < 30 * 86400]
    per = {}
    for p in month:
        per.setdefault(p["asset"], []).append(p)
    return {
        "week": rate(week),
        "month": rate(month),
        "assets": {k: rate(v) for k, v in per.items()},
        "base": {"bot": rate([p for p in month if "base_hit" in p]),
                 "simple": {"hits": sum(p["base_hit"] for p in month if "base_hit" in p),
                            "total": sum(1 for p in month if "base_hit" in p)}},
        "conf": {c: rate([p for p in month if p.get("conf") == c]) for c in ("high", "mid", "low")
                 if any(p.get("conf") == c for p in month)},
        "recent": [{k: p[k] for k in ("ts", "asset", "dir", "chg", "hit")} for p in sorted(done, key=lambda x: -x["ts"])[:24]],
        "pending": sum(1 for p in state.get("preds", []) if "hit" not in p),
        "horizon_h": HORIZON_H,
        "reviews": state.get("reviews", [])[-5:][::-1],
        "lessons": state.get("lessons", []),
        "lessons_en": state.get("lessons_en", []),
    }


# ---------------------------------------------------------------- розбір помилок і уроки
REVIEW_EVERY_H = 6
MAX_LESSONS = 8


def lessons_prompt() -> str:
    """Блок для промпта наступного прогнозу."""
    import extras

    les = extras.load_state().get("lessons", [])
    if not les:
        return ""
    return ("УРОКИ З МИНУЛИХ ПОМИЛОК (твої власні висновки з розборів — врахуй їх, але не повторюй дослівно):\n"
            + "\n".join(f"- {l}" for l in les) + "\n")


def review():
    """Розбирає нові промахи (не частіше ніж раз на 6 год) і оновлює уроки."""
    import os

    import extras

    if not os.environ.get("ANTHROPIC_API_KEY"):
        return
    state = extras.load_state()
    if time.time() - state.get("review_ts", 0) < REVIEW_EVERY_H * 3600:
        return
    done = [p for p in state.get("preds", []) if "hit" in p and not p.get("reviewed")]
    misses = [p for p in done if not p["hit"]]
    if not misses:
        for p in done:
            p["reviewed"] = True
        if done:
            extras.save_state(state)
        return
    hist = {h["ts"]: h["text"] for h in state.get("fc_hist", [])}
    fc_ts = sorted({p.get("fc") for p in misses if p.get("fc") in hist})
    forecasts = "\n\n".join(f"--- Прогноз від {time.strftime('%d.%m %H:%M', time.gmtime(ts))} UTC ---\n{hist[ts]}"
                             for ts in fc_ts[-2:])
    hits = [p for p in done if p["hit"]]
    facts = "\n".join(
        f"- {p['asset']}: прогноз {p['dir']}, ціна тоді {p['p0']:.4g} → через {HORIZON_H} год {p['p1']:.4g} ({p['chg']:+.2f}%) — "
        f"{'ВЛУЧИВ' if p['hit'] else 'ПРОМАХ'}" for p in done)
    try:
        import bot

        news = "\n".join(f"- {n['title']}" for n in bot.fetch_news()[:40])
    except Exception as e:  # noqa: BLE001
        log(f"[accuracy] news: {e}")
        news = "(немає)"
    old = "\n".join(f"- {l}" for l in state.get("lessons", [])) or "(поки немає)"
    prompt = f"""Ти — аналітик, який чесно перевіряє власні прогнози, щоб наступні були точнішими. Це навчальна статистика, не торгова система.

ТВОЇ ПРОГНОЗИ:
{forecasts or "(текст прогнозу недоступний)"}

ЩО СТАЛОСЯ (правило: ↑ влучає, якщо ціна вища; ↓ — нижча; ↔ — рух менший за 1,5% крипта / 0,5% інші):
{facts}

НОВИНИ ЗА ЦЕЙ ЧАС:
{news}

ПОТОЧНІ УРОКИ:
{old}

Влучань {len(hits)} з {len(done)}. Напиши УКРАЇНСЬКОЮ, простий текст без емодзі і без Markdown, рівно у форматі:

РОЗБІР:
2–4 рядки, що починаються з «- »: по кожному промаху або групі промахів — що саме ти недооцінив чи пропустив (новина, імпульс, кореляція з іншим активом, надто впевнений боковик тощо). Конкретно, з цифрами з фактів.

УРОКИ:
3–5 рядків, що починаються з «- »: короткі загальні правила на майбутнє (до 120 символів кожне), без конкретних цін. Онови поточні уроки: залиш корисні, прибери ті, що не підтвердились, додай нові. Максимум {MAX_LESSONS}.

Не вигадуй фактів, яких немає в даних."""
    try:
        import anthropic

        msg = anthropic.Anthropic().messages.create(
            model=os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5"), max_tokens=2000,
            messages=[{"role": "user", "content": prompt}])
        out = "".join(b.text for b in msg.content if b.type == "text").strip()
    except Exception as e:  # noqa: BLE001
        log(f"[accuracy] review: {e}")
        return
    part = out.split("УРОКИ:")
    review_txt = part[0].replace("РОЗБІР:", "").strip()
    lessons = [l.strip()[2:].strip() for l in (part[1] if len(part) > 1 else "").split("\n") if l.strip().startswith("- ")]
    import design

    state = extras.load_state()
    for p in state.get("preds", []):
        if "hit" in p:
            p["reviewed"] = True
    rv = {"ts": int(time.time()), "text": review_txt, "hits": len(hits), "total": len(done)}
    rv["text_en"] = design.translate(review_txt, state)
    state.setdefault("reviews", []).append(rv)
    del state["reviews"][:-20]
    if lessons:
        state["lessons"] = lessons[:MAX_LESSONS]
        en = design.translate("\n".join(state["lessons"]), state).split("\n")
        state["lessons_en"] = [l.lstrip("- ").strip() for l in en if l.strip()]
    state["review_ts"] = int(time.time())
    extras.save_state(state)
    print(f"Розбір помилок: промахів {len(misses)}, уроків {len(state.get('lessons', []))}")


# ---------------------------------------------------------------- публічний журнал
def ledger(state: dict) -> list[dict]:
    """Усі прогнози з результатами — публікується в гілку data (кожна зміна = коміт з часом)."""
    out = []
    for p in state.get("preds", []):
        row = {"made": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(p["ts"])), "asset": p["asset"], "dir": p["dir"],
               "confidence": p.get("conf"), "price_then": p["p0"], "simple_rule": p.get("base")}
        if "hit" in p:
            row.update({"checked": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(p.get("checked", p["ts"]))),
                        "price_after": p.get("p1"), "change_pct": p.get("chg"), "hit": p["hit"],
                        "simple_rule_hit": p.get("base_hit")})
        out.append(row)
    return out
