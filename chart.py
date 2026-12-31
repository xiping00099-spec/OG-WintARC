"""
chart.py - the WINTER ARC /chart picture, drawn directly with Pillow (no emojis).

Compact table: one row per participant, one box per calendar day, then the totals. Textured boxes come from chart_tiles.py.
The two student characters stand in the free middle of the header and are left out when there is no room for them.
Pass `record=[]` to render_attendance to receive (page, kind, box, info) for every text, day box and character drawn.
"""
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

import chart_tiles
import imaging as im
import leaderboard
import reports
import scoring

ASSETS = Path(__file__).resolve().parent / "chart_assets"
STAT_COLS = ["HOURS", "GROSS", "PENALTY", "NET", "STREAK"]
CHARACTERS = ("strategist", "tactician")
MARGIN, NAME_W, STAT_W = 30, 200, 78
HEAD_H, TH_H, ROW_H, LEGEND_H, FOOT_H = 184, 58, 38, 70, 40
MAX_ROWS = 60  # keeps a page inside Telegram's photo limits whatever the admin setting says


def render_attendance(session, summaries, generated_at, page_size=22, scale=2, record=None):
    """Returns a list of PNG byte strings (one per page of `page_size` participants)."""
    ordered = [s for _, s in leaderboard.rank(summaries, "net")]  # same order as the leaderboard
    page_size = max(1, min(int(page_size), MAX_ROWS))
    pages = [ordered[i:i + page_size] for i in range(0, len(ordered), page_size)] or [[]]
    return [im.to_png(_render_page(session, chunk, i + 1, len(pages), generated_at, scale, record))
            for i, chunk in enumerate(pages)]


def consistency(summary, today):
    """Share (0-100) of settled study days that were green or half green; holidays, health and pending days are left out."""
    done = total = 0
    for d, rec in summary.days.items():
        if rec.future or rec.status in (scoring.HOLIDAY, scoring.HEALTH, scoring.PENDING):
            continue
        if rec.status == scoring.EMPTY and (d >= today or rec.open):
            continue
        total += 1
        done += rec.status in scoring.STREAK_OK
    return round(done / total * 100) if total else None


@lru_cache(maxsize=8)
def _serif(size):
    try:
        return ImageFont.truetype(str(ASSETS / "DejaVuSerif-Bold.ttf"), size)
    except OSError:
        return im.font(size, True)


@lru_cache(maxsize=8)
def _character(name, height):
    """A character picture scaled to `height`, or None if the asset is missing (the chart still renders)."""
    try:
        img = Image.open(ASSETS / f"{name}.png").convert("RGBA")
    except OSError:
        return None
    return img.resize((max(1, round(img.width * height / img.height)), height), Image.LANCZOS)


def _backdrop(img, S, width):
    """Night classroom behind the header: slanted blind light and a faint perspective chessboard."""
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    h = HEAD_H - 12
    for i in range(int(width / 46) + 6):
        x = i * 46
        d.polygon([(S(x), 0), (S(x + 17), 0), (S(x - 75), S(h)), (S(x - 92), S(h))], fill=(150, 120, 255, 9))
    y, row, step = h, 0, 20.0
    while step > 6:
        for col in range(int(width / (step * 2)) + 2):
            x = col * step * 2 + (row % 2) * step
            d.rectangle([S(x), S(y - step * .6), S(x + step), S(y)], fill=(167, 139, 250, int(step * .55)))
        y, row, step = y - step * .6, row + 1, step * .78
    img.paste(layer, (0, 0), layer)


def _corners(d, S, width):
    """Gold bracket frame on the two ends of the header, with small crimson ticks."""
    gold, red = (138, 109, 58), (150, 40, 66)
    for side, x in ((1, 9), (-1, width - 9)):
        X = lambda v: S(x + side * v)  # noqa: E731
        for y, down in ((9, 1), (160, -1)):
            d.line([(X(0), S(y + down * 30)), (X(0), S(y + down * 8)), (X(8), S(y)), (X(196), S(y))], fill=gold, width=max(1, S(1)))
            d.polygon([(X(22), S(y)), (X(90), S(y)), (X(95), S(y + down * 5)), (X(27), S(y + down * 5))], fill=gold)
            for i in range(5):
                d.line([(X(108 + i * 6), S(y)), (X(113 + i * 6), S(y + down * 5))], fill=gold, width=max(1, S(1.5)))
        for i in range(3):
            d.line([(X(0), S(62 + i * 9)), (X(4), S(68 + i * 9))], fill=red, width=max(1, S(2)))


