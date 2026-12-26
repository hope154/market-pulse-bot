"""Інсайдерські купівлі (SEC Form 4): директори й топменеджери великих компаній купують акції на біржі за власні гроші.
Продажі не беремо — їх багато і вони часто плановані; купівля на великі суми — рідкісний і сильний сигнал."""

import html
import re
import sys
import time
import xml.etree.ElementTree as ET

import requests

SEC_UA = {"User-Agent": "FGuide market bot hope154@users.noreply.github.com", "Accept-Encoding": "gzip, deflate"}
MIN_USD = 500_000
WATCH = ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "AVGO", "BRK-B", "JPM", "LLY", "V", "UNH", "XOM", "MA",
         "COST", "HD", "PG", "JNJ", "NFLX", "ORCL", "BAC", "ABBV", "CRM", "AMD", "KO", "PLTR", "CVX", "WMT", "PEP",
         "INTC", "DIS", "MU", "COIN", "MSTR", "BA", "GS", "MS", "CAT", "UBER"]
_cik: dict = {}


def log(msg: str):
    print(msg, file=sys.stderr)


KNOWN_CIK = {"AAPL": 320193, "MSFT": 789019, "NVDA": 1045810, "AMZN": 1018724, "GOOGL": 1652044, "META": 1326801,
             "TSLA": 1318605, "AVGO": 1730168, "BRK-B": 1067983, "JPM": 19617, "LLY": 59478, "V": 1403161,
             "UNH": 731766, "XOM": 34088, "MA": 1141391, "COST": 909832, "HD": 354950, "PG": 80424, "JNJ": 200406,
             "NFLX": 1065280, "ORCL": 1341439, "BAC": 70858, "ABBV": 1551152, "CRM": 1108524, "AMD": 2488,
             "KO": 21344, "PLTR": 1321655, "CVX": 93410, "WMT": 104169, "PEP": 77476, "INTC": 50863, "DIS": 1744489,
             "MU": 723125, "COIN": 1679788, "MSTR": 1050446, "BA": 12927, "GS": 886982, "MS": 895421, "CAT": 18230,
             "UBER": 1543151}


def _json(url: str):
    r = requests.get(url, headers=SEC_UA, timeout=(5, 20))
    if r.status_code != 200 or "json" not in r.headers.get("Content-Type", ""):
        raise RuntimeError(f"SEC HTTP {r.status_code} ({r.headers.get('Content-Type', '?')[:30]}): {r.text[:80]!r}")
    return r.json()


def _ciks() -> dict:
    if not _cik:
        _cik.update(KNOWN_CIK)  # не залежимо від великого файлу SEC, який часто блокується
    return _cik


def _v(el, path):
    x = el.find(path)
    return x.text.strip() if x is not None and x.text else ""


def parse_form4(xml_text: str) -> dict | None:
    xml_text = re.sub(r"<script[^>]*/>", "", xml_text)
    root = ET.fromstring(xml_text)
    buys = 0.0
    shares = 0.0
    for t in root.iter("nonDerivativeTransaction"):
        if _v(t, "transactionCoding/transactionCode") != "P":
            continue
        try:
            n = float(_v(t, "transactionAmounts/transactionShares/value") or 0)
            p = float(_v(t, "transactionAmounts/transactionPricePerShare/value") or 0)
        except ValueError:
            continue
        buys += n * p
        shares += n
    if buys <= 0:
        return None
    rel = root.find("reportingOwner/reportingOwnerRelationship")
    title = _v(rel, "officerTitle") if rel is not None else ""
    if not title and rel is not None:
        title = "директор" if _v(rel, "isDirector") in ("1", "true") else ("власник 10%+" if _v(rel, "isTenPercentOwner") in ("1", "true") else "")
    return {"who": _v(root, "reportingOwner/reportingOwnerId/rptOwnerName"), "title": title,
            "sym": _v(root, "issuer/issuerTradingSymbol"), "company": _v(root, "issuer/issuerName"),
            "usd": buys, "shares": shares, "price": buys / shares if shares else 0,
            "date": _v(root, "periodOfReport")}


