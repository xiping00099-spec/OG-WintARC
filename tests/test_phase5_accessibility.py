"""Phase 5 part 10: accessibility and performance regressions."""
from pathlib import Path

import web_charts
import web_me

ROOT = Path(__file__).resolve().parents[1]


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def test_chart_points_are_named_images_inside_a_group():
    html = web_charts.line_chart([1, 2], ["a", "b"], ["one", "two"], "Demo")
    assert 'role="group" aria-label="Demo"' in html
    assert 'tabindex="0" role="img" aria-label="one"' in html


def test_avatars_load_lazily():
    assert 'loading="lazy"' in web_me.avatar_html("abc", "Demo Person")


def test_menu_focus_and_tooltip():
    js = read("web_static/app.js")
    assert "mb.focus()" in js and "header.contains" in js
    assert "tip.setAttribute('aria-hidden', 'true')" in js


def test_only_public_html_is_compressed():
    src = read("web.py")
    block = src[src.index("zipped = ("):src.index("self.send_response(status)", src.index("zipped = ("))]
    assert '"/admin", "/me", "/login", "/logout"' in block
