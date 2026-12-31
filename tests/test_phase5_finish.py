from web_theme import STATIC_FILES, layout


def test_finish_assets_served_on_every_page():
    html = layout("t", "", "home")
    for name in ("finish.css", "finish.js"):
        assert name in STATIC_FILES and f"/static/{name}" in html
