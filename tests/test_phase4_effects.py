"""Phase 4 (3): podium, Top 5 emphasis, talking Dr. Arc."""
import re
from datetime import date, datetime
from pathlib import Path

import pytest

import config
import database as db
import participants as ppl
import reports
import web
from conftest import approved_report
from test_phase3_web import _fresh, call, login, site  # noqa: F401

STATIC = Path(web.__file__).parent / "web_static"


def fill(conn, session, names_mins):
    config.now_func = lambda: datetime(2026, 11, 10, 12, 0, tzinfo=config.TZ)
    out = []
    for i, (name, mins) in enumerate(names_mins):
        p = ppl.register(conn, name, "dummy", session["id"], telegram_user_id=8000 + i)
        for d in range(1, 8):
            approved_report(conn, p, session, date(2026, 11, d), indep=mins)
        out.append(p)
    return out


def test_podium_is_in_reading_order_with_safe_markup(site, conn, session):
    fill(conn, session, [("<i>Zed</i>", 600)])
    html = call(f"{site.base}/leaderboard")[1]
    pods = re.findall(r'<li class="pod (gold|silver|bronze) p(\d)"', html)
    assert [m for m, _ in pods] == ["gold", "silver", "bronze"] and [p for _, p in pods] == ["0", "1", "2"]   # DOM order 1-2-3; CSS places 2-1-3
    assert "&lt;i&gt;Zed&lt;/i&gt;" in html and "<i>Zed</i>" not in html
    assert 'data-podium' in html and "podium-tip" in html and 'aria-label="Top three"' in html
    # the avatar is NOT inside the profile link (a button inside a link is invalid and made taps navigate away)
    assert not re.search(r'<a [^>]*class="pod-name"[^>]*>(?:(?!</a>).)*pod-av', html)
    assert re.search(r'<span class="pod-av">.*?</span><a class="pod-name" href="/participant/\d+">', html)


def test_podium_handles_few_participants_and_other_pages(site, conn, session):
    html = call(f"{site.base}/leaderboard")[1]
    assert html.count('class="pod ') == 2                                     # the site fixture has 2 ranked people: no empty third place
    for kind in ("hours", "streak", "days", "avg"):
        assert call(f"{site.base}/leaderboard?kind={kind}")[0] == 200


def test_top5_rows_get_emphasis_classes(site, conn, session):
    fill(conn, session, [(f"P{i}", 300 + 20 * i) for i in range(7)])
    html = call(f"{site.base}/leaderboard")[1]
    rows = re.findall(r'<tr class="([^"]*)"><td class="rank"><span class="medal m\d+">(\d+)</span>', html)
    assert len(rows) >= 9
    for classes, rank in rows:                                                # the rule is on the DISPLAYED rank, so ties share the emphasis
        rank = int(rank)
        assert ("top5" in classes) == (rank <= 5) and ("top1" in classes) == (rank == 1) and classes.startswith("top ") == (rank <= 3), (classes, rank)
    assert any(int(r) > 5 for _, r in rows) and any("top5" in c for c, _ in rows)


def test_talking_doctor_lines_come_from_real_data(site, conn, session):
    pid = site.people[0]["id"]
    html = call(f"{site.base}/participant/{pid}")[1]
    m = re.search(r'class="doc-talk" data-say="([^"]+)"', html)
    assert m and "verified study" in m.group(1) and "net points" in m.group(1) and "streak" not in m.group(1) and 'aria-live="polite"' in html and 'class="doc-btn"' in html
    cookie, _, _ = login(site)
    mine = call(f"{site.base}/me", cookie=cookie)[1]
    say = re.search(r'class="doc-talk" data-say="([^"]+)"', mine).group(1)
    assert "task" in say or "Small steps" in say


def test_doctor_lines_me_branches():
    user = {"display_name": "Mira Rao"}
    lines = web.doctor_lines_me(user, {"total": 4, "done": 4}, {"moved": 3, "above": None, "cur_rank": 1}, None)
    assert "All 4 tasks done today. Brilliant, Mira!" in lines and any("climbed 3 places" in l for l in lines) and any("on top" in l for l in lines)
    lines = web.doctor_lines_me(user, {"total": 4, "done": 3}, {"moved": 0, "above": {"gap": 4, "name": "Sam Lee"}, "cur_rank": 3}, None)
    assert "1 task left today. You've got this, Mira!" in lines and "Only 5 points to pass Sam." in lines
    assert web.doctor_lines_me(user, None, None, None) == ["Small steps every day add up to big results."]


def test_effects_respect_reduced_motion_and_csp():
    js, css = (STATIC / "app.js").read_text(), (STATIC / "app.css").read_text()
    assert "if (reduced())" in js and "toast('Congratulations" in js          # no confetti when animations are reduced
    assert "innerHTML" not in js[js.index("Phase 4: talking Dr. Arc"):js.index("page-load focus")]   # messages are inserted as text, never as HTML
    assert "eval(" not in js and "html.js .podium .pod-step" in css            # hidden-before-reveal only applies when JavaScript runs
    assert "data-motion=reduce] *" in css                                      # the existing global switch that disables every animation
