"""Картка з цінами (PNG) у стилі Y2K-постера: білий фон, рідкий хром, тонкі лінії, технічні підписи.

render(rows, gauges, subtitle, status) -> bytes
  rows   — [(назва, ціна, зміна %, [точки графіка за ~24 год])]
  gauges — [(назва, значення, мін, макс, підпис)]
title_png(path) — хромований заголовок для сайту.
"""

import io
import math
import os
import re
import sys
import time
import zipfile

import numpy as np
import requests
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage

W, H = 1200, 1240
UA = {"User-Agent": "Mozilla/5.0 (MarketPulseBot)"}
INK, PAPER, MID, LIGHT = (10, 10, 10), (250, 250, 248), (120, 120, 120), (215, 215, 212)

FONT_DIRS = ["/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/dejavu", os.path.expanduser("~/.fonts")]
_font_cache: dict = {}


def _font_path(bold: bool) -> str:
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    for d in FONT_DIRS:
        p = os.path.join(d, name)
        if os.path.exists(p):
            return p
    d = os.path.expanduser("~/.fonts")
    os.makedirs(d, exist_ok=True)
    url = "https://github.com/dejavu-fonts/dejavu-fonts/releases/download/version_2_37/dejavu-fonts-ttf-2.37.zip"
    z = zipfile.ZipFile(io.BytesIO(requests.get(url, headers=UA, timeout=60).content))
    for n in z.namelist():
        if n.endswith(("DejaVuSans.ttf", "DejaVuSans-Bold.ttf")):
            with open(os.path.join(d, os.path.basename(n)), "wb") as f:
                f.write(z.read(n))
    return os.path.join(d, name)


def font(size: int, bold: bool = False):
    key = (size, bold)
    if key not in _font_cache:
        _font_cache[key] = ImageFont.truetype(_font_path(bold), size)
    return _font_cache[key]


# ---------------------------------------------------------------- дані для графіків
YF = {"BTC": "BTC-USD", "ETH": "ETH-USD", "SOL": "SOL-USD", "XRP": "XRP-USD",
      "S&P 500": "^GSPC", "Nasdaq-100": "^NDX", "Золото": "GC=F", "Нафта": "CL=F"}
SPARKS: dict = {}


def spark(name: str) -> list[float]:
    """Погодинні ціни за останні ~24 год (Yahoo). Кешується на 5 хв."""
    sym = YF.get(name)
    if not sym:
        return []
    hit = SPARKS.get((name, sym))
    if hit and time.time() - hit[0] < 300:
        return hit[1]
    try:
        r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
                         params={"range": "5d", "interval": "1h"}, headers=UA, timeout=15)
        closes = r.json()["chart"]["result"][0]["indicators"]["quote"][0]["close"]
        pts = [c for c in closes if c is not None][-24:]
        SPARKS[(name, sym)] = (time.time(), pts)
        return pts
    except Exception as e:  # noqa: BLE001
        print(f"[card] spark {name}: {e}", file=sys.stderr)
        return []


# ---------------------------------------------------------------- рідкий хром
def _text_mask(text: str, size: int, pad: int = 40, slant: float = 0.18, warp: float = 8.0):
    f = font(size, True)
    l, t, r, b = f.getbbox(text)
    w, h = r - l + pad * 2, b - t + pad * 2
    m = Image.new("L", (w, h), 0)
    ImageDraw.Draw(m).text((pad - l, pad - t), text, font=f, fill=255)
    m = m.transform((w + int(h * slant), h), Image.AFFINE, (1, slant, 0, 0, 1, 0), resample=Image.BICUBIC)
    a = np.asarray(m, np.float32) / 255
    if warp:
        yy, xx = np.mgrid[0:a.shape[0], 0:a.shape[1]].astype(np.float32)
        a = ndimage.map_coordinates(a, [yy + warp * np.sin(xx / a.shape[1] * math.pi * 2.2), xx], order=1)
    a = ndimage.gaussian_filter(a, size * 0.035)
    return (a > 0.45).astype(np.float32)


