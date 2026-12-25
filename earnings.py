"""Анонси звітів великих компаній: скільки руху закладено в опціони (стредл) і як акція реагувала раніше.
Дані — безплатні API Nasdaq (календар звітів, ланцюжок опціонів, історія звітів) і Yahoo (ціни)."""

import html
import json
import re
import sys
import time
from datetime import date, datetime, timedelta

import requests

import insights
import quotes

NASDAQ_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/",
}
UA = NASDAQ_HEADERS
MIN_MCAP = 100e9  # лише великі компанії (від $100 млрд)
WHEN_UK = {"time-pre-market": "до відкриття біржі", "time-after-hours": "після закриття біржі"}


def log(msg: str):
    print(msg, file=sys.stderr)


def _get(url: str, **params) -> dict:
    import extras

    big = "option-chain" in url  # ланцюжок опціонів великий і швидко застаріває — не кешуємо
    return extras.nasdaq_json(url, params, ttl=0 if big else 12 * 3600)


def reports_on(day: date) -> list[dict]:
    """Великі компанії, що звітують цього дня."""
    rows = ((_get("https://api.nasdaq.com/api/calendar/earnings", date=f"{day:%Y-%m-%d}").get("data") or {}).get("rows")) or []
    out = []
    for r in rows:
        try:
            mcap = float(re.sub(r"[^\d.]", "", r.get("marketCap") or "0") or 0)
        except ValueError:
            continue
        if mcap >= MIN_MCAP:
            out.append({"sym": r["symbol"], "name": r.get("name", ""), "mcap": mcap, "time": r.get("time", ""),
                        "eps_fc": r.get("epsForecast", ""), "day": day})
    return sorted(out, key=lambda x: -x["mcap"])


def _f(x) -> float | None:
    try:
        return float(str(x).replace(",", ""))
    except (TypeError, ValueError):
        return None


def implied_move(sym: str, report_day: date) -> dict | None:
    """Стредл «на гроші» до найближчої експірації, що покриває реакцію на звіт (≥ наступного дня)."""
    j = _get(f"https://api.nasdaq.com/api/quote/{sym}/option-chain", assetclass="stocks", limit=200,
             fromdate=f"{report_day + timedelta(days=1):%Y-%m-%d}", todate=f"{report_day + timedelta(days=12):%Y-%m-%d}",
             excode="oprac", callput="callput", money="at", type="all")
    data = j.get("data") or {}
    m = re.search(r"\$([\d,.]+)", data.get("lastTrade") or "")
    price = _f(m.group(1)) if m else None
    rows = ((data.get("table") or {}).get("rows")) or []
    if not price or not rows:
        return None
    groups, cur = {}, None
    for r in rows:
        if r.get("expirygroup"):
            cur = r["expirygroup"]
            continue
        if cur and r.get("strike"):
            groups.setdefault(cur, []).append(r)
    for exp, rs in groups.items():
        try:
            exp_d = datetime.strptime(exp, "%B %d, %Y").date()
        except ValueError:
            continue
        if exp_d <= report_day:
            continue
        best = min(rs, key=lambda r: abs((_f(r["strike"]) or 0) - price))

        def mid(side):
            b, a, last = _f(best.get(f"{side}_Bid")), _f(best.get(f"{side}_Ask")), _f(best.get(f"{side}_Last"))
            return (b + a) / 2 if b and a else last
        c, p = mid("c"), mid("p")
        if c and p:
            return {"price": price, "expiry": exp_d, "move": round((c + p) / price * 100, 1), "strike": _f(best["strike"])}
    return None


