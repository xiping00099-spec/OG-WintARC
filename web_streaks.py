"""web_streaks.py - markup for the streak achievements (styles: web_static/streaks.css, unlock effect: streaks.js)."""
from web_theme_base import q

# One badge per achievement, in ladder order: (colour, celebration motion, outline, emblem). Drawn on a 64x64 grid.
BADGES = (
    ("#ff9f5a", "rise", '<path d="M32 4l24 28-24 28L8 32z"/>',                                        # First Spark
     '<path d="M32 19l3.5 9.5L45 32l-9.500 3.500L32 45l-3.500-9.500L19 32l9.500-3.500z"/>'),
    ("#4fd1c5", "ring", '<path d="M32 4l24 14v28L32 60 8 46V18z"/>',                                  # Consistency
     '<circle cx="26" cy="32" r="9"/><circle cx="38" cy="32" r="9"/>'),
    ("#7aa2f7", "burst", '<path d="M32 4l24 8v19c0 14-10 23-24 29C18 54 8 45 8 31V12z"/>',            # Unbreakable
     '<path d="M32 19l12 13-12 15-12-15zM20 32h24M32 19l-4 13 4 15 4-15z"/>'),
    ("#aab4c3", "burst", '<path d="M20 4h24l16 16v24L44 60H20L4 44V20z"/>',                           # Iron Discipline
     '<path d="M20 22h24M24 22v22M32 22v22M40 22v22M18 45h28"/>'),
    ("#e8c468", "orbit", '<path d="M32 2l6 8 10-3 1 10 10 3-5 9 7 8-9 5 2 11-11 0-3 10-8-6-8 6-3-10-11 0 2-11-9-5 7-8-5-9 10-3 1-10 10 3z"/>',
     '<path d="M38 20a13 13 0 1 0 6 20 11 11 0 0 1-6-20z"/>'),                                        # Monthly Warrior
    ("#f4727f", "rise", '<path d="M32 4l27 20-10 34H15L5 24z"/>',                                     # Relentless
     '<path d="M22 34l10-10 10 10M22 44l10-10 10 10"/>'),
    ("#b58cff", "burst", '<path d="M32 2l22 18v26L32 62 10 46V20zM10 20l-6 12 6 14M54 20l6 12-6 14"/>',  # Unstoppable
     '<path d="M36 17L22 35h9l-3 12 14-18h-9z"/>'),
    ("#7fe0f5", "ring", '<circle cx="32" cy="32" r="28"/><circle cx="32" cy="32" r="23" stroke-dasharray="2 4"/>',  # Immortal
     '<path d="M32 32c-4-9-15-9-15 0s11 9 15 0 15-9 15 0-11 9-15 0z"/>'),
    ("#f0a6c8", "orbit", '<path d="M32 2l8 13 14-4-4 14 13 7-13 7 4 14-14-4-8 13-8-13-14 4 4-14L1 32l13-7-4-14 14 4z"/>',
     '<path d="M32 18c8 8 9 13 9 18a9 9 0 0 1-18 0c0-4 2-7 5-9 0 4 2 5 3 5 2-4 1-9 1-14z"/>'),        # Eternal Discipline
    ("#ffd66b", "orbit", '<circle cx="32" cy="32" r="29"/><path d="M15 47C8 40 8 26 14 19M49 47c7-7 7-21 1-28M11 27l7 2M11 37l7-2M53 27l-7 2M53 37l-7-2"/>',
     '<circle cx="32" cy="36" r="8"/><path d="M22 23l-1-9 6 5 5-8 5 8 6-5-1 9z"/>'),                  # Year of Discipline
)


def _badge(index, size):
    _, _, frame, emblem = BADGES[index]
    return (f'<span class="sa-badge"><svg viewBox="0 0 64 64" width="{size}" height="{size}" fill="none" aria-hidden="true" focusable="false">'
            f'<g class="sa-frame">{frame}</g><g class="sa-emblem">{emblem}</g></svg></span>')


def _day(d):
    return f"{d.day} {d:%b %Y}"


def _days(n):
    return f"{n} day{'' if n == 1 else 's'}"


def section(data, participant_id):
    nxt, items = data["next"], data["items"]
    summary = (f'{data["count"]} of {len(items)} unlocked · lifetime streak {_days(data["current"])} '
               f'(best {_days(data["longest"])}) · this session {_days(data["session_current"])}')
    head = ("Every streak achievement is yours." if nxt is None else
            f'<b>{_days(nxt["days"] - nxt["have"])}</b> in a row to go until <b>{q(nxt["title"])}</b>')
    cards = ""
    for n, a in enumerate(items):
        got = a["unlocked_on"]
        colour, motion = BADGES[n][:2]
        state = "got" if got else "next" if a is nxt else "locked"
        if got:
            status = f"First unlocked {_day(got)}"
            here = (f'Reached this session on {_day(a["here_on"])}' if a["here_on"]
                    else f'Lifetime streak now: {a["have"]} of {_days(a["days"])}')
            chips = "".join(f'<li>Session {int(h["number"]):02d}<span>{_day(h["date"])}</span></li>' for h in a["history"])
            history = (f'<details><summary>History</summary><ul>{chips}</ul></details>' if chips
                       else '<p class="sa-here">Reached across sessions</p>')
            extra = (f'<p class="sa-here">{here}</p>{history}'
                     f'<button type="button" class="sa-replay" aria-label="Replay the {q(a["title"])} unlock animation">Replay</button>')
        else:
            status = f'{a["have"]} of {_days(a["days"])}'
            extra = ""
        cards += (f'<li class="sa-card {state}" style="--c:{colour}" data-fx="{motion}" data-title="{q(a["title"])}">{_badge(n, 68)}'
                  f'<div class="sa-body"><h3>{q(a["title"])}</h3><p class="sa-need">{_days(a["days"])} in a row</p>'
                  f'{_bar(a["title"], a["pct"])}<p class="sa-status">{status}</p>{extra}</div></li>')
    gap = (' Some days fall outside any session you belong to; there is no attendance record for them, so the streak does not carry over them.'
           if data["uncovered_days"] else "")
    return (f'<section class="section sa" data-streaks="{int(participant_id)}" data-count="{data["count"]}">'
            f'<div class="head"><h2 class="h2">Streak achievements</h2></div><p class="sa-lead">{head}</p>'
            f'<p class="muted small">{summary}</p><ol class="sa-grid">{cards}</ol>'
            f'<p class="muted small">Uses the same streak rules as the rest of Winter Arc, including Streak Freezes. The lifetime streak carries '
            f'across sessions that follow each other day by day.{gap} These titles are permanent and carry no points.</p></section>')


def _bar(title, pct):
    return (f'<div class="sa-bar" role="progressbar" aria-label="{q(title)} progress" aria-valuemin="0" aria-valuemax="100" '
            f'aria-valuenow="{pct}"><i style="width:{pct}%"></i></div>')


def gallery(items):
    """Community view of all ten titles. `items` come from gallery.titles()."""
    cards = "".join(
        f'<li class="sa-card {a["state"]}" style="--c:{BADGES[n][0]}">{_badge(n, 68)}<div class="sa-body"><h3>{q(a["title"])}</h3>'
        f'<p class="sa-need">{q(a["description"])}</p>{_bar(a["title"], a["pct"])}<p class="sa-status">{q(a["status"])}</p>'
        f'{"<p>" + q(a["you"]) + "</p>" if a["you"] else ""}</div></li>' for n, a in enumerate(items))
    return f'<ol class="sa-grid">{cards}</ol>'
