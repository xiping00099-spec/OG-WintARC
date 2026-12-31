"""Developer tool (not needed at runtime): rasterise the original gold line-art students and emblem into chart_assets/*.png."""
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
FILL = "#0c0917"  # near the header colour, so nearer shapes hide the lines behind them


def p(d, w=1.7, fill=FILL, o=1):
    return f'<path d="{d}" fill="{fill}" stroke="url(#g)" stroke-width="{w * 1.3:.2f}" opacity="{o}"/>'


def line(d, w=1.1, o=.9):
    return p(d, w, "none", o)


def svg(vw, vh, body):
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {vw} {vh}" width="{vw * 3}" height="{vh * 3}">
<defs><linearGradient id="g" gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="0" y2="{vh}">
<stop offset="0" stop-color="#f1d79a"/><stop offset="1" stop-color="#a8823f"/></linearGradient></defs>
<g stroke-linecap="round" stroke-linejoin="round">{body}</g></svg>"""


# composed young man, three-quarter view, tousled hair, blazer and tie
MALE = "".join([
    p("M22 299C26 244 34 205 68 190L104 172L150 170L186 188C214 200 220 244 224 299"),
    line("M68 190C60 222 58 262 62 299M186 188C190 224 186 262 190 299M45 299C45 270 48 245 57 228M207 299C205 268 201 244 193 226"),
    p("M106 142L104 176L126 200L148 172L144 138"), line("M107 152C118 168 132 168 144 150"),
    p("M104 172L90 186L110 210L126 192Z"), p("M148 170L162 182L144 208L126 192Z"),
    p("M122 193H131L135 204L129 209L134 270L126 286L119 270L123 209L118 203Z"),
    p("M90 186L76 196L90 214L78 220L122 299L110 210Z"), p("M162 182L176 192L164 212L176 218L134 299L144 208Z"),
    line("M160 244H186L184 250H161Z"),
    p("M84 76C82 112 92 134 108 148Q122 162 130 160C146 152 166 128 169 96C172 58 140 40 110 46C94 50 85 62 84 76Z"),
    line("M95 103Q105 99 116 104M137 103Q148 97 160 101", 2.2), line("M99 108Q106 112 113 108M141 108Q148 111 156 106", 1.1),
    line("M106 104Q108 109 104 110M149 102Q151 108 146 109", 2.4), line("M94 94L116 96M137 95L160 91", 1.4),
    line("M128 108L124 127L130 129M116 141Q126 144 138 139"),
    p("M80 118C68 104 66 84 70 68L58 74C62 56 74 42 88 36L80 32C98 20 118 16 134 22L138 12C148 18 154 24 156 30"
      "C172 32 184 46 184 64L194 70L182 74C186 92 180 112 168 128L170 100L164 110C164 94 160 84 154 74"
      "C154 88 150 96 144 100C146 86 142 74 136 66C132 84 122 94 106 102C114 88 116 78 114 68C108 82 98 90 88 94"
      "L92 80C86 90 82 102 80 118Z", 1.9),
    line("M92 44C108 32 132 30 148 40M100 60C108 48 122 42 136 42M150 46C164 54 172 68 172 86M140 30C128 34 118 44 112 56"
         "M78 60C82 52 88 48 96 44", .9, .75),
])

# poised young woman, high side ponytail, ribbon, arms crossed
FEMALE = "".join([
    p("M146 36C176 14 214 34 218 82C222 130 208 160 222 204C232 232 232 258 214 286C216 262 206 250 196 232"
      "C198 254 190 268 178 276C188 236 172 210 174 170C176 120 188 82 150 58Z"),
    line("M160 40C194 40 206 72 204 108C202 146 192 176 208 212C218 232 220 250 214 270M170 56C188 72 192 96 188 130"
         "C182 170 184 204 196 232M205 190C202 214 204 226 214 244", .9, .75),
    p("M68 86C58 136 70 176 52 214C74 208 90 184 92 150L152 150C154 188 168 206 184 214C166 172 178 126 170 86Z"),
    p("M46 299C50 236 56 200 86 188L108 174L138 174L164 188C192 200 196 238 198 299"),
    p("M110 148V176L123 190L137 176V146"),
    p("M110 174L96 186L112 206L123 190Z"), p("M136 174L150 186L134 206L123 190Z"),
    line("M96 186L86 194L100 212L120 244M150 186L160 194L146 212L128 244"),
    p("M123 193L99 184L103 206L123 197L143 206L147 184Z"), p("M119 198L110 226L120 221L123 200L126 221L137 226L127 198Z"),
    p("M123 188a6 6 0 1 0 .1 0Z"),
    # crossed arms
    p("M60 222C52 244 50 262 60 270C92 284 132 274 172 248L162 230C132 248 104 256 80 248L84 214Z"),
    p("M186 222C196 244 196 264 184 272C152 288 112 274 76 250L88 232C114 250 142 258 166 246L162 214Z"),
    p("M76 250C68 240 68 232 76 228L96 236L92 244L102 246L96 252L104 256L90 260Z", 1.3),
    line("M166 232L174 252M70 254L86 264M66 299C66 290 68 284 72 280M178 299C178 290 176 284 172 280"),
    p("M88 82C86 116 96 134 108 146Q118 157 124 157Q132 156 142 144C154 130 160 112 158 82C154 52 92 52 88 82Z"),
    line("M95 108Q104 102 116 107M130 107Q142 101 152 107", 2.3), line("M100 113Q106 117 112 113M134 113Q141 117 148 112"),
    line("M106 109Q107 114 104 115M141 109Q142 114 138 115", 2.4),
    line("M123 116L121 129L125 130M115 141Q123 144 132 140"),
    p("M80 140C68 90 72 36 122 28C170 26 180 70 166 142C160 122 162 100 156 86L154 100C146 96 142 84 142 72"
      "L138 98C132 92 128 82 128 72L124 100C118 94 114 84 114 72L108 99C104 92 101 84 101 76L94 101L92 86"
      "C86 104 86 122 80 140Z", 1.9),
    line("M122 30C104 40 94 56 90 78M122 30C118 46 116 58 114 72M124 30C132 44 134 58 134 70M126 30C148 40 156 58 156 82", .9, .75),
    p("M146 34L162 28L168 48L152 54Z"), line("M146 32C138 22 140 12 150 6C148 16 152 24 162 28", 1.3),
])

FEATHERS = "".join(p(f"M{150 - 14} {44 + i * 9}C{112 - i * 6} {20 + i * 12} {70 + i * 9} {18 + i * 13} {32 + i * 17} {22 + i * 13}"
                     f"C{58 + i * 15} {42 + i * 12} {100 + i * 5} {56 + i * 9} {150 - 14} {54 + i * 9}Z", 1.6, "#8a6a34") for i in range(4))
EMBLEM = (f'{FEATHERS}<g transform="translate(300 0) scale(-1 1)">{FEATHERS}</g>'
          + p("M146 30H154L152 178L150 190L148 178Z", 1.4, "url(#g)") + p("M150 12a10 10 0 1 0 .1 0Z", 1.4, "url(#g)")
          + line("M150 164C128 154 130 138 150 130C174 120 176 102 150 94C122 86 122 66 140 62", 5.5, 1)
          + line("M150 164C172 154 170 138 150 130C126 120 124 102 150 94C178 86 178 66 160 62", 5.5, 1)
          + p("M140 62l-9-3 5-7 11 6ZM160 62l9-3-5-7-11 6Z", 1.4, "url(#g)"))

ART = {"strategist": (240, 300, MALE), "tactician": (250, 300, FEMALE), "emblem": (300, 196, EMBLEM)}

with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page()
    for name, (w, h, body) in ART.items():
        page.set_viewport_size({"width": w * 3, "height": h * 3})
        page.set_content(f"<style>html,body{{margin:0;background:transparent}}svg{{display:block}}</style>{svg(w, h, body)}")
        page.screenshot(path=str(ROOT / "chart_assets" / f"{name}.png"), omit_background=True)
    browser.close()
