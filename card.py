"""Chrome-картка з цінами (PNG) для закріпленої панелі і команди /prices.

render(rows, gauges, subtitle) -> bytes
  rows   — [(назва, ціна, зміна %, [точки графіка за ~24 год])]
  gauges — [(назва, значення, мін, макс, підпис)]
"""

import io
import re
import os
import sys
import time
import zipfile

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 1200, 1024
UA = {"User-Agent": "Mozilla/5.0 (MarketPulseBot)"}
GREEN, RED, GREY = (62, 240, 150), (255, 84, 112), (170, 180, 196)

FONT_DIRS = ["/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/dejavu", os.path.expanduser("~/.fonts")]
_font_cache: dict = {}


def _font_path(bold: bool) -> str:
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    for d in FONT_DIRS:
        p = os.path.join(d, name)
        if os.path.exists(p):
            return p
    # на всяк випадок — завантажити DejaVu (кирилиця)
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
    """Погодинні ціни за останні ~24 год (Yahoo). Кешується на час запуску (5 хв)."""
    sym = YF.get(name)
    if not sym:
        return []
    hit = SPARKS.get(name)
    if hit and time.time() - hit[0] < 300:
        return hit[1]
    try:
        r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
                         params={"range": "5d", "interval": "1h"}, headers=UA, timeout=15)
        closes = r.json()["chart"]["result"][0]["indicators"]["quote"][0]["close"]
        pts = [c for c in closes if c is not None]
        SPARKS[name] = (time.time(), pts[-24:])
        return pts[-24:]
    except Exception as e:  # noqa: BLE001
        print(f"[card] spark {name}: {e}", file=sys.stderr)
        return []


# ---------------------------------------------------------------- малювання
def _vgrad(w, h, stops):
    """Вертикальний градієнт: stops = [(0..1, (r,g,b)), ...]."""
    img = Image.new("RGB", (1, h))
    px = img.load()
    for y in range(h):
        t = y / max(h - 1, 1)
        for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
            if t0 <= t <= t1:
                k = (t - t0) / max(t1 - t0, 1e-6)
                px[0, y] = tuple(int(c0[i] + (c1[i] - c0[i]) * k) for i in range(3))
                break
    return img.resize((w, h))


CHROME = [(0, (255, 255, 255)), (0.38, (196, 204, 218)), (0.5, (98, 108, 128)),
          (0.56, (225, 231, 240)), (1, (150, 160, 178))]


def chrome_text(base: Image.Image, xy, text, fnt, glow=(120, 170, 255)):
    x, y = xy
    l, t, r, b = fnt.getbbox(text)
    w, h = r + 8, b + 8
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).text((4, 4), text, font=fnt, fill=255)
    # світіння
    g = Image.new("RGBA", (w + 40, h + 40), glow + (0,))
    gm = Image.new("L", (w + 40, h + 40), 0)
    gm.paste(mask, (20, 20))
    gm = gm.filter(ImageFilter.GaussianBlur(10)).point(lambda v: int(v * 0.55))
    g.putalpha(gm)
    base.alpha_composite(g, (x - 24, y - 24))
    # тінь-обвідка
    shadow = Image.new("RGBA", (w, h), (20, 24, 34, 255))
    base.paste(shadow, (x - 4 + 2, y - 4 + 3), mask)
    grad = _vgrad(w, h, CHROME).convert("RGBA")
    base.paste(grad, (x - 4, y - 4), mask)


def chrome_frame(base: Image.Image, box, radius=22, width=3):
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    mask = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(mask)
    d.rounded_rectangle((0, 0, w - 1, h - 1), radius, fill=255)
    d.rounded_rectangle((width, width, w - 1 - width, h - 1 - width), radius - width, fill=0)
    grad = _vgrad(w, h, [(0, (240, 244, 250)), (0.45, (110, 120, 140)), (0.55, (70, 78, 96)), (1, (200, 208, 222))])
    base.paste(grad.convert("RGBA"), (x0, y0), mask)


