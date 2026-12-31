"""web_companions.py - decorative floating companions (Phase 5, part 2). Markup only; motion is in companions.css."""
import web_characters as wc
from web_doctor import doctor

# Arc Bot had no artwork in the project, so this is a new, small original drawing.
_BOT = ('<svg viewBox="0 0 80 90" aria-hidden="true" focusable="false">'
        '<path d="M40 20V9" stroke="#d9b45a" stroke-width="3"/><circle cx="40" cy="8" r="4" fill="#fff0b8"/>'
        '<rect x="12" y="20" width="56" height="44" rx="18" fill="url(#cg-night)" stroke="#d9b45a" stroke-width="1.6"/>'
        '<rect x="20" y="30" width="40" height="21" rx="10" fill="#120a24"/>'
        '<circle cx="31" cy="40" r="4.5" fill="url(#cg-eye)"/><circle cx="49" cy="40" r="4.5" fill="url(#cg-eye)"/>'
        '<path d="M26 68h28l-6 14H32z" fill="url(#cg-violet)"/></svg>')

ART = {"doctor": lambda: doctor("welcome", 56, decorative=True), "owl": wc.owl, "fox": wc.fox,
       "phoenix": lambda: wc.phoenix("perched"), "bot": lambda: _BOT}

# page -> (characters in priority order, CSS selector the roost is placed before). Pages not listed stay quiet.
CAST = {"home": (("doctor", "bot"), "main .section"),
        "leaderboard": (("phoenix", "fox"), ".podium"),
        "streaks": (("fox", "owl"), "main table, main .section"),
        "stats": (("owl", "bot"), "main .section"),
        "calendar": (("owl",), "main .section"),
        "participants": (("fox", "doctor"), "main .grid, main .section"),
        "gallery": (("phoenix", "owl"), "main .section"),
        "ranks": (("phoenix",), ".rank-ladder"),
        "sessions": (("bot",), "main .grid"),
        "me": (("owl",), "main .section")}


def companions(page: str) -> str:
    if page not in CAST:
        return ""
    names, anchor = CAST[page]
    figs = "".join(f'<span class="cmp cmp-{n}" data-cmp="{n}"><span class="cmp-bob"><i></i><i></i><i></i>'
                   f'<span class="cmp-art">{ART[n]()}</span></span></span>' for n in names)
    return f'{wc.character_defs()}<template id="cmp-cast" data-anchor="{anchor}">{figs}</template>'
