"""
web_characters.py - original WINTER ARC characters as inline SVG: Phoenix (comebacks, completion), Study Owl (focus), Arc Fox (streaks).

Drawn from scratch for this project in the site's palette (black, deep violet, restrained gold). No external assets, no fonts.
Shared gradients live in ONE hidden <defs> block per page (`character_defs()`); each character just references them.
Every character is decorative (aria-hidden); anything meaningful is announced in the surrounding HTML.
"""

DEFS = '''<svg width="0" height="0" style="position:absolute" aria-hidden="true" focusable="false"><defs>
<linearGradient id="cg-gold" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#8a5a12"/><stop offset=".45" stop-color="#d9b45a"/><stop offset="1" stop-color="#fff0b8"/></linearGradient>
<linearGradient id="cg-violet" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#2a1752"/><stop offset=".5" stop-color="#6d3fe0"/><stop offset="1" stop-color="#c4b5fd"/></linearGradient>
<linearGradient id="cg-ember" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#8b5cf6" stop-opacity="0"/><stop offset=".5" stop-color="#d9b45a" stop-opacity=".85"/><stop offset="1" stop-color="#fff0b8"/></linearGradient>
<linearGradient id="cg-tail" x1="1" y1="0" x2="0" y2="0"><stop offset="0" stop-color="#e9c46a"/><stop offset=".55" stop-color="#8b5cf6" stop-opacity=".75"/><stop offset="1" stop-color="#4c1d95" stop-opacity="0"/></linearGradient>
<linearGradient id="cg-body" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#f6dc92"/><stop offset=".5" stop-color="#d9b45a"/><stop offset="1" stop-color="#8b5cf6"/></linearGradient>
<linearGradient id="cg-night" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#4a2c93"/><stop offset="1" stop-color="#1b1033"/></linearGradient>
<linearGradient id="cg-belly" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#e7dcff"/><stop offset="1" stop-color="#a78bfa"/></linearGradient>
<radialGradient id="cg-eye" cx=".5" cy=".5" r=".5"><stop offset="0" stop-color="#fff6cf"/><stop offset=".6" stop-color="#e9c46a"/><stop offset="1" stop-color="#b4781f"/></radialGradient>
<linearGradient id="cg-fox" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#9a6bff"/><stop offset=".55" stop-color="#6d3fe0"/><stop offset="1" stop-color="#3b1b8c"/></linearGradient>
<linearGradient id="cg-foxtail" x1="0" y1="1" x2="1" y2="0"><stop offset="0" stop-color="#4a2c93"/><stop offset=".55" stop-color="#8b5cf6"/><stop offset="1" stop-color="#e9c46a"/></linearGradient>
</defs></svg>'''


def character_defs() -> str:
    return DEFS


# ----------------------------------------------------------------------------------------------- Phoenix
def _feather(angle, length, width, fill, op=1.0):
    """One wing feather: a pointed leaf from the shoulder (0,0) along +x, rotated by `angle` degrees."""
    L, w = length, width
    return (f'<path transform="rotate({angle})" fill="{fill}" fill-opacity="{op}" '
            f'd="M0 0 C {L * .22:.1f} {-w:.1f}, {L * .62:.1f} {-w * 1.05:.1f}, {L:.1f} {-w * .2:.1f} C {L * .64:.1f} {w * .55:.1f}, {L * .26:.1f} {w * .55:.1f}, 0 0 Z"/>')


def _wing(cls, feathers, fill_a, fill_b, extra=""):
    parts = []
    for i, (ang, ln, w) in enumerate(feathers):
        parts.append(_feather(ang, ln, w, fill_a if i % 2 == 0 else fill_b))
    return f'<g class="{cls}" style="transform-origin:116px 80px"><g transform="translate(116 80)">{"".join(parts)}{extra}</g></g>'