def new_buys(seen: set, since_days: int = 3) -> list[dict]:
    """Нові купівлі (ще не показані) серед великих компаній. seen — номери поданих звітів, уже перевірених."""
    out = []
    fails = 0
    ciks = _ciks()
    cutoff = time.strftime("%Y-%m-%d", time.gmtime(time.time() - since_days * 86400))
    for sym in WATCH:
        cik = ciks.get(sym.replace("-", "."), ciks.get(sym))
        if not cik:
            continue
        try:
            r = _json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")["filings"]["recent"]
        except Exception as e:  # noqa: BLE001
            log(f"[insiders] {sym}: {str(e)[:160]}")
            fails += 1
            if fails >= 3:
                log("[insiders] SEC не відповідає — беру OpenInsider")
                try:
                    return out + openinsider_buys(seen, since_days)
                except Exception as e2:  # noqa: BLE001
                    log(f"[insiders] OpenInsider: {str(e2)[:120]}")
                break
            continue
        time.sleep(0.15)  # SEC: не більше 10 запитів на секунду
        for i, form in enumerate(r["form"]):
            if r["filingDate"][i] < cutoff:
                break
            acc = r["accessionNumber"][i]
            if form != "4" or acc in seen:
                continue
            seen.add(acc)
            doc = r["primaryDocument"][i].split("/")[-1]
            url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{doc}"
            try:
                x = requests.get(url, headers=SEC_UA, timeout=20).text
                time.sleep(0.15)
                b = parse_form4(x)
            except Exception as e:  # noqa: BLE001
                log(f"[insiders] {sym} {acc}: {str(e)[:80]}")
                continue
            if b and b["usd"] >= MIN_USD:
                b["sym"] = b["sym"] or sym
                b["url"] = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/"
                out.append(b)
    return out


def openinsider_buys(seen: set, since_days: int = 3) -> list[dict]:
    """Запасне джерело, коли SEC блокує сервер: OpenInsider (ті самі Form 4), лише купівлі на біржі (P - Purchase)."""
    import re as _re
    r = requests.get("http://openinsider.com/screener", params={"fd": since_days, "xp": 1, "vl": MIN_USD // 1000, "cnt": 200},
                     headers={"User-Agent": SEC_UA["User-Agent"]}, timeout=25)
    m = _re.search(r'<table[^>]*class="tinytable"[^>]*>(.*?)</table>', r.text, _re.S)
    if not m:
        raise RuntimeError(f"OpenInsider: немає таблиці (HTTP {r.status_code})")
    cell = lambda c: html.unescape(_re.sub(r"<[^>]+>", "", c)).strip()  # noqa: E731
    num = lambda x: float(_re.sub(r"[^\d.\-]", "", x) or 0)  # noqa: E731
    watch = {w.replace("-", ".") for w in WATCH} | set(WATCH)
    out = []
    for row in _re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(1), _re.S)[1:]:
        c = [cell(x) for x in _re.findall(r"<td[^>]*>(.*?)</td>", row, _re.S)]
        if len(c) < 13 or not c[7].startswith("P"):
            continue
        sym = c[3].split(">")[-1].strip()
        key = f"oi:{sym}:{c[5]}:{c[2]}:{c[9]}"
        if sym not in watch or key in seen:
            continue
        seen.add(key)
        usd = abs(num(c[12]))
        if usd < MIN_USD:
            continue
        out.append({"sym": sym, "company": c[4], "who": c[5], "title": c[6], "shares": abs(num(c[9])), "price": num(c[8]),
                    "usd": usd, "date": c[2], "url": f"http://openinsider.com/{sym}"})
    return out


def _n(x: float) -> str:
    return f"{x:,.0f}".replace(",", " ")


def post_text(b: dict) -> str:
    who = html.escape(b["who"].title())
    title = f" ({html.escape(b['title'])})" if b.get("title") else ""
    usd = f"${b['usd'] / 1e6:.1f} млн" if b["usd"] >= 1e6 else f"${b['usd'] / 1e3:.0f} тис."
    return (f"🕵️ <b>ІНСАЙДЕР КУПУЄ: {html.escape(b['sym'])}</b>\n\n"
            f"{who}{title} купив {_n(b['shares'])} акцій {html.escape(b['company'].title())} "
            f"на {usd} (≈ ${b['price']:.2f} за акцію), {b['date'][8:10]}.{b['date'][5:7]}.\n\n"
            + "Купівля власними грошима на біржі — рідкісний сигнал: люди всередині компанії вважають акцію недооціненою. "
              "Це не гарантія росту.\n\n"
            + (f'<a href="{b["url"]}">Звіт у SEC (Form 4)</a>' if "sec.gov" in b["url"] else f'<a href="{b["url"]}">Угоди інсайдерів (OpenInsider, дані SEC Form 4)</a>')
            + "\n\n#інсайдери #акції")