def glass(base: Image.Image, box, radius=22):
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    layer = _vgrad(w, h, [(0, (36, 44, 64)), (0.5, (20, 25, 38)), (1, (14, 18, 28))]).convert("RGBA")
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius, fill=235)
    base.paste(layer, (x0, y0), mask)
    # відблиск зверху
    hl = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(hl).rounded_rectangle((6, 6, w - 7, h // 2), radius - 6, fill=(255, 255, 255, 7))
    base.alpha_composite(hl, (x0, y0))


def fmt_price(p: float) -> str:
    if p >= 1000:
        return f"{p:,.0f}".replace(",", " ")
    return f"{p:,.2f}" if p >= 1 else f"{p:.4f}"


def sparkline(base: Image.Image, box, pts, color):
    if len(pts) < 2:
        return
    x0, y0, x1, y1 = box
    lo, hi = min(pts), max(pts)
    rng = (hi - lo) or 1
    xy = [(x0 + (x1 - x0) * i / (len(pts) - 1), y1 - (y1 - y0) * (p - lo) / rng) for i, p in enumerate(pts)]
    # заливка під лінією
    fill = Image.new("RGBA", base.size, (0, 0, 0, 0))
    fd = ImageDraw.Draw(fill)
    fd.polygon(xy + [(x1, y1), (x0, y1)], fill=color + (38,))
    base.alpha_composite(fill)
    glow = Image.new("RGBA", base.size, (0, 0, 0, 0))
    ImageDraw.Draw(glow).line(xy, fill=color + (150,), width=8, joint="curve")
    base.alpha_composite(glow.filter(ImageFilter.GaussianBlur(5)))
    ImageDraw.Draw(base).line(xy, fill=color + (255,), width=3, joint="curve")
    ex, ey = xy[-1]
    ImageDraw.Draw(base).ellipse((ex - 5, ey - 5, ex + 5, ey + 5), fill=(255, 255, 255, 255))


def tile(base, box, name, price, chg, pts):
    usd = name not in ("S&P 500", "Nasdaq-100")
    glass(base, box)
    chrome_frame(base, box, width=2)
    x0, y0, x1, y1 = box
    d = ImageDraw.Draw(base)
    color = GREEN if chg >= 0.05 else RED if chg <= -0.05 else GREY
    d.text((x0 + 24, y0 + 18), name, font=font(26, True), fill=(225, 231, 242))
    d.text((x0 + 24, y0 + 56), ("$" if usd else "") + fmt_price(price), font=font(40, True), fill=(255, 255, 255))
    txt = f"{'▲' if chg >= 0.05 else '▼' if chg <= -0.05 else '•'} {chg:+.2f}%"
    tw = d.textlength(txt, font=font(24, True))
    px0, py0 = x0 + 24, y0 + 114
    pill = Image.new("RGBA", base.size, (0, 0, 0, 0))
    ImageDraw.Draw(pill).rounded_rectangle((px0, py0, px0 + tw + 24, py0 + 36), 18, fill=color + (45,),
                                           outline=color + (210,), width=2)
    base.alpha_composite(pill)
    d = ImageDraw.Draw(base)
    d.text((px0 + 12, py0 + 4), txt, font=font(24, True), fill=color)
    sparkline(base, (x0 + 270, y0 + 30, x1 - 22, y1 - 26), pts, color)


def gauge(base, box, title, value, lo, hi, label):
    x0, y0, x1, y1 = box
    d = ImageDraw.Draw(base)
    d.text((x0, y0), title, font=font(20, True), fill=(200, 208, 222))
    vt = f"{value:.0f}" if hi > 60 else f"{value:.1f}"
    d.text((x0, y0 + 26), vt, font=font(34, True), fill=(255, 255, 255))
    d.text((x0 + d.textlength(vt, font=font(34, True)) + 12, y0 + 38), label, font=font(20), fill=(170, 180, 196))
    by0, by1 = y0 + 80, y0 + 92
    w = x1 - x0
    bar = Image.new("RGBA", (w, by1 - by0))
    bd = ImageDraw.Draw(bar)
    for i in range(w):
        t = i / (w - 1)
        if title.startswith("VIX"):
            t = 1 - t
        c = (int(255 - (255 - 62) * t), int(84 + (240 - 84) * t), int(112 + (150 - 112) * t))
        bd.line([(i, 0), (i, by1 - by0)], fill=c + (255,))
    m = Image.new("L", bar.size, 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, w - 1, by1 - by0 - 1), 6, fill=255)
    base.paste(bar, (x0, by0), m)
    t = min(max((value - lo) / (hi - lo), 0), 1)
    mx = x0 + t * w
    d.ellipse((mx - 11, by0 - 6, mx + 11, by1 + 6), fill=(255, 255, 255), outline=(40, 46, 60), width=3)


def render(rows, gauges, subtitle: str, status: str = "") -> bytes:
    img = _vgrad(W, H, [(0, (6, 8, 16)), (0.55, (13, 18, 32)), (1, (8, 10, 18))]).convert("RGBA")
    d = ImageDraw.Draw(img)
    # тонка сітка
    grid = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grid)
    for x in range(0, W, 40):
        gd.line([(x, 0), (x, H)], fill=(120, 150, 220, 10))
    for y in range(0, H, 40):
        gd.line([(0, y), (W, y)], fill=(120, 150, 220, 10))
    img.alpha_composite(grid)
    # кольорові плями
    blob = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    bd = ImageDraw.Draw(blob)
    bd.ellipse((-200, -260, 520, 300), fill=(70, 110, 255, 60))
    bd.ellipse((820, 620, 1500, 1200), fill=(180, 80, 255, 45))
    img.alpha_composite(blob.filter(ImageFilter.GaussianBlur(90)))

    chrome_text(img, (48, 34), "MARKET PULSE", font(64, True))
    d = ImageDraw.Draw(img)
    d.text((52, 118), subtitle, font=font(24), fill=(176, 186, 204))
    if status:
        is_open = status.startswith("🟢")
        status = re.sub(r"^[^\wА-Яа-яІіЇїЄєҐґ]+", "", status).strip()
        sw = d.textlength(status, font=font(22, True))
        bx0 = W - 48 - sw - 58
        pill = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(pill).rounded_rectangle((bx0, 52, W - 48, 94), 21, fill=(255, 255, 255, 16),
                                               outline=(200, 210, 230, 130), width=2)
        img.alpha_composite(pill)
        d = ImageDraw.Draw(img)
        dot = GREEN if is_open else (150, 160, 255)
        d.ellipse((bx0 + 16, 64, bx0 + 34, 82), fill=dot)
        d.text((bx0 + 44, 60), status, font=font(22, True), fill=(225, 231, 242))

    cols, tw, th, gap = 2, 540, 164, 24
    x_start, y_start = 48, 170
    for i, (name, price, chg, pts) in enumerate(rows[:8]):
        cx = x_start + (i % cols) * (tw + gap)
        cy = y_start + (i // cols) * (th + 16)
        tile(img, (cx, cy, cx + tw, cy + th), name, price, chg, pts)

    gy = y_start + 4 * (th + 16) + 8
    if gauges:
        gw = (W - 96 - 40 * (len(gauges) - 1)) // len(gauges)
        for i, (title, value, lo, hi, label) in enumerate(gauges):
            gx = 48 + i * (gw + 40)
            gauge(img, (gx, gy, gx + gw, gy + 100), title, value, lo, hi, label)

    out = io.BytesIO()
    img.convert("RGB").save(out, "PNG", optimize=True)
    return out.getvalue()