def phoenix(extra_class="") -> str:
    """The Phoenix in flight pose (faces right). The two wings carry CSS classes so the page can flap or fold them."""
    far = [(-168, 118, 15), (-152, 124, 16), (-136, 118, 15), (-120, 106, 13), (-104, 90, 12)]
    near = [(-172, 128, 17), (-154, 136, 18), (-136, 128, 17), (-118, 112, 15), (-100, 94, 13), (-84, 74, 11)]
    tail = ('<g class="phx-tail">'
            '<path fill="url(#cg-tail)" d="M68 112 C 46 116, 28 132, 2 162 C 30 152, 54 142, 78 126 Z"/>'
            '<path fill="url(#cg-tail)" opacity=".9" d="M68 108 C 42 104, 20 110, -2 124 C 24 124, 48 124, 76 120 Z"/>'
            '<path fill="url(#cg-tail)" opacity=".75" d="M72 116 C 58 132, 52 150, 42 172 C 62 158, 78 142, 86 124 Z"/>'
            '<path fill="url(#cg-ember)" opacity=".7" d="M64 110 C 38 94, 18 90, -8 96 C 18 106, 42 112, 68 116 Z"/></g>')
    body = ('<path fill="url(#cg-body)" d="M160 62 C 140 58, 114 64, 94 80 C 80 91, 68 104, 58 118 C 84 126, 114 120, 138 104 C 154 94, 166 82, 168 72 Z"/>'
            '<path fill="#fff" fill-opacity=".2" d="M152 66 C 130 68, 108 78, 92 92 C 114 88, 138 80, 156 72 Z"/>'
            '<path fill="#4c1d95" fill-opacity=".28" d="M96 104 C 112 112, 134 106, 150 94 C 138 112, 112 120, 90 112 Z"/>')
    head = ('<g class="phx-head">'
            '<path fill="url(#cg-gold)" d="M148 56 C 140 42, 126 30, 108 24 C 124 30, 134 42, 138 56 Z"/>'
            '<path fill="url(#cg-gold)" opacity=".85" d="M154 54 C 150 36, 140 22, 126 12 C 142 20, 152 34, 158 52 Z"/>'
            '<path fill="url(#cg-violet)" opacity=".9" d="M160 54 C 160 38, 156 24, 148 12 C 162 22, 168 38, 166 56 Z"/>'
            '<circle cx="160" cy="66" r="12.5" fill="url(#cg-body)"/>'
            '<path fill="#fff0b8" d="M170 61 L190 68 L170 74 C 173 70, 173 65, 170 61 Z"/>'
            '<path fill="#c9892b" d="M170 68 L190 68 L170 74 Z"/>'
            '<circle cx="162" cy="63" r="3.2" fill="#1b1033"/><circle cx="163.1" cy="62" r="1.1" fill="#fff0b8"/></g>')
    return (f'<svg class="phx {extra_class}" viewBox="-10 0 210 170" role="presentation" aria-hidden="true" focusable="false" overflow="visible">'
            + tail + _wing("phx-wing far", far, "url(#cg-violet)", "#4c1d95")
            + body + head
            + _wing("phx-wing near", near, "url(#cg-gold)", "url(#cg-violet)") + '</svg>')


# ----------------------------------------------------------------------------------------------- Study Owl
def owl(extra_class="") -> str:
    chevrons = "".join(f'<path d="M{44 - 9} {70 + i * 9} l9 7 l9 -7" fill="none" stroke="#7a5bd0" stroke-width="2.2" stroke-linecap="round" opacity=".65"/>' for i in range(3))
    return (f'<svg class="owl {extra_class}" viewBox="0 0 88 100" role="presentation" aria-hidden="true" focusable="false">'
            '<path d="M44 94 C 18 94, 8 74, 12 52 C 14 36, 24 24, 44 24 C 64 24, 74 36, 76 52 C 80 74, 70 94, 44 94 Z" fill="url(#cg-night)"/>'
            '<path d="M44 90 C 28 90, 22 76, 24 62 C 28 56, 36 54, 44 54 C 52 54, 60 56, 64 62 C 66 76, 60 90, 44 90 Z" fill="url(#cg-belly)" opacity=".92"/>'
            + chevrons +
            '<path d="M12 40 L16 12 L30 28 Z" fill="#2a1752"/><path d="M76 40 L72 12 L58 28 Z" fill="#2a1752"/>'
            '<path d="M17 20 L19.6 14 L25 24 Z" fill="#d9b45a" opacity=".8"/><path d="M71 20 L68.4 14 L63 24 Z" fill="#d9b45a" opacity=".8"/>'
            '<path d="M8 62 C 2 72, 8 86, 18 90 C 14 78, 14 70, 16 60 Z" fill="#2a1752"/><path d="M80 62 C 86 72, 80 86, 70 90 C 74 78, 74 70, 72 60 Z" fill="#2a1752"/>'
            '<g class="owl-eyes"><circle cx="30" cy="44" r="13" fill="#120a24" stroke="#d9b45a" stroke-width="1.6"/><circle cx="58" cy="44" r="13" fill="#120a24" stroke="#d9b45a" stroke-width="1.6"/>'
            '<circle cx="30" cy="44" r="8" fill="url(#cg-eye)"/><circle cx="58" cy="44" r="8" fill="url(#cg-eye)"/>'
            '<circle class="owl-pupil" cx="31" cy="45" r="3.6" fill="#120a24"/><circle class="owl-pupil" cx="59" cy="45" r="3.6" fill="#120a24"/>'
            '<circle cx="32.4" cy="43" r="1.2" fill="#fff"/><circle cx="60.4" cy="43" r="1.2" fill="#fff"/>'
            '<rect class="owl-lid" style="transform-box:fill-box;transform-origin:50% 0;transform:scaleY(0)" x="17" y="31" width="26" height="26" rx="13" fill="#2a1752"/><rect class="owl-lid" style="transform-box:fill-box;transform-origin:50% 0;transform:scaleY(0)" x="45" y="31" width="26" height="26" rx="13" fill="#2a1752"/></g>'
            '<path d="M40 52 L44 61 L48 52 Z" fill="#d9b45a"/>'
            '<path d="M30 94 l-3 4 M38 95 l-2 4 M50 95 l2 4 M58 94 l3 4" stroke="#d9b45a" stroke-width="2.4" stroke-linecap="round"/></svg>')


