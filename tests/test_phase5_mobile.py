"""Phase 5 part 9: the phone stylesheet is served and loaded after every other style."""
import web_theme


def test_mobile_styles_load_last():
    assert "mobile.css" in web_theme.STATIC_FILES
    page = web_theme.layout("T", "", "home")
    assert page.index("/static/mobile.css") > page.index("/static/quality.css")
    css = (web_theme.STATIC_DIR / "mobile.css").read_text()
    assert css.count("{") == css.count("}")
