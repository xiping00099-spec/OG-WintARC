"""
chart_tiles.py - the textured day boxes of /chart. Colours and shapes keep the meaning of imaging.draw_status_square;
only the finish differs. Each tile is drawn at 4x, scaled down and cached, with a few variants so a row is not a stamp.
"""
import math
import random
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageFilter

import imaging as im
import scoring

SS = 4
VARIANTS = 4


def _gradient(size, top, bottom):
    ramp = Image.linear_gradient("L").resize((size, size))
    return Image.composite(Image.new("RGB", (size, size), bottom), Image.new("RGB", (size, size), top), ramp).convert("RGBA")


def _mask(size, radius):
    m = Image.new("L", (size, size), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, size - 1, size - 1], radius, fill=255)
    return m


def _layer(img, draw_fn, blur=0):
    """Draw translucent detail on its own layer so alpha blends instead of replacing pixels."""
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw_fn(ImageDraw.Draw(layer))
    if blur:
        layer = layer.filter(ImageFilter.GaussianBlur(blur))
    img.alpha_composite(layer)


def _veins(img, rng, glow, core):
    n = img.width
    paths = []
    for start_x in (rng.uniform(.12, .35), rng.uniform(.6, .85)):
        x, y, trunk = start_x * n, n * 1.02, []
        for _ in range(6):
            trunk.append((x, y))
            x += rng.uniform(-.12, .14) * n
            y -= n * .19
        paths.append((trunk, 1.0))
        for i in (1, 2, 3, 4):
            bx, by = trunk[i]
            side = -1 if i % 2 else 1
            mid = (bx + side * n * rng.uniform(.12, .2), by - n * rng.uniform(.04, .12))
            paths.append(([(bx, by), mid, (mid[0] + side * n * .12, mid[1] - n * rng.uniform(.08, .16))], .6))

    def draw(colour, width):
        return lambda d: [d.line(p, fill=colour, width=max(1, int(n * width * w)), joint="curve") for p, w in paths]
    _layer(img, draw(glow + (110,), .11), blur=n * .04)
    _layer(img, draw(core + (170,), .034))


def _hellfire(img, rng):
    n = img.width
    for colour, height, alpha in (((226, 48, 34), .62, 140), ((255, 120, 40), .34, 140)):
        pts = [(0, n)]
        for i in range(4):
            x = n * i / 4
            pts += [(x + n * .02, n * (1 - height * rng.uniform(.25, .5))),
                    (x + n * rng.uniform(.08, .2), n * (1 - height * rng.uniform(.75, 1.15)))]
        pts += [(n, n * (1 - height * .4)), (n, n)]
        _layer(img, lambda d, p=pts, c=colour, a=alpha: d.polygon(p, fill=c + (a,)), blur=n * .025)

    def embers(d):
        for _ in range(7):
            x, y, r = rng.uniform(.1, .9) * n, rng.uniform(.08, .6) * n, rng.uniform(.014, .032) * n
            d.ellipse([x - r, y - r, x + r, y + r], fill=(255, 190, 90, 230))
    _layer(img, embers)


