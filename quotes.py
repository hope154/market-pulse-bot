"""Котирування для особистих списків, алертів і портфеля (Yahoo Finance).

resolve("btc") -> ("BTC-USD", "BTC"); quote("NVDA") -> (ціна, зміна % від учорашнього закриття).
"""

import sys
import time

import requests

UA = {"User-Agent": "Mozilla/5.0 (MarketPulseBot)"}

ALIASES = {
    "BTC": "BTC-USD", "BITCOIN": "BTC-USD", "БІТКОЇН": "BTC-USD",
    "ETH": "ETH-USD", "ETHEREUM": "ETH-USD", "SOL": "SOL-USD", "XRP": "XRP-USD",
    "BNB": "BNB-USD", "DOGE": "DOGE-USD", "ADA": "ADA-USD", "TON": "TON11419-USD", "TRX": "TRX-USD",
    "GOLD": "GC=F", "ЗОЛОТО": "GC=F", "XAU": "GC=F", "SILVER": "SI=F", "СРІБЛО": "SI=F",
    "OIL": "CL=F", "НАФТА": "CL=F", "WTI": "CL=F", "BRENT": "BZ=F",
    "SPX": "ES=F", "S&P": "ES=F", "S&P500": "ES=F", "SP500": "ES=F", "ES": "ES=F",
    "NASDAQ": "NQ=F", "NDX": "NQ=F", "NQ": "NQ=F", "DOW": "YM=F", "DXY": "DX-Y.NYB", "VIX": "^VIX",
}
NAMES = {  # символ -> (укр, англ)
    "GC=F": ("Золото", "Gold"), "SI=F": ("Срібло", "Silver"), "CL=F": ("Нафта", "Oil"), "BZ=F": ("Brent", "Brent"),
    "ES=F": ("S&P 500", "S&P 500"), "NQ=F": ("Nasdaq-100", "Nasdaq-100"), "YM=F": ("Dow", "Dow"),
    "DX-Y.NYB": ("DXY", "DXY"), "^VIX": ("VIX", "VIX"), "TON11419-USD": ("TON", "TON"),
}
NO_DOLLAR = {"ES=F", "NQ=F", "YM=F", "DX-Y.NYB", "^VIX"}
DEFAULT = ["BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD", "ES=F", "NQ=F", "GC=F", "CL=F"]
_cache: dict = {}


def label(sym: str, lang: str = "uk") -> str:
    if sym in NAMES:
        return NAMES[sym][0 if lang == "uk" else 1]
    return sym.replace("-USD", "")


CG_IDS = {"BTC-USD": "bitcoin", "ETH-USD": "ethereum", "SOL-USD": "solana", "XRP-USD": "ripple", "BNB-USD": "binancecoin",
          "DOGE-USD": "dogecoin", "ADA-USD": "cardano", "TON11419-USD": "the-open-network", "AVAX-USD": "avalanche-2",
          "LINK-USD": "chainlink", "DOT-USD": "polkadot", "LTC-USD": "litecoin", "TRX-USD": "tron"}


def quote(sym: str, ttl: int = 60):
    """(ціна, зміна %). Yahoo; для крипти запасне джерело — CoinGecko. Кеш на ttl секунд."""
    hit = _cache.get(sym)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        return _quote_yahoo(sym)
    except Exception as e:  # noqa: BLE001
        cg = CG_IDS.get(sym)
        if not cg:
            raise
        print(f"[quotes] Yahoo {sym}: {str(e)[:60]} — беру CoinGecko", file=sys.stderr)
        j = requests.get("https://api.coingecko.com/api/v3/simple/price",
                         params={"ids": cg, "vs_currencies": "usd", "include_24hr_change": "true"}, headers=UA, timeout=15).json()
        val = (float(j[cg]["usd"]), float(j[cg].get("usd_24h_change") or 0.0))
        _cache[sym] = (time.time(), val)
        return val


def _quote_yahoo(sym: str):
    r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
                     params={"range": "1d", "interval": "5m"}, headers=UA, timeout=15)
    meta = r.json()["chart"]["result"][0]["meta"]
    price = float(meta["regularMarketPrice"])
    prev = meta.get("chartPreviousClose") or meta.get("previousClose")
    val = (price, (price / prev - 1) * 100 if prev else 0.0)
    _cache[sym] = (time.time(), val)
    return val


def resolve(text: str):
    """Текст користувача -> (символ Yahoo, назва) або None."""
    t = text.strip().upper().lstrip("$")
    if not t or len(t) > 20:
        return None
    for cand in [ALIASES.get(t, t)] + ([t + "-USD"] if "-" not in t and "=" not in t else []):
        try:
            quote(cand)
            return cand, label(cand)
        except Exception as e:  # noqa: BLE001
            print(f"[quotes] {cand}: {str(e)[:80]}", file=sys.stderr)
    return None


def fmt(p: float) -> str:
    if p >= 1000:
        return f"{p:,.0f}".replace(",", " ")
    return f"{p:,.2f}" if p >= 1 else f"{p:.4f}"


def money(sym: str, p: float) -> str:
    return ("" if sym in NO_DOLLAR else "$") + fmt(p)
