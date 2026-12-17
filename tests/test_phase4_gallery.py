"""Phase 4 (2): personal bests and the achievement gallery."""
from datetime import date, datetime

import pytest

import achievements as ach
import bests
import config
import database as db
import gallery
import participants as ppl
import perf
import reports
from conftest import ADMIN, approved_report
from test_phase3_web import _fresh, call, login, site  # noqa: F401


@pytest.fixture
def league(conn, session):
    config.now_func = lambda: datetime(2026, 11, 12, 12, 0, tzinfo=config.TZ)
    db.set_setting(conn, "milestones_enabled", "1")
    db.set_setting(conn, "freeze_from", "2026-11-01")
    out = {}
    for i, (name, mins) in enumerate([("Alice", 480), ("Bob", 300)]):
        out[name] = ppl.register(conn, name, "dummy", session["id"], telegram_user_id=400 + i)
        for d in range(1, 11):
            m = mins + (150 if (name == "Bob" and d == 8) else 0)            # Bob's record day is the 8th
            approved_report(conn, out[name], session, date(2026, 11, d), indep=m)
    ach.evaluate_session(conn, session, config.today(), reports.build_summaries(conn, session, config.today()))
    return out


def summ(conn, session):
    return reports.build_summaries(conn, session, config.today(), only_active=False)


def test_personal_bests_match_the_records(conn, session, league):
    s = next(x for x in summ(conn, session) if x.name == "Bob")
    data = perf.build(conn, session, summ(conn, session), s.participant_id, config.today())
    items = {b["key"]: b for b in bests.compute(s, data, config.today())}
    assert items["long_day"]["on"] == date(2026, 11, 8) and items["long_day"]["value"] == "7h 30m"
    assert items["best_day"]["value"] == f"{max(r.points.gross for r in s.days.values() if r.points)} pts"
    assert items["best_rank"]["value"] == f"#{data['best_rank']}" and items["streak"]["value"] == f"{s.longest_streak} days"
    assert "green_run" not in items                                          # Bob's 5-hour days are half-green: no full-green run exists
    a = next(x for x in summ(conn, session) if x.name == "Alice")
    run = {b["key"]: b for b in bests.compute(a, perf.build(conn, session, summ(conn, session), a.participant_id, config.today()), config.today())}["green_run"]
    assert run["value"] == "10 days" and run["on"] == date(2026, 11, 10)
    assert items["long_day"]["fresh"] is False                                # set on the 8th, today is the 12th (4 days ago)
    config.now_func = lambda: datetime(2026, 11, 10, 12, 0, tzinfo=config.TZ)
    assert {b["key"]: b for b in bests.compute(s, data, date(2026, 11, 10))}["long_day"]["fresh"] is True


def test_no_records_without_scored_days(conn, session):
    config.now_func = lambda: datetime(2026, 11, 12, 12, 0, tzinfo=config.TZ)
    p = ppl.register(conn, "Newbie", "dummy", session["id"], telegram_user_id=1)
    s = next(x for x in summ(conn, session) if x.participant_id == p["id"])
    assert [b["key"] for b in bests.compute(s, None, config.today())] == []


def test_gallery_overview_counts_rarity_and_recent(conn, session, league):
    g = gallery.overview(conn, session, config.today())
    assert g["totals"]["members"] == 2 and g["totals"]["milestones"] == conn.execute("SELECT COUNT(*) FROM milestone_awards").fetchone()[0] > 0
    r = {x["key"]: x for x in g["rarity"]}
    first = next(iter(r.values()))
    assert all(0 <= x["pct"] <= 100 and x["held"] <= x["of"] for x in r.values()) and first["of"] >= 1
    assert g["recent"] and g["recent"][0]["unlocked_on"] >= g["recent"][-1]["unlocked_on"]
    assert g["hall"] == []                                                    # no session finalised yet -> no badges


def test_gallery_hall_lists_badges_after_finalisation(conn, session, league):
    end = datetime(2026, 12, 1, 12, 0, tzinfo=config.TZ)
    config.now_func = lambda: end
    for name in league:
        for d in range(11, 31):
            approved_report(conn, league[name], session, date(2026, 11, d), indep=480)
    ach.finalize_session(conn, session, end)
    g = gallery.overview(conn, session, end.date())
    assert g["totals"]["badges"] > 0 and g["hall"][0]["key"] in ("champion", "top3") and g["hall"][0]["holders"][0]["name"]


def test_pages_render_and_escape(site, conn, session):
    config.now_func = lambda: datetime(2026, 11, 10, 12, 0, tzinfo=config.TZ)
    db.set_setting(conn, "milestones_enabled", "1")
    xss = ppl.register(conn, "<b onmouseover=x>Eve</b>", "dummy", session["id"], telegram_user_id=9100)
    for d in range(1, 9):
        approved_report(conn, xss, session, date(2026, 11, d), indep=500)
    ach.evaluate_session(conn, session, config.today(), reports.build_summaries(conn, session, config.today()))
    status, html, _ = call(f"{site.base}/gallery")
    assert status == 200 and "Achievement gallery" in html and "Recent unlocks" in html and "How rare is each milestone?" in html
    assert "<b onmouseover" not in html and "&lt;b onmouseover=x&gt;Eve" in html
    page = call(f"{site.base}/participant/{xss['id']}")[1]
    assert "Personal bests" in page and "Longest study day" in page and "best-grid" in page
    assert 'href="/gallery"' in call(f"{site.base}/")[1]
