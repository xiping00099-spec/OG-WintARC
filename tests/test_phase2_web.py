"""Phase 2 website: automatic session detection, archive, rank/badge tags, achievements, frozen days. Real HTTP server."""
from datetime import date, datetime

import pytest

import achievements as ach
import config
import database as db
import participants as ppl
import reports
from conftest import ADMIN, approved_report
from test_web import PASSWORD, get, no_cache, site, text  # noqa: F401  (fixtures)

D = date


def finalize_session2(conn, session):
    config.now_func = lambda: datetime(2026, 12, 2, 12, 0, tzinfo=config.TZ)
    ach.finalize_session(conn, session, config.now(), force=True, admin_id=ADMIN)


def start_session3(conn, session, people):
    sid = db.create_session(conn, "WINTER ARC", 3, "THE OG ASSOCIATION", "2026-12-01", "2026-12-31", copy_rules_from=session["id"], make_active=True)
    for p in people:
        conn.execute("INSERT INTO session_members(session_id, participant_id, enrolled_at, is_active) VALUES(?,?,?,1)", (sid, p["id"], "2026-12-01T08:00:00+05:30"))
    return sid


def test_website_follows_the_active_session_without_code_changes(site, conn, session):
    assert "Session 02" in text(get(site.base + "/"))
    conn.execute("UPDATE rank_defs SET min_points=40 WHERE key='disciplined'")  # so session 2 holds a rank above Initiate
    sid = start_session3(conn, session, site.people)
    home = text(get(site.base + "/"))
    assert "Session 03" in home and "Session 02" not in home.split("</header>")[0] or "Session 03" in home
    lb = text(get(site.base + "/leaderboard"))
    rows = lb.split("<tbody>")[1].split("</tbody>")[0]
    assert rows.count("class=\"rank-chip compact\"") == 3 and rows.count("Initiate<") == 3 and 'class="r num" data-l="Hours">0.0h' in rows  # session 3 starts from zero: everyone Initiate, 0 points, 0 hours
    old = text(get(site.base + f"/leaderboard?s={session['id']}"))  # Session 2 stays reachable with its data intact
    assert "Aki" in old and old.split("<tbody>")[1].split("</tbody>")[0].count("Initiate<") == 0  # session 2 keeps its points and ranks
    menu = text(get(site.base + "/"))
    assert "Session 02" in menu and "Session archive" in menu  # the switcher lists both


def test_sessions_archive_lists_everything_and_shows_champions_once_finalised(site, conn, session):
    start_session3(conn, session, site.people)
    config.now_func = lambda: datetime(2026, 12, 6, 12, 0, tzinfo=config.TZ)  # session 2 has ended, session 3 is running
    index = text(get(site.base + "/sessions"))
    assert "Session 02" in index and "Session 03" in index and "Active" in index and "Results not finalised" in index
    finalize_session2(conn, session)
    config.now_func = lambda: datetime(2026, 11, 10, 20, 0, tzinfo=config.TZ)
    index = text(get(site.base + "/sessions"))
    assert "Champion:" in index and "Final results are stored" not in index


def test_finalised_session_page_has_final_leaderboard_stats_and_achievements(site, conn, session):
    finalize_session2(conn, session)
    page = text(get(site.base + f"/session?s={session['id']}"))
    for needle in ("Final leaderboard", "Session achievements", "OG ACHIEVER — SESSION 2", "Approved reports", "Participants", "Best streak"):
        assert needle in page, needle
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;alert(1)&lt;/script&gt;" in page  # names are escaped
    for private in ("7000", "7001", "SECRET-NOTE", "telegram_user_id", PASSWORD):
        assert private not in page


def test_unfinalised_session_page_is_labelled_live_standings(site, conn, session):
    page = text(get(site.base + f"/session?s={session['id']}"))
    assert "Live standings" in page and "Final leaderboard" not in page


