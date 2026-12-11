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


def _ciks() -> dict:
    if not _cik:
        j = requests.get("https://www.sec.gov/files/company_tickers.json", headers=SEC_UA, timeout=30).json()
        for v in j.values():
            _cik[v["ticker"].upper()] = int(v["cik_str"])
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
    ciks = _ciks()
    cutoff = time.strftime("%Y-%m-%d", time.gmtime(time.time() - since_days * 86400))
    for sym in WATCH:
        cik = ciks.get(sym.replace("-", "."), ciks.get(sym))
        if not cik:
            continue
        try:
            r = requests.get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", headers=SEC_UA, timeout=20).json()["filings"]["recent"]
        except Exception as e:  # noqa: BLE001
            log(f"[insiders] {sym}: {str(e)[:80]}")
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
            + f'<a href="{b["url"]}">Звіт у SEC (Form 4)</a>\n\n#інсайдери #акції')
