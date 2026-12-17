"""
announce_images.py - the group announcement pictures (daily Top 5, weekly Top 5, session report, achievements).

Pure drawing: takes the JSON payload that announcements.py stored (a frozen snapshot of the numbers) and returns PNG bytes.
Profile photos are looked up at draw time through photos.circle_image; people without a photo get a coloured initials circle.
Portrait 1080 px wide, which Telegram shows large on phones. Same violet/gold palette as the website and the dashboard image.
"""
import hashlib

from PIL import Image, ImageDraw

import imaging as im
import photos

W = 1080
MARGIN = 56
MEDAL = {1: (232, 190, 84), 2: (196, 200, 214), 3: (205, 134, 84)}   # gold, silver, bronze
_PALETTE = [(124, 92, 214), (96, 130, 220), (170, 100, 200), (90, 160, 200), (200, 120, 150), (110, 120, 210)]


def _initials(name: str) -> str:
    parts = [p for p in name.replace("_", " ").split() if p]
    if not parts:
        return "?"
    return (parts[0][0] + (parts[1][0] if len(parts) > 1 else "")).upper()


def _avatar(conn, img, d, pid, name, cx, cy, size, ring=None, ring_w=4):
    """Round photo (or initials) centred on (cx, cy)."""
    x0, y0 = int(cx - size / 2), int(cy - size / 2)
    if ring:
        pad = ring_w
        d.ellipse([x0 - pad, y0 - pad, x0 + size + pad, y0 + size + pad], fill=ring)
    circle = photos.circle_image(conn, pid, size) if conn is not None else None
    if circle is not None:
        img.paste(circle, (x0, y0), circle)
        return
    colour = _PALETTE[int(hashlib.sha256(f"{pid}:{name}".encode()).hexdigest(), 16) % len(_PALETTE)]
    d.ellipse([x0, y0, x0 + size, y0 + size], fill=colour)
    f = im.font(int(size * 0.38), True)
    d.text((cx, cy), _initials(name), font=f, fill=im.WHITE, anchor="mm")


def _background(h):
    img = Image.new("RGB", (W, h), im.BG)
    d = ImageDraw.Draw(img)
    for i in range(0, 260, 2):   # soft violet glow at the top, drawn as stacked translucent bands (cheap and smooth)
        shade = tuple(int(c + (v - c) * (1 - i / 260) * 0.35) for c, v in zip(im.BG, (70, 40, 140)))
        d.rectangle([0, i, W, i + 2], fill=shade)
    d.rounded_rectangle([20, 20, W - 20, h - 20], 28, outline=im.GRID, width=2)
    return img, d


def _header(d, kicker, title, sub, session_line):
    d.text((MARGIN, 58), "WINTER ARC", font=im.font(30, True), fill=im.WHITE)
    d.text((W - MARGIN, 66), session_line, font=im.font(18, True), fill=im.GOLD, anchor="rm")
    d.text((MARGIN, 128), kicker, font=im.font(20, True), fill=im.VIOLET)
    d.text((MARGIN, 160), title, font=im.font(64, True), fill=im.WHITE)
    d.text((MARGIN, 244), sub, font=im.font(24), fill=im.MUTED)


def _movement(d, x, y, row, size=22):
    """▲2 / ▼1 / = / NEW beside a name."""
    mv = row.get("move")
    if mv == "hide":
        return
    f = im.font(size, True)
    if mv is None:
        d.text((x, y), "NEW", font=f, fill=im.ICE, anchor="lm")
    elif mv > 0:
        d.text((x, y), f"▲ {mv}", font=f, fill=im.GREEN, anchor="lm")
    elif mv < 0:
        d.text((x, y), f"▼ {-mv}", font=f, fill=im.RED, anchor="lm")
    else:
        d.text((x, y), "=", font=f, fill=im.MUTED, anchor="lm")


def _fmt_delta(v):
    return f"+{v}" if v > 0 else (f"{v}" if v < 0 else "±0")


