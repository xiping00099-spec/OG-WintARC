"""Phase 2.5: the redesigned Creator page. Content preserved, nothing invented, safe, light, accessible. (Motion itself: tests/browser/creator_e2e.js)"""
import re

import pytest

import config
import web_characters as wc
from test_web import get, no_cache, site, text  # noqa: F401  (fixtures)

C = config.CREATOR


def page(site):
    return text(get(site.base + "/about"))


def test_every_existing_creator_detail_and_link_is_preserved(site):
    html = page(site)
    assert C["name"].replace("&", "&amp;") in html or "Aʀcᴀɴᴇ ( OG ASSOCIATION )" in html
    assert 'id="creator-name"' in html and 'class="name"' in html and "About the Creator" in html
    assert f'href="{config.creator_telegram_url()}"' in html and f'@{C["telegram_username"]}' in html
    # the two original paragraphs and the four principles, word for word
    assert "WINTER ARC is a study challenge built on a simple belief: lasting progress comes from showing up every day, not from rare bursts of effort." in html
    assert ("Each day, participants set a target, study with focus and report honestly. An admin reviews every report before it counts, "
            "so every number on this site is earned rather than claimed.") in html
    for title, sub in (("Discipline", "show up on purpose"), ("Consistency", "day after day"), ("Focused study", "deep, undistracted work"), ("Personal growth", "a little better each day")):
        assert title in html and sub in html
    assert "Questions, feedback or ideas? Message" in html and 'class="doctor' in html  # Dr. Arc and the contact line are still there
    assert "Created by" in html and "About the Creator" in html  # footer attribution


def test_nothing_about_the_creator_is_invented_and_the_only_external_link_is_telegram(site):
    html = page(site)
    external = set(re.findall(r'href="(https?://[^"]+)"', html))
    assert external == {config.creator_telegram_url()}  # no other outside links, no mail/phone/social handles
    for invented in ("mailto:", "tel:", "linkedin", "instagram", "twitter", "github.com", "@gmail", "years of experience", "founder", "ceo",
                     "certified", "degree", "graduate", "award", "interview", "featured in"):
        assert invented not in html.lower(), invented
    # the new sections only describe the project: every internal link is a real page of this site
    for href in re.findall(r'<a href="(/[^"]*)"', html):
        path = href.split("?")[0]
        assert path in ("/", "/leaderboard", "/calendar", "/streaks", "/stats", "/sessions", "/ranks", "/participants", "/about", "/settings", "/admin", "/session", "/me", "/gallery"), href
        assert get(site.base + href)[0] in (200, 302)  # /admin redirects visitors to its login page


def test_project_numbers_are_live_database_facts(site, conn):
    html = page(site)
    sess = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    people = conn.execute("SELECT COUNT(DISTINCT participant_id) FROM session_members").fetchone()[0]
    reports_n = conn.execute("SELECT COUNT(*) FROM daily_reports WHERE status='approved'").fetchone()[0]
    for label, n in (("Sessions", sess), ("Participants", people), ("Approved reports", reports_n)):
        assert re.search(rf"{label}</div>.*?data-to=\"{n}\"|{label}.{{0,200}}>{n}<", html, re.S), (label, n)


def test_page_loads_its_own_assets_and_never_uses_inline_script_or_handlers(site):
    html = page(site)
    assert '/static/creator.css?v=' in html and '/static/creator.js?v=' in html and html.count("<canvas") == 1
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html)  # no inline scripts: the CSP forbids them
    assert not re.search(r"\son(click|load|error|mouseover|focus)=", html, re.I) and "javascript:" not in html.lower() and "style=\"position:absolute\"" in html
    code, body, headers = get(site.base + "/static/creator.js")
    assert code == 200 and headers["Content-Type"].startswith("application/javascript") and "default-src 'none'" in headers["Content-Security-Policy"]
    assert get(site.base + "/static/creator.css")[2]["Content-Type"].startswith("text/css")
    assert "eval(" not in body.decode() and "innerHTML" not in body.decode() and "document.write" not in body.decode()  # nothing dynamic-injection-shaped


