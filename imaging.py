"""imaging.py - shared look & feel (colours, fonts, status squares) for chart.py and dashboard.py."""
import io
import os
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

import scoring

# Premium dark palette shared with the website: black + deep violet, restrained gold. Green/red/blue stay semantic (status colours).
BG = (9, 6, 15)
PANEL = (17, 12, 28)
PANEL_ALT = (13, 9, 22)
GRID = (42, 32, 66)
WHITE = (244, 240, 251)
MUTED = (156, 146, 181)
VIOLET = (167, 139, 250)
GOLD = (217, 180, 90)
GREEN = (52, 211, 153)
GREEN_DIM = (24, 98, 72)
ICE = (125, 211, 252)
RED = (240, 97, 109)
AMBER = (245, 158, 11)
HEALTH_BLUE = (96, 165, 250)
OUTLINE = (88, 74, 125)
HOLIDAY_GREY = (148, 154, 166)

FONT_DIR = Path(__file__).resolve().parent / "fonts"
_REGULAR = ["DejaVuSans.ttf", "NotoSans-Regular.ttf", "LiberationSans-Regular.ttf", "Arial.ttf", "arial.ttf",
            "SegoeUI.ttf", "segoeui.ttf", "Helvetica.ttc", "FreeSans.ttf"]
_BOLD = ["DejaVuSans-Bold.ttf", "NotoSans-Bold.ttf", "LiberationSans-Bold.ttf", "Arial Bold.ttf", "arialbd.ttf",
         "segoeuib.ttf", "FreeSansBold.ttf"]


@lru_cache(maxsize=64)
def font(size: int, bold: bool = False):
    """
    Font lookup order: FONT_PATH env var -> fonts/ folder in the project -> common system fonts ->
    Pillow's built-in scalable font. We never assume a specific system font exists.
    """
    size = max(8, int(size))
    candidates = []
    env = os.environ.get("FONT_PATH", "").strip()
    if env:
        candidates.append(env)
    if FONT_DIR.is_dir():
        files = sorted(FONT_DIR.glob("*.ttf")) + sorted(FONT_DIR.glob("*.otf"))
        pref = [f for f in files if ("bold" in f.name.lower()) == bold]
        candidates += [str(f) for f in pref + files]
    candidates += _BOLD if bold else _REGULAR
    for c in candidates:
        try:
            return ImageFont.truetype(c, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size)  # Pillow >= 10.1 ships a scalable fallback font
    except TypeError:
        return ImageFont.load_default()


def text_w(draw, text, fnt) -> float:
    return draw.textlength(text, font=fnt)


def fit(draw, text, fnt, max_w) -> str:
    """Shorten with an ellipsis so text never overflows its column."""
    if text_w(draw, text, fnt) <= max_w:
        return text
    while text and text_w(draw, text + "…", fnt) > max_w:
        text = text[:-1]
    return (text.rstrip() + "…") if text else "…"


def draw_status_square(d: ImageDraw.ImageDraw, box, status, scale=1.0, dim=False):
    x0, y0, x1, y1 = box
    r = max(2, int(4 * scale))
    w = max(1, int(1.5 * scale))
    if status == scoring.GREEN:
        d.rounded_rectangle(box, r, fill=GREEN)
    elif status == scoring.HALF:
        d.rounded_rectangle(box, r, outline=GREEN_DIM, width=w)
        d.polygon([(x1 - w, y0 + w), (x1 - w, y1 - w), (x0 + w, y1 - w)], fill=GREEN)  # diagonal half
    elif status == scoring.RED:
        d.rounded_rectangle(box, r, fill=RED)
    elif status == scoring.PENDING:
        d.rounded_rectangle(box, r, fill=AMBER)
    elif status == scoring.HOLIDAY:
        d.rounded_rectangle(box, r, fill=HOLIDAY_GREY)
    elif status == scoring.HEALTH:
        d.rounded_rectangle(box, r, fill=HEALTH_BLUE)
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        arm = (x1 - x0) * 0.24
        t = max(2, int((x1 - x0) * 0.12))
        d.rectangle([cx - arm, cy - t / 2, cx + arm, cy + t / 2], fill=WHITE)
        d.rectangle([cx - t / 2, cy - arm, cx + t / 2, cy + arm], fill=WHITE)
    else:  # EMPTY
        d.rounded_rectangle(box, r, outline=GRID if dim else OUTLINE, width=w)


def to_png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()
