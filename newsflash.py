"""Прогноз на термінові новини.

Кожні ~5 хв (у poller) бот переглядає стрічки новин. Якщо новина може відчутно рухнути ринок —
ШІ коротко пояснює, що сталося, і дає прогноз по активах на найближчі 4 години (напрям + впевненість).
Повідомлення йде людям у Telegram, а прогноз записується в публічний журнал news_log.json у гілці data.
Через 4 години бот сам перевіряє, чи прогноз справдився, і дописує результат.

Це оцінка ймовірного руху, а не порада купувати чи продавати.
"""

import calendar
import html
import json
import re
import time
from datetime import datetime

import feedparser
import requests

import extras
import insights
import quotes
import userdata

LOG_PATH = "news_log.json"
HORIZON_H = 4
FRESH_MIN = 90  # беремо новини не старші за 90 хв
FLAT = {"crypto": 0.8, "index": 0.3, "commodity": 0.4, "stock": 0.8}  # «боковик» за 4 год
UNIVERSE = ["BTC-USD", "ETH-USD", "SOL-USD", "ES=F", "NQ=F", "GC=F", "CL=F", "DX-Y.NYB"]
ARROW_WORD = {
    "uk": {"↑": "ймовірніше зростання", "↓": "ймовірніше падіння", "↔": "ймовірніше без сильного руху"},
    "en": {"↑": "likely up", "↓": "likely down", "↔": "likely little change"},
}
CONF_WORD = {"uk": {"high": "висока", "mid": "середня", "low": "низька"},
             "en": {"high": "high", "mid": "medium", "low": "low"}}

log = insights.log

# великі новини — їх аналізує сильніша модель (Sonnet), решту — швидка й дешева (Haiku)
MAJOR = re.compile(r"\b(Fed|FOMC|Powell|Warsh|rate (hike|cut|decision)|CPI|inflation|payrolls|jobs report|PCE|GDP|"
                   r"tariff|sanction|war|invasion|attack|missile|strike on|default|bankrupt|collapse|hack|exploit|"
                   r"halt|emergency|ETF (approv|reject)|SEC (sues|charges|approves))", re.I)


def market_open(sym: str, ts: float | None = None) -> bool:
    """Чи торгується актив у цей момент (крипта — завжди; ф'ючерси — майже цілодобово в будні; акції — 9:30–16:00 NY)."""
    if insights.is_crypto(sym):
        return True
    t = datetime.fromtimestamp(ts or time.time(), insights.NY)
    wd, hm = t.weekday(), (t.hour, t.minute)
    if insights.kind(sym) == "stock":
        return wd < 5 and (9, 30) <= hm < (16, 0)
    # ф'ючерси CME: неділя 18:00 — п'ятниця 17:00 NY, щоденна пауза 17:00–18:00
    if wd == 5 or (wd == 6 and hm < (18, 0)) or (wd == 4 and hm >= (17, 0)):
        return False
    return not ((17, 0) <= hm < (18, 0))


def calibration(d: dict, days: int = 60) -> dict:
    """Влучність журналу за активами та впевненістю (лише перевірені прогнози)."""
    since = time.time() - days * 86400
    ps = [p for it in d.get("items", []) if it["ts"] >= since for p in it["preds"] if "hit" in p]
    out = {"sym": {}, "conf": {}, "dir": {}}
    for p in ps:
        for k, v in (("sym", p["sym"]), ("conf", p["conf"]), ("dir", p["dir"])):
            x = out[k].setdefault(v, [0, 0])
            x[0] += bool(p["hit"])
            x[1] += 1
    return out


def calibration_note(d: dict | None) -> str:
    if not d:
        return ""
    c = calibration(d)
    lines = []
    for sym, (h, n) in sorted(c["sym"].items(), key=lambda x: -x[1][1]):
        if n >= 4:
            lines.append(f"{sym}: {h}/{n} correct ({h / n:.0%})")
    for k, (h, n) in c["conf"].items():
        if n >= 4:
            lines.append(f"confidence {k}: {h}/{n} correct ({h / n:.0%})")
    for k, (h, n) in c["dir"].items():
        if n >= 4:
            lines.append(f"direction {k}: {h}/{n} correct ({h / n:.0%})")
    if not lines:
        return ""
    return ("Your own track record on past news forecasts (learn from it: be more cautious, prefer \"↔\" or lower "
            "confidence where you have been wrong often):\n" + "\n".join(lines[:14]))