def past_reactions(sym: str) -> list[float]:
    """Рух акції в день реакції на 4 останні звіти (більший із дня звіту та наступного)."""
    rows = (((_get(f"https://api.nasdaq.com/api/company/{sym}/earnings-surprise").get("data") or {})
             .get("earningsSurpriseTable") or {}).get("rows")) or []
    try:
        s = insights.daily(sym)
    except Exception as e:  # noqa: BLE001
        log(f"[earnings] {sym} daily: {str(e)[:80]}")
        return []
    idx = {d: i for i, (d, _) in enumerate(s)}
    out = []
    for r in rows[:4]:
        try:
            d = datetime.strptime(r["dateReported"], "%m/%d/%Y").date()
        except (KeyError, ValueError):
            continue
        cands = []
        for dd in (d, d + timedelta(days=1), d + timedelta(days=3)):
            i = idx.get(dd)
            if i:
                cands.append((s[i][1] / s[i - 1][1] - 1) * 100)
            if len(cands) == 2:
                break
        if cands:
            out.append(max(cands, key=abs))
    return out


_notes: dict = {}


def company_note(sym: str, name: str) -> dict:
    """Одне речення «що за компанія» і «на кого ще вплине звіт» (Haiku, кеш на запуск)."""
    if sym in _notes:
        return _notes[sym]
    prompt = (f"Company: {name} ({sym}). Answer ONLY JSON in Ukrainian, plain words for ordinary people: "
              '{"about": "<що робить компанія, одне коротке речення>", '
              '"impact": "<на які ще акції чи сектори зазвичай впливає її звіт і чому, одне речення>"}')
    d = {}
    try:
        raw = insights.claude(prompt, insights.FAST, 800)
        m = re.search(r"\{[\s\S]*\}", raw or "")
        d = json.loads(m.group(0)) if m else {}
        d = {k: v for k, v in d.items() if isinstance(v, str) and insights.looks_complete(v, 20)}
    except Exception as e:  # noqa: BLE001
        log(f"[earnings] note {sym}: {str(e)[:80]}")
    _notes[sym] = d
    return d


def short_name(name: str) -> str:
    return re.split(r",| Inc| Corporation| Corp| Ltd| Holdings| Company| Co\.", name)[0].strip()


def reaction_day(it: dict) -> date:
    """День, коли біржа реагує на звіт: до відкриття — той самий; після закриття / невідомо — наступний робочий."""
    d = it["day"]
    if it.get("time") == "time-pre-market":
        return d
    d = d + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def preview(items: list[dict]) -> tuple[str, dict]:
    """(текст поста, {sym: інформація для поста-результату})."""
    blocks, info = [], {}
    for it in items:
        sym, name = it["sym"], short_name(it["name"])
        when = {"time-pre-market": "до відкриття біржі (≈ до 15:30 Берлін)",
                "time-after-hours": "після закриття біржі (≈ після 22:00 Берлін)"}.get(it["time"], "час не вказано")
        lines = [f"🏢 <b>{html.escape(sym)} · {html.escape(name)}</b>", f"🕐 {it['day']:%d.%m}, {when}"]
        note = company_note(sym, it["name"])
        if note.get("about"):
            lines.append(f"Що за компанія: {html.escape(note['about'], quote=False)}")
        try:
            im = implied_move(sym, it["day"])
        except Exception as e:  # noqa: BLE001
            log(f"[earnings] {sym} options: {str(e)[:80]}")
            im = None
        try:
            pr = past_reactions(sym)
        except Exception as e:  # noqa: BLE001
            log(f"[earnings] {sym} history: {str(e)[:80]}")
            pr = []
        avg = sum(abs(x) for x in pr) / len(pr) if pr else None
        if im:
            dlr = f"{im['price'] * im['move'] / 100:,.0f}".replace(",", " ")
            px = f"{im['price']:,.2f}".replace(",", " ")
            lines.append(f"📏 <b>Очікуваний рух: ±{im['move']:.1f}%</b> (≈ ±${dlr} від ${px}) — стільки закладено "
                         f"в ціни опціонів, у будь-який бік.")
        if pr:
            lines.append("📊 Після 4 минулих звітів: " + ", ".join(f"{x:+.1f}%" for x in pr) + f" — у середньому ±{avg:.1f}%.")
        if im and avg:
            if im["move"] > avg * 1.25:
                lines.append("💡 Ринок чекає більшого руху, ніж зазвичай, — інвестори нервують перед цим звітом.")
            elif im["move"] < avg * 0.8:
                lines.append("💡 Ринок чекає меншого руху, ніж бувало, — якщо звіт здивує, реакція може бути сильнішою.")
            else:
                lines.append("💡 Ринок чекає звичайного для цієї акції розмаху.")
        if note.get("impact"):
            lines.append(f"🔗 {html.escape(note['impact'], quote=False)}")
        if it.get("eps_fc"):
            lines.append(f"Прогноз аналітиків: прибуток {html.escape(it['eps_fc'])} на акцію.")
        blocks.append("\n".join(lines))
        info[sym] = {"day": f"{reaction_day(it):%Y-%m-%d}", "move": im["move"] if im else None, "avg": avg,
                     "name": name}
    head = "📣 <b>ЗВІТ ВЕЛИКОЇ КОМПАНІЇ</b>" if len(items) == 1 else "📣 <b>ЗВІТИ ВЕЛИКИХ КОМПАНІЙ</b>"
    text = "\n\n".join([head] + blocks) + "\n\nНаступного дня покажемо, як акція зреагувала насправді.\n\n#звіти"
    return text, info


