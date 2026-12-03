"""
web_badges.py - small, dependency-free SVG/HTML pieces for ranks, badges and Streak Freezes.
Everything is escaped, uses currentColor / CSS variables (premium dark theme) and carries an accessible name.
"""
import re

from web_theme_base import q

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")

# 24x24 line glyphs, one distinct silhouette per rank (never colour alone).
_GLYPH = {
    "initiate": '<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="2.2" fill="currentColor"/>',
    "disciplined": '<path d="M6 11l6-5 6 5"/><path d="M6 17l6-5 6 5"/>',
    "warrior": '<path d="M12 3l7 3v6c0 4.5-3 7.5-7 9-4-1.5-7-4.5-7-9V6z"/>',
    "elite": '<path d="M12 3l8 9-8 9-8-9z"/><path d="M4 12h16"/>',
    "legend": '<path d="M12 3l2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1L3.2 9.5l6.1-.9z"/>',
    "arcane": '<circle cx="12" cy="12" r="9"/><path d="M12 5.5l5.6 9.7H6.4z"/><path d="M12 18.5L6.4 8.8h11.2z"/>',
}
_FALLBACK = '<circle cx="12" cy="12" r="8"/>'


def color_of(value, default="#a78bfa"):
    return value if isinstance(value, str) and _HEX.match(value) else default


def insignia(key, color, size=20):
    glyph = _GLYPH.get(key, _FALLBACK)
    return (f'<svg class="insignia" viewBox="0 0 24 24" width="{size}" height="{size}" fill="none" stroke="{q(color_of(color))}" stroke-width="1.7" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">{glyph}</svg>')


def rank_chip(rank, compact=False):
    """`rank` is a rank_defs row (key, name, color)."""
    col = color_of(rank["color"])
    return (f'<span class="rank-chip{" compact" if compact else ""}" style="--rk:{q(col)}" title="Rank: {q(rank["name"])}">'
            f'{insignia(rank["key"], col, 14 if compact else 18)}<b>{q(rank["name"])}</b></span>')


_BADGE_GLYPH = {  # inline line icons (no font dependency; unicode symbols were missing from many fonts)
    "champion": '<path d="M4 18h16M5 18L4 8l5 4 3-7 3 7 5-4-1 10"/>',
    "top3": '<circle cx="12" cy="9" r="5"/><path d="M8.6 13.4L7 21l5-3 5 3-1.6-7.6"/>',
    "top5": '<circle cx="12" cy="9" r="5"/><path d="M8.6 13.4L7 21l5-3 5 3-1.6-7.6"/>',
    "top10": '<circle cx="12" cy="9" r="5"/><path d="M8.6 13.4L7 21l5-3 5 3-1.6-7.6"/>',
    "streak_champion": '<path d="M12 3c.8 3 5 5 5 10a5 5 0 0 1-10 0c0-2 1-3.2 2-4.2.1 1.8.9 2.7 2 2.7 0-3-1-5.2 1-8.5z"/>',
    "most_consistent": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1.4" fill="currentColor"/>',
    "hours_champion": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "milestone_collector": '<path d="M12 3l2 7 7 2-7 2-2 7-2-7-7-2 7-2z"/>',
    "comeback": '<path d="M4 17l6-6 4 4 6-8"/><path d="M15 7h5v5"/>',
}
_SHORT = {"champion": "Champion", "top3": "Top 3", "top5": "Top 5", "top10": "Top 10", "streak_champion": "Streak", "most_consistent": "Consistent",
          "hours_champion": "Hours", "milestone_collector": "Milestones", "comeback": "Comeback"}


def badge_icon(key, size=14):
    return (f'<svg class="bicon" viewBox="0 0 24 24" width="{size}" height="{size}" fill="none" stroke="currentColor" stroke-width="1.8" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">{_BADGE_GLYPH.get(key, _BADGE_GLYPH["top10"])}</svg>')


def badge_chip(b):
    """One permanent badge, e.g. title 'OG ACHIEVER — SESSION 2'. The chip is short ('Champion · S2'); the title attribute holds the full text."""
    key = b["badge_key"]
    return (f'<span class="bchip k-{q(key)}" title="{q(b["title"])}" role="img" aria-label="{q(b["title"])}">'
            f'{badge_icon(key, 12)}{q(_SHORT.get(key, key))} · S{int(b["session_number"])}</span>')


def badge_chips(badges, limit=2):
    """Most prestigious first (badges_by_participant already sorts); '+N' for the rest."""
    if not badges:
        return ""
    shown = "".join(badge_chip(b) for b in badges[:limit])
    more = len(badges) - limit
    return f'<span class="bchips">{shown}{f"<span class=bmore>+{more}</span>" if more > 0 else ""}</span>'


def badge_card(b):
    return (f'<div class="bcard k-{q(b["badge_key"])}"><span class="bsym">{badge_icon(b["badge_key"], 24)}</span>'
            f'<div><b>{q(b["title"])}</b><div class="muted small">{q(b["detail"] or "")}</div></div></div>')


ICE = ('<svg class="ice" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" '
       'aria-hidden="true" focusable="false"><path d="M12 2v20M4.2 7l15.6 10M19.8 7L4.2 17"/><path d="M9.5 3.8L12 6l2.5-2.2M9.5 20.2L12 18l2.5 2.2"/></svg>')