# ---------------------------------------------------------------- журнал
def load() -> dict:
    raw, _ = userdata.get_file(LOG_PATH)
    try:
        d = json.loads(raw) if raw else {}
    except Exception:  # noqa: BLE001
        d = {}
    d.setdefault("items", [])
    d.setdefault("seen", [])
    return d


def save(d: dict, why: str) -> bool:
    d["items"] = d["items"][-300:]
    d["seen"] = d["seen"][-800:]
    return userdata.put_file(LOG_PATH, json.dumps(d, ensure_ascii=False, indent=1).encode(), f"news: {why}")


# ---------------------------------------------------------------- пошук новин
def scan(d: dict) -> list[dict]:
    """Свіжі заголовки з ключовими словами, яких бот ще не бачив."""
    now = time.time()
    seen = set(d["seen"])
    out = []
    for source, url in extras.NEWS_FEEDS.items():
        try:
            feed = feedparser.parse(requests.get(url, headers=extras.UA, timeout=20).content)
        except Exception as e:  # noqa: BLE001
            log(f"[newsflash] {source}: {str(e)[:80]}")
            continue
        for e in feed.entries[:25]:
            title = (e.get("title") or "").strip()
            pub = e.get("published_parsed") or e.get("updated_parsed")
            if not title or not pub:
                continue
            key = extras.h(title)
            if key in seen:
                continue
            seen.add(key)
            d["seen"].append(key)
            ts = calendar.timegm(pub)  # published_parsed — UTC
            if now - ts > FRESH_MIN * 60:
                continue
            if source == "Federal Reserve" or extras.NEWS_KEYWORDS.search(title):
                summary = re.sub(r"<[^>]+>", "", e.get("summary") or "")[:300]
                out.append({"source": source, "title": title, "summary": summary, "link": e.get("link", ""), "pub": int(ts)})
    return out


def pick(cands: list[dict]) -> list[dict]:
    """Швидкий відбір (Haiku): лише новини, що реально рухають ринок."""
    if not cands:
        return []
    listing = "\n".join(f"{i}. [{c['source']}] {c['title']} — {c['summary']}" for i, c in enumerate(cands))
    prompt = f"""Свіжі заголовки:
{listing}

Обери ЛИШЕ ті, що можуть відчутно рухнути ринки (крипта, індекси США, золото, нафта, долар) у найближчі години:
рішення/заяви ФРС, несподівані макродані, великі регуляторні рішення, злами бірж, банкрутства великих компаній,
геополітичні шоки, великі несподівані новини великих компаній. Огляди, думки, прогнози аналітиків, дрібні новини — НЕ обирай.
Зазвичай 0, рідко 1, максимум 2. Відповідай ЛИШЕ JSON-масивом номерів, напр. [3] або []."""
    try:
        text = insights.claude(prompt, insights.FAST, 200)
        idx = json.loads(re.search(r"\[[^\]]*\]", text).group(0))
        return [cands[int(i)] for i in idx[:2] if 0 <= int(i) < len(cands)]
    except Exception as e:  # noqa: BLE001
        log(f"[newsflash] pick: {str(e)[:120]}")
        return []


# ---------------------------------------------------------------- прогноз на новину
def typical_move(sym: str, hours: int = HORIZON_H) -> float | None:
    """Звичайний розмах руху за `hours` годин, % (з денних змін за 60 днів, масштаб √часу)."""
    try:
        s = insights.daily(sym)[-61:]
        day = sum(abs(s[i][1] / s[i - 1][1] - 1) for i in range(1, len(s))) / (len(s) - 1) * 100
    except Exception:  # noqa: BLE001
        return None
    session = 24 if insights.is_crypto(sym) else 8
    return round(day * min(1.0, (hours / session) ** 0.5), 2)


