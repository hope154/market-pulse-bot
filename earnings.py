"""Анонси звітів великих компаній: скільки руху закладено в опціони (стредл) і як акція реагувала раніше.
Дані — безплатні API Nasdaq (календар звітів, ланцюжок опціонів, історія звітів) і Yahoo (ціни)."""

import html
import re
import sys
import time
from datetime import date, datetime, timedelta

import requests

import insights
import quotes

UA = {**insights.UA, "Accept": "application/json"}
MIN_MCAP = 100e9  # лише великі компанії (від $100 млрд)
WHEN_UK = {"time-pre-market": "до відкриття біржі", "time-after-hours": "після закриття біржі"}


def log(msg: str):
    print(msg, file=sys.stderr)


def _get(url: str, **params) -> dict:
    return requests.get(url, params=params, headers=UA, timeout=20).json()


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


def preview_text(items: list[dict]) -> str:
    parts = ["📣 <b>ЗВІТИ ВЕЛИКИХ КОМПАНІЙ</b>"]
    for it in items:
        sym = it["sym"]
        name = html.escape(it["name"].split(" Inc")[0].split(" Corporation")[0].split(",")[0])
        when = WHEN_UK.get(it["time"], "час не вказано")
        head = f"<b>{html.escape(sym)}</b> · {name} — {it['day']:%d.%m}, {when}"
        lines = [head]
        try:
            im = implied_move(sym, it["day"])
        except Exception as e:  # noqa: BLE001
            log(f"[earnings] {sym} options: {str(e)[:80]}")
            im = None
        if im:
            lines.append(f"Опціони закладають рух ±{im['move']:.1f}% (≈ ±${im['price'] * im['move'] / 100:,.0f} від ${im['price']:,.2f})")
        try:
            pr = past_reactions(sym)
        except Exception as e:  # noqa: BLE001
            log(f"[earnings] {sym} history: {str(e)[:80]}")
            pr = []
        if pr:
            avg = sum(abs(x) for x in pr) / len(pr)
            lines.append("Минулі звіти: " + ", ".join(f"{x:+.1f}%" for x in pr) + f" (у середньому ±{avg:.1f}%)")
            if im:
                if im["move"] > avg * 1.25:
                    lines.append("Цього разу ринок чекає більшого руху, ніж зазвичай.")
                elif im["move"] < avg * 0.8:
                    lines.append("Ринок закладає менший рух, ніж бував раніше — сюрприз може рухнути сильніше.")
        if it.get("eps_fc"):
            lines.append(f"Прогноз прибутку на акцію: {html.escape(it['eps_fc'])}")
        parts.append("\n".join(lines))
    parts.append("<i>«Закладений рух» — ціна опціонів-стредлу: ринок платить за рух приблизно такого розміру "
                 "в будь-який бік. Це не прогноз напрямку.</i>")
    return "\n\n".join(parts) + "\n\n#звіти"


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
