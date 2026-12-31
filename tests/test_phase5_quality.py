from web_theme import STATIC_DIR, STATIC_FILES, layout


def test_quality_css_is_served_and_loaded_last():
    html = layout("t", "", "home")
    assert "quality.css" in STATIC_FILES
    head = html.split("</head>")[0]
    assert head.rfind("/static/quality.css") > head.rfind("/static/finish.css")


def test_quality_css_is_balanced():
    css = (STATIC_DIR / "quality.css").read_text()
    assert css.count("{") == css.count("}")