def _podium(conn, img, d, rows, top):
    """Top three: #1 raised in the middle with a gold ring. Returns the y below the podium."""
    slots = {1: (W // 2, top + 40, 196), 2: (W // 2 - 300, top + 120, 148), 3: (W // 2 + 300, top + 120, 148)}
    for row in rows[:3]:
        r = min(row["rank"], 3)
        cx, cy, size = slots[r] if row["rank"] <= 3 else slots[3]
        col = MEDAL[r]
        _avatar(conn, img, d, row["pid"], row["name"], cx, cy + size // 2, size, ring=col, ring_w=6 if r == 1 else 4)
        badge_y = cy + size + 4
        d.ellipse([cx - 26, badge_y - 26, cx + 26, badge_y + 26], fill=col, outline=im.BG, width=4)
        d.text((cx, badge_y), str(row["rank"]), font=im.font(28, True), fill=im.BG, anchor="mm")
        fn = im.font(34 if r == 1 else 28, True)
        d.text((cx, badge_y + 56), im.fit(d, row["name"], fn, 290), font=fn, fill=im.WHITE, anchor="mm")
        d.text((cx, badge_y + 104), f"{row['value']}", font=im.font(52 if r == 1 else 40, True), fill=col, anchor="mm")
        d.text((cx, badge_y + 142), im.fit(d, row["sub"], im.font(19), 280), font=im.font(19), fill=im.MUTED, anchor="mm")
        _movement(d, cx - 22, badge_y + 176, row, 20)
    return top + 448 + 64


def _list_rows(conn, img, d, rows, y):
    for row in rows:
        d.rounded_rectangle([MARGIN, y, W - MARGIN, y + 104], 22, fill=im.PANEL, outline=im.GRID, width=2)
        d.text((MARGIN + 40, y + 52), f"{row['rank']}", font=im.font(38, True), fill=im.GOLD, anchor="mm")
        _avatar(conn, img, d, row["pid"], row["name"], MARGIN + 130, y + 52, 72)
        d.text((MARGIN + 190, y + 36), im.fit(d, row["name"], im.font(30, True), 470), font=im.font(30, True), fill=im.WHITE, anchor="lm")
        extra = f"  ·  streak {row['streak']}" if row.get("streak") is not None else ""
        d.text((MARGIN + 190, y + 74), f"{row.get('rank_name', '')}{extra}", font=im.font(19), fill=im.MUTED, anchor="lm")
        _movement(d, W - MARGIN - 330, y + 52, row, 22)
        d.text((W - MARGIN - 28, y + 40), f"{row['value']}", font=im.font(40, True), fill=im.GOLD, anchor="rm")
        d.text((W - MARGIN - 28, y + 78), im.fit(d, row["sub"], im.font(19), 200), font=im.font(19), fill=im.MUTED, anchor="rm")
        y += 120
    return y


def _footer(d, h, text):
    d.line([(MARGIN, h - 96), (W - MARGIN, h - 96)], fill=im.GRID, width=2)
    d.text((MARGIN, h - 62), text, font=im.font(18), fill=im.MUTED, anchor="lm")
    d.text((W - MARGIN, h - 62), "THE OG ASSOCIATION", font=im.font(18, True), fill=im.GOLD, anchor="rm")


def render_top5(conn, payload) -> bytes:
    """Daily or weekly Top 5 card."""
    rows = payload["rows"][:5]
    weekly = payload["kind"] == "weekly_top5"
    h = 900 if not rows else 320 + 512 + 120 * max(0, len(rows) - 3) + 150
    img, d = _background(h)
    _header(d, "WEEKLY TOP 5" if weekly else "DAILY TOP 5", payload["heading"], payload["subheading"], payload["session_line"])
    y = 330
    if not rows:
        d.text((W // 2, 700), "No ranked participants yet", font=im.font(36, True), fill=im.MUTED, anchor="mm")
    else:
        y = _podium(conn, img, d, rows, 320)
        y = _list_rows(conn, img, d, rows[3:5], y)
    note = payload.get("note", "Points = net points (approved reports, bonuses and adjustments minus penalties).")
    _footer(d, h, note)
    return im.to_png(img)


def render_session_report(conn, payload) -> bytes:
    rows = payload["rows"][:5]
    h = 320 + 512 + 120 * max(0, len(rows) - 3) + 8 + 156 + 40 + 52 * min(4, len(payload.get("highlights", []))) + 150
    img, d = _background(h)
    _header(d, "SESSION REPORT", payload["heading"], payload["subheading"], payload["session_line"])
    y = _podium(conn, img, d, rows, 320) if rows else 330
    y = _list_rows(conn, img, d, rows[3:5], y)
    st = payload.get("stats", {})
    cells = [("PARTICIPANTS", str(st.get("participants", 0))), ("STUDY HOURS", f"{st.get('hours', 0):.0f}"),
             ("APPROVED REPORTS", str(st.get("reports", 0))), ("BADGES AWARDED", str(st.get("badges", 0)))]
    cw = (W - 2 * MARGIN - 3 * 16) // 4
    y += 8
    for i, (lab, val) in enumerate(cells):
        x = MARGIN + i * (cw + 16)
        d.rounded_rectangle([x, y, x + cw, y + 120], 20, fill=im.PANEL, outline=im.GRID, width=2)
        d.text((x + cw // 2, y + 44), val, font=im.font(44, True), fill=im.GOLD, anchor="mm")
        d.text((x + cw // 2, y + 90), lab, font=im.font(15, True), fill=im.MUTED, anchor="mm")
    y += 156
    d.text((MARGIN, y), "HIGHLIGHTS", font=im.font(22, True), fill=im.VIOLET)
    y += 18
    for line in payload.get("highlights", [])[:4]:
        y += 52
        d.ellipse([MARGIN, y - 7, MARGIN + 14, y + 7], fill=im.GOLD)
        d.text((MARGIN + 34, y), im.fit(d, line, im.font(26), W - 2 * MARGIN - 40), font=im.font(26), fill=im.WHITE, anchor="lm")
    _footer(d, h, "Results are final and permanent. Badges now appear beside each name.")
    return im.to_png(img)


def render_achievements(conn, payload) -> bytes:
    items = payload["items"][:10]
    h = 420 + 118 * max(1, len(items)) + 120
    img, d = _background(h)
    _header(d, "ACHIEVEMENTS UNLOCKED", payload["heading"], payload["subheading"], payload["session_line"])
    y = 330
    for it in items:
        d.rounded_rectangle([MARGIN, y, W - MARGIN, y + 100], 22, fill=im.PANEL, outline=im.GRID, width=2)
        _avatar(conn, img, d, it["pid"], it["name"], MARGIN + 66, y + 50, 70, ring=MEDAL[1] if it.get("points") else im.OUTLINE, ring_w=3)
        d.text((MARGIN + 130, y + 34), im.fit(d, it["name"], im.font(28, True), 330), font=im.font(28, True), fill=im.WHITE, anchor="lm")
        d.text((MARGIN + 130, y + 70), im.fit(d, it["title"], im.font(22), 520), font=im.font(22), fill=im.VIOLET, anchor="lm")
        tag = it.get("tag") or (f"+{it['points']} pts" if it.get("points") else "BADGE")
        d.text((W - MARGIN - 28, y + 50), tag, font=im.font(30, True), fill=im.GOLD if it.get("points") else im.ICE, anchor="rm")
        y += 118
    if payload.get("more"):
        d.text((W // 2, y + 18), f"+ {payload['more']} more", font=im.font(22), fill=im.MUTED, anchor="mm")
    _footer(d, h, "Every achievement is permanent and shown on the website.")
    return im.to_png(img)


RENDERERS = {"daily_top5": render_top5, "weekly_top5": render_top5, "session_report": render_session_report, "achievements": render_achievements}


def render(conn, kind, payload) -> bytes:
    return RENDERERS[kind](conn, payload)