def _chrome(mask, outline: int = 5):
    """Монохромний рідкий хром з чорним контуром. Повертає (сірий 0..1, альфа 0..1)."""
    d = ndimage.gaussian_filter(ndimage.distance_transform_edt(mask > 0.5), 2.5)
    rad = max(float(d.max()), 1.0)
    dn = np.clip(d / rad, 0, 1)
    hgt = ndimage.gaussian_filter(np.sqrt(1 - (1 - dn) ** 2) * rad * 0.9, 2.0)
    gy, gx = np.gradient(hgt)
    nx, ny, nz = -gx, -gy, np.ones_like(hgt)
    n = np.sqrt(nx ** 2 + ny ** 2 + nz ** 2)
    nx, ny, nz = nx / n, ny / n, nz / n
    rx, ry, rz = 2 * nz * nx, 2 * nz * ny, 2 * nz * nz - 1
    t = -ry
    col = np.where(t > 0.08, 0.97 - 0.15 * np.clip(t - 0.6, 0, 1), 0.08 + 0.75 * np.clip(-t - 0.1, 0, 1) ** 0.9)
    col = col * (1 - 0.95 * np.exp(-((t - 0.04) / 0.13) ** 2))
    col = col * (1 - 0.5 * np.exp(-((t - 0.45) / 0.05) ** 2))
    col = col * (1 - 0.6 * np.exp(-((rx - 0.55) / 0.08) ** 2))
    col = col + 0.6 * np.clip(rx * -0.35 + ry * -0.55 + rz * 0.75, 0, 1) ** 60
    col = col * (1 - 0.55 * (1 - nz) ** 3)
    dil = ndimage.gaussian_filter(ndimage.binary_dilation(mask > 0.5, iterations=outline).astype(np.float32), 0.7)
    a = ndimage.gaussian_filter((mask > 0.5).astype(np.float32), 0.8)
    gray = np.clip(col * a, 0, 1)  # поза формою — чорний контур
    return gray, np.clip(dil, 0, 1)


ASSET_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")


def chrome_word(text: str, size: int) -> Image.Image:
    # готовий 3D-рендер (Blender) — чистіший за процедурний хром
    p = os.path.join(ASSET_DIR, f"chrome_{text.lower()}.png")
    if os.path.exists(p):
        return Image.open(p).convert("RGBA")
    gray, alpha = _chrome(_text_mask(text, size))
    rgba = np.dstack([gray * 255] * 3 + [alpha * 255]).astype(np.uint8)
    im = Image.fromarray(rgba, "RGBA")
    return im.crop(im.getbbox())


def title_png(path: str, text: str = "FGUIDE"):
    chrome_word(text, 220).save(path, optimize=True)


# ---------------------------------------------------------------- дрібна графіка постера
def star(d: ImageDraw.ImageDraw, c, r, fill=INK):
    x, y = c
    pts = []
    for i in range(8):
        ang = math.pi / 4 * i - math.pi / 2
        rr = r if i % 2 == 0 else r * 0.18
        pts.append((x + rr * math.cos(ang), y + rr * math.sin(ang)))
    d.polygon(pts, fill=fill)


def globe(d: ImageDraw.ImageDraw, c, r, width=1):
    x, y = c
    d.ellipse((x - r, y - r, x + r, y + r), outline=INK, width=width)
    for k in (0.35, 0.7):
        d.ellipse((x - r * k, y - r, x + r * k, y + r), outline=INK, width=width)
        d.ellipse((x - r, y - r * k, x + r, y + r * k), outline=INK, width=width)
    d.line((x - r, y, x + r, y), fill=INK, width=width)
    d.line((x, y - r, x, y + r), fill=INK, width=width)


def crosshair(d, c, r):
    x, y = c
    d.ellipse((x - r, y - r, x + r, y + r), outline=INK, width=2)
    d.ellipse((x - 3, y - 3, x + 3, y + 3), fill=INK)
    d.line((x - r - 6, y, x + r + 6, y), fill=INK, width=1)
    d.line((x, y - r - 6, x, y + r + 6), fill=INK, width=1)


def barcode(d, box, seed=7):
    x0, y0, x1, y1 = box
    x, k = x0, seed
    while x < x1:
        k = (k * 1103515245 + 12345) & 0x7FFFFFFF
        w = 1 + k % 4
        if (k >> 5) % 3:
            d.rectangle((x, y0, min(x + w - 1, x1), y1), fill=INK)
        x += w + 1 + (k >> 9) % 3


def fmt_price(p: float) -> str:
    if p >= 1000:
        return f"{p:,.0f}".replace(",", " ")
    return f"{p:,.2f}" if p >= 1 else f"{p:.4f}"