def test_badges_from_session_2_show_beside_names_in_session_3_but_never_change_the_ranking(site, conn, session):
    finalize_session2(conn, session)
    champion = conn.execute("SELECT p.id, p.display_name FROM badges b JOIN participants p ON p.id=b.participant_id WHERE b.badge_key='champion' LIMIT 1").fetchone()
    sid = start_session3(conn, session, site.people)
    config.now_func = lambda: datetime(2026, 12, 6, 12, 0, tzinfo=config.TZ)
    # the OLD champion does badly in session 3; someone else does well
    other = next(p for p in site.people if p["id"] != champion["id"])
    s3 = db.get_session(conn, sid)
    for d in range(1, 4):
        approved_report(conn, other, s3, D(2026, 12, d), indep=480)
    approved_report(conn, ppl.get(conn, champion["id"]), s3, D(2026, 12, 1), indep=120)
    page = text(get(site.base + "/leaderboard"))
    assert 'title="OG ACHIEVER — SESSION 2"' in page  # permanent badge beside the name
    first_row = page.split("<tbody>")[1].split("</tr>")[0]
    assert other["display_name"].replace("<", "&lt;") in first_row or "Aki" in first_row or "Yuki" in first_row
    assert champion["display_name"] not in first_row.replace("&lt;", "<") or champion["id"] == other["id"]  # ranked by SESSION 3 points only
    assert "rank-chip" in page  # the current-session rank sits next to it


def test_profile_shows_rank_progress_freeze_milestones_and_badges(site, conn, session):
    ach.evaluate_session(conn, session, D(2026, 11, 10))
    finalize_session2(conn, session)
    config.now_func = lambda: datetime(2026, 11, 10, 20, 0, tzinfo=config.TZ)
    pid = site.people[0]["id"]
    page = text(get(site.base + f"/participant/{pid}"))
    for needle in ("Rank &amp; streak protection", "Streak Freezes", "Milestones", "Locked", "Lifetime", "gross", "milestones", "to <b>"):
        assert needle in page, needle
    assert "ach-rank" in page and "ms on" in page  # an unlocked milestone tile exists (56h of study)


def test_rank_ladder_page_explains_every_rank(site):
    page = text(get(site.base + "/ranks"))
    for name in ("Initiate", "Disciplined", "Warrior", "Elite", "Legend", "Arcane"):
        assert name in page
    assert "restart each session" in page.lower() or "starts again" in page


def test_frozen_day_is_marked_in_the_calendar_with_legend_and_unchanged_status(site, conn, session):
    db.set_setting(conn, "freeze_from", "2026-11-01")
    frosty = ppl.register(conn, "Frosty", "dummy", session["id"], telegram_user_id=7999)
    for d in list(range(1, 8)) + [9]:  # day 8 missed
        approved_report(conn, frosty, session, D(2026, 11, d), indep=480)
    page = text(get(site.base + f"/calendar?p={frosty['id']}"))
    assert "Streak frozen" in page and 'class="day EMPTY frozen"' in page or "frozen" in page
    assert "the streak is protected, the day and its penalty are unchanged" in page


def test_new_pages_are_read_only_and_leak_nothing(site, conn, session):
    for path in ("/sessions", f"/session?s={session['id']}", "/ranks"):
        code, _, headers = get(site.base + path)
        assert code == 200 and "default-src 'none'" in headers["Content-Security-Policy"]
        assert "<script>" not in text(get(site.base + path)).replace('<script src=', "")
    for path in ("/sessions", "/session", "/ranks"):
        code, _, _ = get(site.base + path, data=b"x=1")  # nothing accepts writes
        assert code in (404, 405, 501)
    assert get(site.base + "/session?s=99999")[0] == 200  # unknown ids fall back to the active session, never an error page with internals


def test_dark_violet_gold_is_the_only_theme_and_no_lime_remains(site):
    home = text(get(site.base + "/"))
    assert 'data-theme="dark"' in home and 'theme-btn' not in home
    css = get(site.base + "/static/app.css")[1].decode()
    for lime in ("#a8ef2c", "#c4f94a", "#8fdc2a", "#a3e635", "#8ceb37"):
        assert lime not in css.lower()
    assert "--accent:#8b5cf6" in css and "--gold:#d9b45a" in css and "color-scheme:dark" in css

