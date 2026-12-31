"""web_hours.py - markup for the study-hour achievements (styles: web_static/hours.css, unlock effect: hours.js)."""
from utils import fmt_minutes
from web_theme_base import q

# One 24x24 glyph per milestone, in ladder order: the study grows from a first step to a crowned summit.
_GLYPHS = (
    '<path d="M5 19h5v-5h5V9h5V4"/>',                                                    # steps
    '<path d="M12 3c3 4 5 6.500 5 10a5 5 0 0 1-10 0c0-3.500 2-6 5-10z"/>',                   # flame
    '<path d="M3 12c2-5 4-5 6 0s4 5 6 0 4-5 6 0"/><path d="M3 18h18"/>',                   # steady wave
    '<path d="M7 3h10M7 21h10M8 3c0 5 8 6 8 9s-8 4-8 9M16 3c0 5-8 6-8 9s8 4 8 9"/>',       # hourglass
    '<path d="M3 6c3-1.500 6-1.500 9 .5 3-2 6-2 9-.5v12c-3-1.500-6-1.500-9 .5-3-2-6-2-9-.5zM12 6.500v12"/>',  # open book
    '<circle cx="12" cy="12" r="9"/><path d="M15.500 8.500l-2 5-5 2 2-5z"/>',                # compass
    '<path d="M12 3l9 5-9 5-9-5z"/><path d="M7 11v5c3 2.500 7 2.500 10 0v-5M21 8v6"/>',        # mortarboard
    '<path d="M4 18L3 7l5 4 4-7 4 7 5-4-1 11zM5 21h14"/>',                                 # crown
    '<path d="M2 20l7-12 4 6 3-4 6 10zM9 8V3h5l-2 2 2 2H9"/>',                             # summit flag
    '<path d="M12 2l2.500 6.500L21 9l-5 4.500L17.500 20 12 16.500 6.500 20 8 13.500 3 9l6.500-.5z"/><circle cx="12" cy="12" r="2"/>',  # legend
)


def _medal(index, pct, size):
    """The glyph inside a dial whose arc is this milestone's own progress."""
    return (f'<svg class="hm" viewBox="0 0 48 48" width="{size}" height="{size}" fill="none" aria-hidden="true" focusable="false">'
            f'<circle class="hm-ticks" cx="24" cy="24" r="22.500"/><circle class="hm-track" cx="24" cy="24" r="19"/>'
            + (f'<circle class="hm-arc" cx="24" cy="24" r="19" pathLength="100" stroke-dasharray="{pct} 100"/>' if pct else "")
            + f'<g class="hm-glyph" transform="translate(12 12)">{_GLYPHS[index]}</g></svg>')


def _day(d):
    return f"{d.day} {d:%b %Y}"


def section(data, participant_id):
    nxt, total = data["next"], fmt_minutes(data["total"])
    if nxt:
        head = (f'<p class="hr-left"><b>{fmt_minutes(nxt["remaining"])}</b> to go until <em>{q(nxt["title"])}</em></p>'
                f'<div class="hr-bar" role="progressbar" aria-label="Progress to {q(nxt["title"])}" aria-valuemin="0" aria-valuemax="100" '
                f'aria-valuenow="{nxt["pct"]}"><i style="width:{nxt["pct"]}%"></i></div>'
                f'<p class="muted small">{total} verified of {nxt["hours"]:,} hours · {data["count"]} of {len(data["items"])} unlocked</p>')
    else:
        head = (f'<p class="hr-left"><b>Every study-hour achievement is yours.</b></p>'
                f'<p class="muted small">{total} verified · {data["count"]} of {len(data["items"])} unlocked</p>')
    cards = ""
    for n, m in enumerate(data["items"]):
        got = m["unlocked_on"]
        state = "got" if got else "next" if nxt and m["hours"] == nxt["hours"] else "locked"
        status = (f'Unlocked {_day(got)}' if got else f'{fmt_minutes(m["remaining"])} to go')
        replay = (f'<button type="button" class="hr-replay" aria-label="Replay the {q(m["title"])} unlock animation">Replay</button>'
                  if got else f'<span class="hr-pct">{m["pct"]}%</span>')
        cards += (f'<li class="hr-card {state}" data-n="{n}" data-title="{q(m["title"])}">{_medal(n, m["pct"], 68)}'
                  f'<h3>{q(m["title"])}</h3><p class="hr-need">Study {m["hours"]:,} hours</p>'
                  f'<p class="hr-status">{status}</p>{replay}</li>')
    return (f'<section class="section hr" data-hours="{int(participant_id)}" data-count="{data["count"]}">'
            f'<div class="head"><h2 class="h2">Study-hour achievements</h2></div>{head}<ol class="hr-grid">{cards}</ol>'
            f'<p class="muted small">Counted from approved reports across every session. These are permanent titles and carry no points.</p></section>')


def _pct(m):
    return "" if m["state"] == "got" else f'<span class="hr-pct">{m["pct"]}%</span>'


def gallery(items):
    """Community view of all ten titles. `items` come from gallery.titles()."""
    cards = "".join(
        f'<li class="hr-card {m["state"]}">{_medal(n, m["pct"], 68)}<h3>{q(m["title"])}</h3><p class="hr-need">{q(m["description"])}</p>'
        f'<p class="hr-status">{q(m["status"])}</p>{"<p class=muted>" + q(m["you"]) + "</p>" if m["you"] else ""}'
        f'{_pct(m)}</li>' for n, m in enumerate(items))
    return f'<ol class="hr-grid">{cards}</ol>'