def sparkline(img: Image.Image, box, pts):
    if len(pts) < 2:
        return
    x0, y0, x1, y1 = box
    lo, hi = min(pts), max(pts)
    rng = (hi - lo) or 1
    xy = [(x0 + (x1 - x0) * i / (len(pts) - 1), y1 - (y1 - y0) * (p - lo) / rng) for i, p in enumerate(pts)]
    d = ImageDraw.Draw(img)
    # штрихування під лінією
    fill = Image.new("L", img.size, 0)
    ImageDraw.Draw(fill).polygon(xy + [(x1, y1), (x0, y1)], fill=255)
    hatch = Image.new("L", img.size, 0)
    hd = ImageDraw.Draw(hatch)
    for k in range(x0 - (y1 - y0), x1, 7):
        hd.line((k, y1, k + (y1 - y0), y0), fill=255, width=1)
    mask = Image.fromarray(np.minimum(np.asarray(fill), np.asarray(hatch)))
    img.paste(LIGHT, (0, 0), mask)
    d.line(xy, fill=INK, width=3, joint="curve")
    ex, ey = xy[-1]
    d.ellipse((ex - 6, ey - 6, ex + 6, ey + 6), fill=PAPER, outline=INK, width=3)


def tile(img, box, idx, name, price, chg, pts):
    d = ImageDraw.Draw(img)
    x0, y0, x1, y1 = box
    d.rectangle(box, outline=INK, width=2)
    usd = name not in ("S&P 500", "Nasdaq-100", "Dow", "DXY", "VIX")
    d.text((x0 + 20, y0 + 16), f"{idx:02d}", font=font(15), fill=MID)
    d.text((x0 + 54, y0 + 14), name.upper(), font=font(19, True), fill=INK)
    d.text((x0 + 20, y0 + 48), ("$" if usd else "") + fmt_price(price), font=font(40, True), fill=INK)
    up = chg >= 0.05
    down = chg <= -0.05
    txt = f"{'▲' if up else '▼' if down else '■'} {chg:+.2f}%"
    tw = d.textlength(txt, font=font(20, True))
    px, py = x0 + 20, y1 - 46
    if down:  # падіння — чорна плашка, зростання — контур
        d.rectangle((px, py, px + tw + 20, py + 30), fill=INK)
        d.text((px + 10, py + 3), txt, font=font(20, True), fill=PAPER)
    else:
        d.rectangle((px, py, px + tw + 20, py + 30), outline=INK, width=2)
        d.text((px + 10, py + 3), txt, font=font(20, True), fill=INK)
    sparkline(img, (x0 + 290, y0 + 26, x1 - 22, y1 - 22), pts)


def gauge(d, box, title, value, lo, hi, label, invert=False, lang="uk"):
    x0, y0, x1, _ = box
    d.text((x0, y0), title.upper(), font=font(15, True), fill=INK)
    vt = f"{value:.0f}" if hi > 60 else f"{value:.1f}"
    d.text((x0, y0 + 24), vt, font=font(36, True), fill=INK)
    d.text((x0 + d.textlength(vt, font=font(36, True)) + 12, y0 + 40), label.upper(), font=font(14), fill=MID)
    by = y0 + 88
    d.rectangle((x0, by, x1, by + 12), outline=INK, width=2)
    t = min(max((value - lo) / (hi - lo), 0), 1)
    d.rectangle((x0, by, x0 + (x1 - x0) * t, by + 12), fill=INK)
    for k in range(1, 10):  # поділки
        xx = x0 + (x1 - x0) * k / 10
        d.line((xx, by + 14, xx, by + 20), fill=INK, width=1)
    lt, rt = SCALE[lang][1 if invert else 0]
    d.text((x0, by + 22), lt, font=font(12), fill=MID)
    d.text((x1 - d.textlength(rt, font=font(12)), by + 22), rt, font=font(12), fill=MID)


SCALE = {"uk": (("СТРАХ", "ЖАДІБНІСТЬ"), ("СПОКІЙ", "ПАНІКА")), "en": (("FEAR", "GREED"), ("CALM", "PANIC"))}
TXT = {
    "uk": {"tag": "ЦІНИ · ГРАФІКИ ЗА 24 ГОДИНИ · ІНДЕКСИ СТРАХУ", "foot": "НЕ ФІНПОРАДА · ДАНІ: YAHOO, COINGECKO, CNN, ALTERNATIVE.ME"},
    "en": {"tag": "PRICES · 24H CHARTS · FEAR INDEXES", "foot": "NOT FINANCIAL ADVICE · DATA: YAHOO, COINGECKO, CNN, ALTERNATIVE.ME"},
}
EN = {"Страх/жадібність · крипта": "Fear/greed · crypto", "Страх/жадібність · акції": "Fear/greed · stocks",
      "екстремальний страх": "extreme fear", "страх": "fear", "нейтрально": "neutral", "жадібність": "greed",
      "екстремальна жадібність": "extreme greed", "спокій": "calm", "норма": "normal",
      "підвищена тривога": "elevated", "паніка": "panic", "Золото": "Gold", "Нафта": "Oil", "Срібло": "Silver"}