def forecast(c: dict, d: dict | None = None) -> dict | None:
    prices = []
    for s in UNIVERSE:
        try:
            p, ch = quotes.quote(s, ttl=60)
            tm = typical_move(s)
            prices.append(f"{s} ({quotes.label(s, 'en')}): {quotes.money(s, p)}, {ch:+.2f}% today"
                          + (f", typical {HORIZON_H}h move ±{tm:.2f}%" if tm else ""))
        except Exception:  # noqa: BLE001
            pass
    sd = insights.site_data()
    ind = "\n".join(sd.get("indicators_en") or sd.get("indicators") or [])
    try:
        import macro
        ind += "\n" + "\n".join(macro.block_uk()[1])
    except Exception as e:  # noqa: BLE001
        log(f"[newsflash] macro: {str(e)[:80]}")
    calib = calibration_note(d)
    closed = [s for s in UNIVERSE if not market_open(s)]
    prompt = f"""You are a careful markets analyst. A market-moving headline just came out.

HEADLINE [{c['source']}]: {c['title']}
DETAILS: {c['summary']}

Current prices:
{chr(10).join(prices)}
Sentiment, rates, volatility, flows:
{ind or '-'}
{("Markets CLOSED right now (do not include them): " + ", ".join(closed)) if closed else ""}
{calib}

Task: estimate the most likely direction over the NEXT {HORIZON_H} HOURS for the assets this news actually affects
(choose 2–6 from: {', '.join(UNIVERSE)}; you may add ONE directly affected US stock ticker, e.g. NVDA).
Direction: "↑" up, "↓" down, "↔" little change. Confidence: "high" only if the effect is obvious and strong,
"mid" usually, "low" if unclear. Be honest: markets often price news in quickly.
Also give "move": the expected size of the move in % over {HORIZON_H}h (a positive number). Anchor it to the
"typical {HORIZON_H}h move" above: ordinary news ≈ 0.5–1× typical, major surprise 1.5–3×. For "↔" give the
maximum expected swing."""
    prompt += f"""

Reply ONLY with JSON:
{{"headline_uk": "що сталося, 1 коротке речення українською",
  "headline_en": "what happened, 1 short sentence",
  "meaning_uk": "що це означає для ринку простими словами, 1–2 речення українською",
  "meaning_en": "what it means for markets in plain words, 1–2 sentences",
  "assets": [{{"sym": "BTC-USD", "dir": "↓", "conf": "mid", "move": 1.2, "why_uk": "коротко чому", "why_en": "short why"}}]}}
No advice to buy or sell."""
    try:
        major = c.get("source") == "Federal Reserve" or bool(MAJOR.search(c["title"] + " " + c.get("summary", "")))
        text = insights.claude(prompt, insights.SMART if major else insights.FAST, 1500)
        j = json.loads(re.search(r"\{[\s\S]*\}", text).group(0))
    except Exception as e:  # noqa: BLE001
        log(f"[newsflash] forecast: {str(e)[:120]}")
        return None
    preds = []
    for a in j.get("assets") or []:
        sym = str(a.get("sym", "")).upper().strip()
        if a.get("dir") not in ("↑", "↓", "↔") or a.get("conf") not in ("high", "mid", "low"):
            continue
        if not market_open(sym):
            continue
        try:
            p0, _ = quotes.quote(sym, ttl=60)
        except Exception:  # noqa: BLE001
            continue
        try:
            mv = round(min(15.0, max(0.05, abs(float(a.get("move"))))), 2)
        except (TypeError, ValueError):
            mv = None
        preds.append({"sym": sym, "dir": a["dir"], "conf": a["conf"], "p0": p0, "move": mv,
                      "why_uk": str(a.get("why_uk", ""))[:200], "why_en": str(a.get("why_en", ""))[:200]})
    if not preds:
        return None
    return {"id": extras.h(c["title"])[:10], "ts": int(time.time()), "source": c["source"], "title": c["title"],
            "link": c["link"], "headline_uk": str(j.get("headline_uk", c["title"]))[:300],
            "headline_en": str(j.get("headline_en", c["title"]))[:300],
            "meaning_uk": str(j.get("meaning_uk", ""))[:400], "meaning_en": str(j.get("meaning_en", ""))[:400],
            "horizon_h": HORIZON_H, "preds": preds[:7]}