def _waves(img, rng, colour):
    n = img.width
    phase = rng.random() * 6

    def draw(d):
        for k, base in enumerate((.18, .46, .76)):
            pts = [(x, n * base + math.sin(x / n * 5 + phase + k) * n * .09) for x in range(-4, n + 8, 4)]
            d.line(pts, fill=colour + (150 - 30 * k,), width=max(1, int(n * .05)), joint="curve")
    _layer(img, draw, blur=n * .012)

    def crystals(d):
        for _ in range(3):
            x, y, r = rng.uniform(.1, .9) * n, rng.uniform(.1, .9) * n, n * .07
            d.line([(x - r, y), (x + r, y)], fill=(235, 250, 255, 190), width=max(1, n // 50))
            d.line([(x, y - r), (x, y + r)], fill=(235, 250, 255, 190), width=max(1, n // 50))
    _layer(img, crystals)


def _brushed(img, rng):
    n = img.width

    def draw(d):
        for x in range(-n, n, max(3, n // 14)):
            d.line([(x, n), (x + n, 0)], fill=(255, 255, 255, rng.randint(14, 48)), width=max(1, n // 40))
        d.polygon([(n * .1, 0), (n * .36, 0), (0, n * .36), (0, n * .1)], fill=(255, 255, 255, 60))
    _layer(img, draw)


def _ripples(img, rng):
    """Amber: slow concentric rings, like something still waiting."""
    n = img.width
    cx, cy = n * rng.uniform(.3, .7), n * rng.uniform(.3, .7)

    def draw(d):
        for i in range(1, 6):
            r = n * .17 * i
            d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(255, 232, 160, max(40, 170 - 26 * i)), width=max(1, n // 24))
    _layer(img, draw)


def _finish(img, radius, edge):
    n = img.width
    _layer(img, lambda d: d.rounded_rectangle([n * .06, n * .04, n * .94, n * .42], radius, fill=(255, 255, 255, 26)), blur=n * .04)
    ImageDraw.Draw(img).rounded_rectangle([0, 0, n - 1, n - 1], radius, outline=edge, width=max(2, n // 22))
    img.putalpha(ImageChops.multiply(img.getchannel("A"), _mask(n, radius)))


@lru_cache(maxsize=256)
def tile(status, px, variant=0, dim=False):
    n = px * SS
    radius = max(2, n // 7)
    rng = random.Random(f"{status}-{variant}")
    if status == scoring.GREEN:
        img = _gradient(n, (38, 190, 132), (8, 104, 76))
        _veins(img, rng, (120, 255, 190), (205, 255, 222))
        _finish(img, radius, (110, 240, 185, 255))
    elif status == scoring.RED:
        img = _gradient(n, (112, 8, 34), (206, 40, 58))
        _hellfire(img, rng)
        _finish(img, radius, (255, 110, 100, 255))
    elif status == scoring.HALF:  # same diagonal half as always
        img = _gradient(n, (20, 30, 34), (14, 40, 36))
        fill = _gradient(n, (78, 224, 164), (14, 128, 92))
        _veins(fill, rng, (150, 255, 205), (210, 255, 228))
        cut = Image.new("L", (n, n), 0)
        ImageDraw.Draw(cut).polygon([(n, 0), (n, n), (0, n)], fill=255)
        img.paste(fill, (0, 0), cut)
        _layer(img, lambda d: d.line([(0, n), (n, 0)], fill=(190, 255, 220, 220), width=max(2, n // 24)))
        _finish(img, radius, (36, 140, 100, 255))
    elif status == scoring.PENDING:
        img = _gradient(n, (255, 184, 42), (190, 104, 4))
        _ripples(img, rng)
        _finish(img, radius, (255, 214, 120, 255))
    elif status == scoring.HEALTH:
        img = _gradient(n, (132, 196, 255), (42, 92, 200))
        _waves(img, rng, (226, 248, 255))
        _finish(img, radius, (190, 228, 255, 255))
        d = ImageDraw.Draw(img)
        arm, t = n * .25, n * .13
        for grow, colour in ((n * .035, (22, 50, 120, 255)), (0, im.WHITE + (255,))):  # the white cross, as before
            d.rectangle([n / 2 - arm - grow, n / 2 - t / 2 - grow, n / 2 + arm + grow, n / 2 + t / 2 + grow], fill=colour)
            d.rectangle([n / 2 - t / 2 - grow, n / 2 - arm - grow, n / 2 + t / 2 + grow, n / 2 + arm + grow], fill=colour)
    elif status == scoring.HOLIDAY:
        img = _gradient(n, (180, 186, 198), (106, 112, 128))
        _brushed(img, rng)
        _finish(img, radius, (214, 218, 228, 255))
    else:  # EMPTY: dark glass, no colour, so it never reads as a result
        img = _gradient(n, (20, 15, 34), (13, 9, 23))
        _finish(img, radius, (im.GRID if dim else im.OUTLINE) + (255,))
        if not dim:
            c = im.OUTLINE + (150,)
            _layer(img, lambda d: d.line([(n * .4, n * .6), (n * .6, n * .4)], fill=c, width=max(1, n // 28)))
    return img.resize((px, px), Image.LANCZOS)


def snowflake(d, cx, cy, r, width):
    for i in range(6):
        a = math.pi * i / 3 - math.pi / 2
        d.line([(cx, cy), (cx + r * math.cos(a), cy + r * math.sin(a))], fill=(235, 251, 255), width=width)
        mx, my = cx + r * .56 * math.cos(a), cy + r * .56 * math.sin(a)
        for side in (-1, 1):
            b = a + side * math.pi / 4
            d.line([(mx, my), (mx + r * .34 * math.cos(b), my + r * .34 * math.sin(b))], fill=(235, 251, 255), width=width)


@lru_cache(maxsize=8)
def freeze_badge(px):
    """A round ❄ seal that sits on a day box's corner and leaves the box's own mark visible."""
    n = px * SS
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse([0, 0, n - 1, n - 1], fill=(7, 26, 54, 255), outline=im.ICE + (255,), width=max(2, n // 14))
    snowflake(d, n / 2, n / 2, n * .37, max(2, n // 13))
    return img.resize((px, px), Image.LANCZOS)