def tr(s: str, lang: str) -> str:
    return EN.get(s, s) if lang == "en" else s


def render(rows, gauges, subtitle: str, status: str = "", lang: str = "uk") -> bytes:
    n_rows = max(1, math.ceil(len(rows[:8]) / 2))
    H = 1240 - (4 - n_rows) * 166
    img = Image.new("RGB", (W, H), PAPER)
    d = ImageDraw.Draw(img)
    M = 48
    # шапка
    globe(d, (M + 18, 52), 17)
    d.text((M + 48, 34), "FGUIDE BOT", font=font(15, True), fill=INK)
    d.text((M + 48, 54), "CRYPTO // STOCKS // MACRO", font=font(13), fill=INK)
    star(d, (W // 2 - 150, 52), 14)
    d.text((W // 2 - 120, 34), "LIVE MARKET DATA", font=font(15, True), fill=INK)
    d.text((W // 2 - 120, 54), subtitle.upper(), font=font(13), fill=INK)
    st = re.sub(r"^[^\wА-Яа-яІіЇїЄєҐґ]+", "", status).strip().upper()
    d.text((W - M - 260, 34), "001", font=font(15, True), fill=INK)
    d.text((W - M - 260, 54), st[:34], font=font(13), fill=INK)
    star(d, (W - M - 14, 52), 16)
    d.line((M, 92, W - M, 92), fill=INK, width=2)

    # хромований заголовок
    word = chrome_word("FGUIDE", 220)
    scale = min((W - 2 * M - 20) / word.width, 170 / word.height)
    word = word.resize((int(word.width * scale), int(word.height * scale)), Image.LANCZOS)
    wx = (W - word.width) // 2
    img.paste(word, (wx, 112), word)
    d = ImageDraw.Draw(img)
    ty = 112 + word.height + 16
    tag = TXT[lang]["tag"]
    d.text(((W - d.textlength(tag, font=font(20, True))) / 2, ty), tag, font=font(20, True), fill=INK)
    iy = ty + 46
    crosshair(d, (W // 2 - 230, iy), 10)
    globe(d, (W // 2 - 170, iy), 11)
    barcode(d, (W // 2 - 130, iy - 11, W // 2 - 10, iy + 11))
    star(d, (W // 2 + 30, iy), 11)
    d.text((W // 2 + 60, iy - 12), "Y2K", font=font(20, True), fill=INK)
    d.ellipse((W // 2 + 120, iy - 9, W // 2 + 170, iy + 9), outline=INK, width=2)
    crosshair(d, (W // 2 + 220, iy), 10)

    # плитки активів
    top = iy + 36
    d.line((M, top, W - M, top), fill=INK, width=2)
    cols, gap = 2, 20
    tw = (W - 2 * M - gap) // 2
    th = 150
    y = top + 22
    for i, (name, price, chg, pts) in enumerate(rows[:8]):
        cx = M + (i % cols) * (tw + gap)
        cy = y + (i // cols) * (th + 16)
        tile(img, (cx, cy, cx + tw, cy + th), i + 1, tr(name, lang), price, chg, pts)
    d = ImageDraw.Draw(img)

    # шкали настрою
    gy = y + n_rows * (th + 16) + 8
    d.line((M, gy, W - M, gy), fill=INK, width=2)
    if gauges:
        gw = (W - 2 * M - 40 * (len(gauges) - 1)) // len(gauges)
        for i, (title, value, lo, hi, label) in enumerate(gauges):
            gx = M + i * (gw + 40)
            gauge(d, (gx, gy + 20, gx + gw, gy + 140), tr(title, lang), value, lo, hi, tr(label, lang),
                  invert=title.startswith("VIX"), lang=lang)
    # підвал
    fy = H - 44
    d.line((M, fy - 14, W - M, fy - 14), fill=INK, width=1)
    for k in range(5):
        star(d, (M + 10 + k * 22, fy + 8), 7 if k % 2 == 0 else 5)
    d.text((M + 130, fy), TXT[lang]["foot"], font=font(12), fill=INK)
    barcode(d, (W - M - 180, fy, W - M, fy + 16), seed=13)

    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()