# ---------------------------------------------------------------- повідомлення
def history_hint(item: dict, syms: list[str], lang: str) -> str:
    """Якщо новина про макродані (NFP, CPI…) — додати, як ринок реагував у такі дні раніше."""
    text = (item["title"] + " " + item.get("headline_en", "")).lower()
    group = None
    for g, words in {"NFP": ("payroll", "jobs report", "nonfarm", "non-farm", "jobs"), "CPI": ("cpi", "consumer price"),
                     "PPI": ("ppi", "producer price"), "PCE": ("pce",), "RETAIL": ("retail sales",),
                     "FOMC": ("fomc", "rate decision", "fed holds", "fed cuts", "fed raises", "rate hike", "rate cut")}.items():
        if any(w in text for w in words):
            group = g
            break
    if not group:
        return ""
    sp = (insights.site_data().get("surprise") or {}).get(group) or {}
    re_ = (insights.site_data().get("reactions") or {}).get(group) or {}
    for s in syms + ["BTC-USD", "NQ=F"]:
        if s in sp:
            return ("Як було раніше: " if lang == "uk" else "In the past: ") + insights.surprise_line(s, sp[s], lang)
        if s in re_:
            return ("Як було раніше: " if lang == "uk" else "In the past: ") + insights.reaction_line(s, re_[s], lang)
    return ""


def message(item: dict, lang: str, user_syms: list[str], channel: bool = False) -> str:
    uk = lang == "uk"
    when = datetime.fromtimestamp(item["ts"], insights.BERLIN)
    preds = sorted(item["preds"], key=lambda p: (p["sym"] not in user_syms, {"high": 0, "mid": 1, "low": 2}[p["conf"]]))
    lines = [f"<b>{'НОВИНА · ПРОГНОЗ' if uk else 'NEWS · FORECAST'}</b> · {html.escape(item['source'])} · {when:%H:%M}",
             "",
             f"<b>{html.escape(item['headline_uk' if uk else 'headline_en'])}</b>"]
    if item.get("meaning_uk"):
        m = html.escape(item["meaning_uk" if uk else "meaning_en"])
        lines += ["", f"<blockquote>{m}</blockquote>" if channel else m]
    lines += ["", f"<b>{'Найближчі' if uk else 'Next'} {item['horizon_h']} {'год' if uk else 'h'}:</b>"]
    for p in preds:
        mine = " *" if p["sym"] in user_syms else ""
        why = p["why_uk" if uk else "why_en"]
        size = ""
        if p.get("move"):
            if p["dir"] == "↔":
                size = f" (у межах ±{p['move']:.1f}%)" if uk else f" (within ±{p['move']:.1f}%)"
            else:
                sign = 1 if p["dir"] == "↑" else -1
                tgt = p["p0"] * (1 + sign * p["move"] / 100)
                size = (f" {'на' if uk else 'by'} ~{p['move']:.1f}% ({'до' if uk else 'to'} ~{quotes.money(p['sym'], tgt)})")
        lines.append(f"{p['dir']} <b>{html.escape(quotes.label(p['sym'], lang))}</b>{mine} — {ARROW_WORD[lang][p['dir']]}{size}, "
                     f"{'впевненість' if uk else 'confidence'} {CONF_WORD[lang][p['conf']]}"
                     + (f"\n   {html.escape(why)}" if why else ""))
    hint = history_hint(item, user_syms, lang)
    if hint:
        lines += ["", html.escape(hint)]
    foot = (f"* — з твого списку. Через {item['horizon_h']} год перевірю, чи справдилось, і запишу в публічний журнал."
            if uk else f"* — in your list. In {item['horizon_h']} h I'll check whether it came true and log it publicly.")
    if channel:
        return "\n".join(lines + ["", f"<i>Через {item['horizon_h']} год перевіримо, чи справдилось, — результат буде відповіддю на цей пост.</i>",
                                   "", "#прогноз #новини"])
    lines += ["", html.escape(foot), "Не фінпорада." if uk else "Not financial advice."]
    return "\n".join(lines)