def _render_page(session, rows, page_no, page_count, generated_at, k, record):
    S = lambda v: int(round(v * k))  # noqa: E731  (scale helper)
    start, end = reports.session_range(session)
    days = list(scoring.daterange(start, end))
    n = len(days)
    cell = 28 if n <= 31 else max(16, int(900 / n))
    pitch = cell + 5
    width = max(MARGIN * 2 + NAME_W + n * pitch + len(STAT_COLS) * STAT_W, 900)
    body = max(1, len(rows)) * ROW_H
    height = HEAD_H + TH_H + body + LEGEND_H + FOOT_H

    img = Image.new("RGB", (S(width), S(height)), im.BG)
    _backdrop(img, S, width)
    d = ImageDraw.Draw(img)

    def note(kind, box, info=None):
        if record is not None:
            record.append((page_no, kind, tuple(box), info))

    def text(x, y, value, font, fill, anchor="lm"):
        xy = (S(x), S(y))
        d.text(xy, value, font=font, fill=fill, anchor=anchor)
        note("text", d.textbbox(xy, value, font=font, anchor=anchor), value)

    # ---- header
    right = width - MARGIN
    title = session["name"].upper()
    size = 44
    while size > 24 and d.textlength(title, font=_serif(S(size))) > S(440):
        size -= 2
    title = im.fit(d, title, _serif(S(size)), S(440))
    text(MARGIN, 58, title, _serif(S(size)), (248, 236, 200))
    session_no = f"SESSION {int(session['session_number']):02d}"
    f_no = im.font(S(21), True)
    text(MARGIN, 106, session_no, f_no, im.GOLD)
    gx = MARGIN + d.textlength(session_no, font=f_no) / k + 18
    f_group = im.font(S(19))
    text(gx, 107, im.fit(d, session["group_name"].upper(), f_group, S(MARGIN + 440 - gx)), f_group, im.WHITE)
    rng = reports.date_range_label(session)
    f_range, f_sub = im.font(S(18), True), im.font(S(14))
    sub = f"Verified records only · page {page_no}/{page_count}"
    text(right, 58, rng, f_range, im.WHITE, "rm")
    text(right, 90, sub, f_sub, im.MUTED, "rm")

    today = generated_at.date()
    if days[0] <= today:
        text(MARGIN, 144, f"Day {min(n, (today - days[0]).days + 1)} of {n}", f_sub, im.GOLD)
    _corners(d, S, width)

    # gold line art: a student beside each text block and the emblem centred between them, only where there is room
    left_end = max(d.textlength(title, font=_serif(S(size))) / k + MARGIN,
                   gx + d.textlength(session["group_name"].upper(), font=f_group) / k)
    left_end = min(left_end, MARGIN + 440) + 24
    right_start = right - max(d.textlength(rng, font=f_range), d.textlength(sub, font=f_sub)) / k - 24

    def place(name, art, x, y):
        img.paste(art, (x, y), art)
        note("emblem" if name == "emblem" else "character", (x, y, x + art.width, y + art.height), name)

    male, female = (_character(name, S(HEAD_H - 20)) for name in CHARACTERS)
    pair = [a for a in (male, female) if a is not None]
    if pair and sum(a.width / k for a in pair) <= right_start - left_end:
        base = S(HEAD_H - 12)
        if male is not None:
            place(CHARACTERS[0], male, S(left_end), base - male.height)
        if female is not None:
            place(CHARACTERS[1], female, S(right_start) - female.width, base - female.height)
        emblem = _character("emblem", S(122))
        if emblem is not None:
            inner_l = S(left_end) + (male.width if male else 0)
            inner_r = S(right_start) - (female.width if female else 0)
            mid = max(inner_l + emblem.width // 2, min(S(width / 2), inner_r - emblem.width // 2))
            if inner_r - inner_l >= emblem.width + S(40):
                place("emblem", emblem, mid - emblem.width // 2, S(24))
                wing = emblem.width // 2 + S(14)
                for side in (-1, 1):
                    edge = inner_l if side < 0 else inner_r
                    for row, length in enumerate((110, 74, 42)):
                        x0 = mid + side * wing
                        x1 = x0 + side * S(length)
                        if (x1 - edge) * side < -S(10):
                            y = S(88 + row * 9)
                            d.line([(x0, y), (x1, y)], fill=(130, 103, 56), width=max(1, S(1)))
    d.line([(S(MARGIN), S(HEAD_H - 12)), (S(right), S(HEAD_H - 12))], fill=(120, 96, 58), width=max(1, S(1.5)))

    # ---- table header
    y0 = HEAD_H
    x_days = MARGIN + NAME_W
    x_stats = x_days + n * pitch
    f_h = im.font(S(12), True)
    text(MARGIN, y0 + 26, "PARTICIPANT", f_h, im.MUTED)
    f_day, f_wd = im.font(S(14), True), im.font(S(10))
    for i, day in enumerate(days):
        cx = x_days + i * pitch + cell / 2
        text(cx, y0 + 20, str(day.day), f_day, im.WHITE, "mm")
        text(cx, y0 + 39, "MTWTFSS"[day.weekday()], f_wd, im.MUTED, "mm")
    for j, label in enumerate(STAT_COLS):
        text(x_stats + j * STAT_W + STAT_W / 2, y0 + 26, label, f_h, im.MUTED, "mm")
    d.line([(S(MARGIN), S(y0 + TH_H - 4)), (S(right), S(y0 + TH_H - 4))], fill=im.GRID, width=max(1, S(1)))

    # ---- rows
    f_name, f_val = im.font(S(15), True), im.font(S(15))
    for r, s in enumerate(rows):
        y = y0 + TH_H + r * ROW_H
        if r % 2 == 0:
            d.rounded_rectangle([S(MARGIN - 8), S(y), S(right + 8), S(y + ROW_H)], S(8), fill=(19, 13, 34))
    # week separators go under the boxes
    for i, day in enumerate(days):
        if day.weekday() == 0 and i > 0:
            x = S(x_days + i * pitch - 2.5)
            d.line([(x, S(y0 + 8)), (x, S(y0 + TH_H + body))], fill=im.GRID, width=max(1, S(1)))
    for r, s in enumerate(rows):
        y = y0 + TH_H + r * ROW_H
        text(MARGIN, y + ROW_H / 2, im.fit(d, s.name, f_name, S(NAME_W - 12)), f_name, im.WHITE)
        for i, day in enumerate(days):
            rec = s.days[day]
            x, top = S(x_days + i * pitch), S(y + (ROW_H - cell) / 2)
            art = chart_tiles.tile(rec.status, S(cell), (i + r * 3) % chart_tiles.VARIANTS, rec.future)
            img.paste(art, (x, top), art)
            note("cell", (x, top, x + art.width, top + art.height), (s.participant_id, day))
            if rec.frozen:  # the day keeps its own mark and colour; the seal sits on its top-right corner
                badge = chart_tiles.freeze_badge(S(17))
                bx, by = x + art.width - badge.width * 2 // 3, top - badge.height // 3
                img.paste(badge, (bx, by), badge)
                note("snowflake", (bx, by, bx + badge.width, by + badge.height), (s.participant_id, day))
        vals = [f"{s.verified_minutes / 60:.1f}", str(s.gross_points), f"-{s.penalty_total}" if s.penalty_total else "0",
                str(s.net_points), str(s.current_streak)]
        colors = [im.WHITE, im.WHITE, im.RED if s.penalty_total else im.MUTED, im.GREEN, im.WHITE]
        for j, (v, c) in enumerate(zip(vals, colors)):
            text(x_stats + j * STAT_W + STAT_W / 2, y + ROW_H / 2, v, f_name if j == 3 else f_val, c, "mm")
    if not rows:
        text(MARGIN, y0 + TH_H + 16, "No participants enrolled yet.", f_val, im.MUTED)

    # ---- legend (spacing tightens, then the font shrinks, if the labels would not fit)
    ly = y0 + TH_H + body + 26
    hours = session["full_green_minutes"] / 60
    items = [(scoring.GREEN, f"Full green (≥ {hours:g}h, tolerance {session['tolerance_minutes']}m)"),
             (scoring.HALF, "Partial"), (scoring.RED, "Failed day"), (scoring.PENDING, "Pending approval"),
             (scoring.HEALTH, "Health excuse"), (scoring.HOLIDAY, "Holiday"), (scoring.EMPTY, "No record"),
             (None, "Streak Freeze")]
    for size, gap in ((13, 26), (13, 14), (12, 12), (11, 8), (10, 6)):
        f_leg = im.font(S(size))
        total = sum(24 + d.textlength(t, font=f_leg) / k for _, t in items) + gap * (len(items) - 1)
        if total <= width - 2 * MARGIN:
            break
    x = MARGIN
    for status, label in items:
        mark = chart_tiles.freeze_badge(S(18)) if status is None else chart_tiles.tile(status, S(18))
        img.paste(mark, (S(x), S(ly)), mark)
        text(x + 24, ly + 9, label, f_leg, im.MUTED)
        x += 24 + d.textlength(label, font=f_leg) / k + gap
    text(MARGIN, height - 24, f"Generated {generated_at.strftime('%d %b %Y, %H:%M')} IST  ·  {reports.session_title(session)}",
         im.font(S(12)), im.MUTED)
    return img