def preview_text(items: list[dict]) -> str:
    return preview(items)[0]


def result_text(sym: str, inf: dict) -> str | None:
    """Пост-результат: як акція зреагувала на звіт проти очікувань."""
    try:
        p, chg = quotes.quote(sym, ttl=0)
    except Exception as e:  # noqa: BLE001
        log(f"[earnings] result {sym}: {str(e)[:80]}")
        return None
    mv = inf.get("move")
    lines = [f"📣 <b>РЕЗУЛЬТАТ ЗВІТУ: {html.escape(sym)} {chg:+.1f}%</b>",
             f"{html.escape(inf.get('name') or sym)}: зараз ${p:,.2f}".replace(",", " ") + f" ({chg:+.1f}% від учорашнього закриття)."]
    if mv:
        cmp_ = ("більше, ніж чекали опціони" if abs(chg) > mv * 1.15 else
                "менше, ніж чекали опціони" if abs(chg) < mv * 0.85 else "приблизно як чекали опціони")
        lines.append(f"📏 Опціони закладали ±{mv:.1f}% — рух {cmp_}.")
    try:
        heads = [h["title"] for h in insights.news(sym)[:6]]
    except Exception:  # noqa: BLE001
        heads = []
    if heads:
        try:
            txt = insights.claude(
                f"{sym} stock moved {chg:+.1f}% after its earnings report. Headlines: {' | '.join(heads)}\n"
                "Поясни українською за 2 короткі речення простими словами, чому акція так зреагувала (лише з заголовків; "
                "якщо причини не видно — так і скажи). Без порад, без markdown.", insights.FAST, 800)
            if insights.looks_complete(txt):
                lines.append("📰 " + html.escape(txt.strip(), quote=False))
        except Exception as e:  # noqa: BLE001
            log(f"[earnings] result ai {sym}: {str(e)[:80]}")
    return "\n\n".join(lines) + "\n\n#звіти"


def upcoming(now: datetime | None = None) -> list[dict]:
    """Сьогоднішні звіти після закриття + звіти наступного робочого дня до відкриття (макс. 4 компанії)."""
    now = now or datetime.now(insights.NY)
    today = now.date()
    nxt = today + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    out = []
    try:
        out += [x for x in reports_on(today) if x["time"] != "time-pre-market"]
        out += [x for x in reports_on(nxt) if x["time"] != "time-after-hours"]
    except Exception as e:  # noqa: BLE001
        log(f"[earnings] calendar: {str(e)[:100]}")
    return sorted(out, key=lambda x: -x["mcap"])[:4]