# ----------------------------------------------------------------------------------------------- Arc Fox
def fox(extra_class="") -> str:
    return (f'<svg class="fox {extra_class}" viewBox="0 0 120 100" role="presentation" aria-hidden="true" focusable="false">'
            '<g class="fox-tail" style="transform-origin:84px 78px"><path fill="url(#cg-foxtail)" d="M84 80 C 104 78, 118 62, 114 40 C 112 30, 106 24, 100 22 C 104 36, 98 52, 80 62 Z"/>'
            '<path fill="#fff6d8" d="M114 40 C 112 30, 106 24, 100 22 C 102 30, 106 36, 108 44 Z"/></g>'
            '<path fill="url(#cg-fox)" d="M30 94 C 22 74, 30 58, 48 54 C 64 52, 84 60, 86 78 C 88 88, 82 94, 74 94 Z"/>'
            '<path fill="#efe6ff" opacity=".92" d="M40 94 C 38 80, 46 68, 56 66 C 62 76, 62 88, 58 94 Z"/><ellipse cx="42" cy="95" rx="9" ry="3.6" fill="#2a1752"/><ellipse cx="68" cy="95" rx="9" ry="3.6" fill="#2a1752"/>'
            '<g class="fox-head"><path fill="#2a1752" d="M22 40 L26 8 L44 26 Z"/><path fill="#2a1752" d="M66 40 L62 8 L44 26 Z" transform="translate(0 0)"/>'
            '<path fill="#d9b45a" opacity=".85" d="M27 28 L28.6 15 L37 24 Z"/><path fill="#d9b45a" opacity=".85" d="M61 28 L59.4 15 L51 24 Z"/>'
            '<path fill="url(#cg-fox)" d="M20 36 L44 26 L68 36 C 72 52, 62 66, 44 74 C 26 66, 16 52, 20 36 Z"/>'
            '<path fill="#f1e9ff" d="M44 74 C 34 68, 24 58, 24 48 C 32 52, 38 58, 44 60 C 50 58, 56 52, 64 48 C 64 58, 54 68, 44 74 Z"/>'
            '<path fill="#fff" fill-opacity=".14" d="M44 28 L66 36 C 68 40, 66 44, 62 46 C 56 40, 50 34, 44 28 Z"/>'
            '<path class="fox-eye" fill="url(#cg-eye)" d="M27 41 C 31 37, 37 38, 39 43 C 35 46, 30 46, 27 41 Z"/><path class="fox-eye" fill="url(#cg-eye)" d="M61 41 C 57 37, 51 38, 49 43 C 53 46, 58 46, 61 41 Z"/>'
            '<ellipse cx="33.5" cy="42.4" rx="1.1" ry="2.4" fill="#120a24"/><ellipse cx="54.5" cy="42.4" rx="1.1" ry="2.4" fill="#120a24"/>'
            '<path fill="#120a24" d="M40 60 L48 60 L44 65 Z"/></g></svg>')


CHARACTERS = {"phoenix": phoenix, "owl": owl, "fox": fox}