def test_the_page_is_light(site):
    js, css = get(site.base + "/static/creator.js")[1], get(site.base + "/static/creator.css")[1]
    assert len(js) < 16_000 and len(css) < 17_000  # no libraries, no images, no fonts: a few KB of hand-written code
    assert "filter:blur" not in css.decode().replace(" ", "")  # blur is expensive to animate: it is not animated anywhere
    assert page_size(site) < 60_000
    assert b"requestAnimationFrame" in js and b"visibilitychange" in js  # pauses when the tab is hidden


def page_size(site):
    return len(get(site.base + "/about")[1])


def test_reduced_motion_and_failsafes_are_built_in(site):
    css, js = get(site.base + "/static/creator.css")[1].decode(), get(site.base + "/static/creator.js")[1].decode()
    boot = get(site.base + "/static/boot.js")[1].decode()
    assert "prefers-reduced-motion:reduce" in css.replace(" ", "") and 'html[data-motion=reduce] .cr-gate' in css and "visibility:visible!important" in css.replace(" ", "")
    assert "prefers-reduced-motion: reduce" in js and "data-motion" in js  # the script never animates when the visitor asked for calm
    assert "cin-pending" in boot and "data-motion') !== 'reduce'" in boot.replace('"', "'") and "'never'" in boot  # hold the content only when the film will play
    assert "sessionStorage" in boot  # once per browser tab, not on every visit
    assert "cr-armed" in css and "crFailsafe" in css  # if the script never loads, the content is released by CSS alone (no blank page)
    html = page(site)
    assert "hidden" not in re.search(r'<div class="cr-content".*?>', html).group(0)  # server-rendered content is never hidden: no-JS visitors see it all


def test_accessibility_of_the_gate_and_characters(site):
    html = page(site)
    gate = re.search(r'<div class="cr-gate".*?</div></div>', html, re.S).group(0)
    assert 'role="dialog"' in gate and 'aria-modal="true"' in gate and "aria-label=" in gate
    assert "<button" in gate and gate.count("<button") == 2 and "Awaken the Phoenix" in gate and "Skip the introduction" in gate  # real buttons, a skip for everyone
    assert html.count('aria-hidden="true"') >= 10  # decorative art is hidden from screen readers
    for tag in re.findall(r"<svg[^>]*>", html.split("</header>")[1]):  # every inline SVG is either hidden from screen readers or has a real label
        assert 'aria-hidden="true"' in tag or ('role="img"' in tag and "aria-label=" in tag), tag
    assert 'aria-label="Open @' in html  # the handle button is named
    assert html.count("<h1") == 1  # one top-level heading


def test_characters_are_original_valid_inline_svg_and_share_one_set_of_gradients():
    defs = wc.character_defs()
    ids = set(re.findall(r'id="(cg-[a-z]+)"', defs))
    for name, art in (("phoenix", wc.phoenix()), ("owl", wc.owl()), ("fox", wc.fox())):
        assert art.startswith("<svg") and art.endswith("</svg>") and 'aria-hidden="true"' in art and "<script" not in art and "href=" not in art
        used = set(re.findall(r"url\(#(cg-[a-z]+)\)", art))
        assert used and used <= ids, (name, used - ids)  # every gradient it uses is defined exactly once, in the shared block
        assert "xlink" not in art and "<image" not in art and "<foreignObject" not in art  # no external or embedded resources
    assert wc.phoenix("flying").count('class="phx-wing') == 2  # the two wings the page animates


def test_no_participant_data_leaks_through_the_new_page(site):
    html = page(site)
    for private in ("telegram_user_id", "7000", "7001", "owner_participant_id", "password", "SECRET"):
        assert private not in html
