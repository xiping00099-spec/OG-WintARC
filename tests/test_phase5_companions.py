import web_companions as c
from web_theme import STATIC_FILES, layout


def test_every_cast_renders_and_quiet_pages_stay_empty():
    for page, (names, anchor) in c.CAST.items():
        html = c.companions(page)
        assert html.count('data-cmp="') == len(names) and anchor in html
    for page in ("admin", "about", "settings"):
        assert c.companions(page) == ""


def test_layout_loads_assets_and_cast():
    html = layout("Home", "<p>x</p>", "home")
    assert "/static/companions.css" in html and 'id="cmp-cast"' in html
    assert {"companions.css", "companions.js"} <= set(STATIC_FILES)