def result_message(item: dict, lang: str) -> str:
    uk = lang == "uk"
    ok = sum(1 for p in item["preds"] if p.get("hit"))
    lines = [f"<b>{'ПЕРЕВІРКА ПРОГНОЗУ НА НОВИНУ' if uk else 'NEWS FORECAST CHECK'}</b>",
             html.escape(item["headline_uk" if uk else "headline_en"]), ""]
    for p in item["preds"]:
        if "hit" not in p:
            continue
        mark = "так" if p["hit"] else "ні"
        if not uk:
            mark = "yes" if p["hit"] else "no"
        exp = ""
        if p.get("move"):
            e = p["move"] if p["dir"] == "↑" else -p["move"] if p["dir"] == "↓" else None
            exp = (f" ({'прогноз' if uk else 'expected'} {e:+.1f}%)" if e is not None
                   else f" ({'прогноз' if uk else 'expected'} ±{p['move']:.1f}%)")
        lines.append(f"{p['dir']} {html.escape(quotes.label(p['sym'], lang))}: {p['chg']:+.2f}%{exp} — "
                     f"{'справдилось' if uk else 'came true'}: {mark}")
    n = sum(1 for p in item["preds"] if "hit" in p)
    lines += ["", (f"Влучних: {ok} з {n}" if uk else f"Correct: {ok} of {n}")]
    return "\n".join(lines)


# ---------------------------------------------------------------- перевірка через 4 год
def evaluate(d: dict) -> list[dict]:
    """Повертає новини, які щойно перевірені."""
    done = []
    now = time.time()
    for it in d["items"]:
        if it.get("checked") or now - it["ts"] < it.get("horizon_h", HORIZON_H) * 3600:
            continue
        for p in it["preds"]:
            if "hit" in p or not market_open(p["sym"]):
                continue  # ринок закритий — перевіримо, коли відкриється (до 12 год)
            try:
                p1, _ = quotes.quote(p["sym"], ttl=0)
            except Exception:  # noqa: BLE001
                continue
            chg = (p1 / p["p0"] - 1) * 100
            thr = FLAT[insights.kind(p["sym"])]
            p.update({"p1": p1, "chg": round(chg, 2),
                      "hit": bool(chg > 0 if p["dir"] == "↑" else chg < 0 if p["dir"] == "↓" else abs(chg) < thr)})
        if all("hit" in p for p in it["preds"]) or now - it["ts"] > 12 * 3600:
            it["checked"] = int(now)
            done.append(it)
    return done


def stats(d: dict, days: int = 30) -> dict:
    since = time.time() - days * 86400
    ps = [p for it in d.get("items", []) if it["ts"] >= since for p in it["preds"] if "hit" in p]
    by_conf = {c: {"hits": sum(p["hit"] for p in ps if p["conf"] == c), "total": sum(1 for p in ps if p["conf"] == c)}
               for c in ("high", "mid", "low")}
    return {"hits": sum(p["hit"] for p in ps), "total": len(ps), "conf": by_conf,
            "news": sum(1 for it in d.get("items", []) if it["ts"] >= since)}


# ---------------------------------------------------------------- «Поясни простіше»
def explain(item: dict, lang: str) -> str:
    """Пояснення новини простими словами (один раз на новину й мову — далі з журналу)."""
    key = "ex_" + ("uk" if lang == "uk" else "en")
    if item.get(key):
        return item[key]
    uk = lang == "uk"
    preds = "; ".join(f"{p['sym']} {p['dir']}" for p in item.get("preds", []))
    prompt = (
        ("Поясни цю новину людині, яка не розбирається у фінансах. Українською, 5–8 коротких речень, без емодзі, "
         "без markdown. Структура: що сталося; чому це важливо для ринку (простими словами, поясни терміни); "
         "як це зазвичай впливає на крипту, акції, золото чи долар і чому саме так; чого чекати далі. "
         "Не радь купувати чи продавати.\n\n")
        if uk else
        ("Explain this news to someone who knows nothing about finance. English, 5–8 short sentences, no emoji, "
         "no markdown. Structure: what happened; why it matters for markets (plain words, explain any terms); "
         "how this usually affects crypto, stocks, gold or the dollar and why; what to watch next. "
         "Do not advise buying or selling.\n\n")
    ) + f"Headline: {item.get('title', '')}\nSummary: {item.get('meaning_en') or item.get('meaning_uk', '')}\nForecast: {preds}"
    try:
        text = insights.claude(prompt, max_tokens=700)
    except Exception as e:  # noqa: BLE001
        log(f"[newsflash] explain: {str(e)[:120]}")
        return ""
    text = re.sub(r"[*#_`]+", "", text).strip()
    if text:
        item[key] = text
    return text
