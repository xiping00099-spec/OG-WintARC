"""Global holidays, health excuses that protect streaks, and the compact /chart."""
import io
from datetime import date, datetime, timedelta

import openpyxl
import pytest
from PIL import Image

import achievements as ach
import chart
import chart_tiles
import config
import database as db
import deadlines
import export
import holidays
import participants as ppl
import reports
import scoring
import web
from conftest import ADMIN, approved_report, report_data
from test_e2e_handlers import harness, run  # noqa: F401
from utils import ValidationError

D = date


def at(d, hour=20):
    config.now_func = lambda: datetime(d.year, d.month, d.day, hour, 0, tzinfo=config.TZ)


def day(n):
    return D(2026, 11, n)


def fill(conn, session, who, numbers, **kw):
    for n in numbers:
        approved_report(conn, who, session, day(n), **kw)


def S(conn, session, who, today):
    at(today)
    return reports.get_summary(conn, session, who["id"], today)


def life(conn, who, today):
    at(today)
    return reports.lifetime_streaks(conn, today)[who["id"]]


def submit(conn, session, who, n, **kw):
    return reports.submit_report(conn, who, session, day(n), report_data(**kw), who["telegram_user_id"],
                                 now=datetime(2026, 11, n, 20, tzinfo=config.TZ))


def active_penalties(conn, d):
    return conn.execute("SELECT COUNT(*) FROM penalties WHERE penalty_date=? AND status='active'", (d.isoformat(),)).fetchone()[0]


# 1
def test_holiday_without_report_is_grey_and_harmless(conn, session, alice, bob):
    for who in (alice, bob):
        fill(conn, session, who, [1, 2])
        fill(conn, session, who, [4])
    holidays.declare(conn, day(3), ADMIN, "Festival")
    at(day(4), 23)
    db.set_setting(conn, "autored_from", day(3).isoformat())
    deadlines.process_missed_reports(conn, session, config.now())
    for who in (alice, bob):
        s = S(conn, session, who, day(4))
        assert s.days[day(3)].status == scoring.HOLIDAY
        assert (s.current_streak, s.longest_streak, s.penalty_total, s.missing_reports) == (3, 3, 0, 0)
    assert active_penalties(conn, day(3)) == 0
    with pytest.raises(ValidationError):
        reports.apply_penalty(conn, alice["id"], session, day(3), "wasted", ADMIN, today=day(4))
    with pytest.raises(ValidationError):
        reports.set_day_status(conn, alice["id"], session, day(3), scoring.RED, ADMIN, "no")


# 2
def test_holiday_with_approved_report_stays_grey_and_earns_points(conn, session, alice):
    holidays.declare(conn, day(3), ADMIN)
    rep = submit(conn, session, alice, 3, indep=240)  # partial hours: normally -2
    reports.review_report(conn, rep["id"], ADMIN, "approve")
    s = S(conn, session, alice, day(3))
    rec = s.days[day(3)]
    rules = reports.rules_for_date(conn, session, day(3))
    assert rec.status == scoring.HOLIDAY and rec.points.gross == scoring.compute_daily_points(240, 2, 15, 15, 15, rules).gross
    assert (s.gross_points, s.penalty_total, s.approved_reports, s.verified_minutes) == (rec.points.gross, 0, 1, 240)
    assert (s.current_streak, s.success_days, s.partial_days) == (0, 0, 0)  # neutral: adds nothing to a streak


# 3
def test_holiday_with_rejected_report_has_no_penalty_or_break(conn, session, alice):
    fill(conn, session, alice, [1, 2])
    holidays.declare(conn, day(3), ADMIN)
    rep = submit(conn, session, alice, 3)
    reports.review_report(conn, rep["id"], ADMIN, "reject", "blurry")
    fill(conn, session, alice, [4])
    s = S(conn, session, alice, day(4))
    assert s.days[day(3)].status == scoring.HOLIDAY and s.current_streak == 3 and s.penalty_total == 0 and s.gross_points > 0


def test_retroactive_holiday_reverses_penalties_and_removal_restores_them(conn, session, alice, bob):
    rep = submit(conn, session, alice, 3)
    reports.review_report(conn, rep["id"], ADMIN, "reject", "fake")
    fill(conn, session, bob, [3], indep=240)
    assert active_penalties(conn, day(3)) == 2
    assert holidays.declare(conn, day(3), ADMIN, "Strike") == 2
    assert active_penalties(conn, day(3)) == 0
    assert S(conn, session, alice, day(5)).penalty_total == 0
    holidays.remove(conn, day(3), ADMIN)
    assert active_penalties(conn, day(3)) == 2
    assert S(conn, session, alice, day(5)).penalty_total == 5 and S(conn, session, bob, day(5)).penalty_total == 2
    assert S(conn, session, alice, day(5)).days[day(3)].status == scoring.RED


def test_finalised_session_refuses_holiday_changes(conn, session, alice):
    fill(conn, session, alice, [1])
    at(D(2027, 3, 1))
    ach.finalize_session(conn, session, force=True)
    with pytest.raises(ValidationError):
        holidays.declare(conn, day(3), ADMIN)


# 4
def test_holiday_across_session_and_lifetime_streaks(conn, session, alice):
    end = reports.session_range(session)[1]
    first = [end - timedelta(days=i) for i in (3, 2, 1)]
    at(end + timedelta(days=3))
    for d in first:
        approved_report(conn, alice, session, d)
    gap = end + timedelta(days=1)  # covered by no session
    start2 = gap + timedelta(days=1)
    sid = db.create_session(conn, "Next", 3, "G", start2.isoformat(), (start2 + timedelta(days=30)).isoformat(),
                            copy_rules_from=session["id"], make_active=True)
    ppl.enroll(conn, sid, alice["id"])
    nxt = db.get_session(conn, sid)
    holidays.declare(conn, end, ADMIN)    # last day of the old session
    holidays.declare(conn, gap, ADMIN)    # between sessions
    holidays.declare(conn, start2, ADMIN)  # first day of the new one
    approved_report(conn, alice, nxt, start2 + timedelta(days=1))
    today = start2 + timedelta(days=1)
    lt = life(conn, alice, today)
    assert (lt.current, lt.longest, lt.uncovered_days) == (4, 4, 0)
    assert S(conn, nxt, alice, today).current_streak == 1
    assert S(conn, session, alice, today).current_streak == 3


# 5 + 6
def test_health_excuse_protects_both_streaks_only_for_that_person(conn, session, alice, bob):
    for who in (alice, bob):
        fill(conn, session, who, [1, 2, 4])
    reports.set_day_status(conn, alice["id"], session, day(3), scoring.HEALTH, ADMIN, "fever")
    a, b = S(conn, session, alice, day(4)), S(conn, session, bob, day(4))
    assert a.days[day(3)].status == scoring.HEALTH and (a.current_streak, a.longest_streak, a.health_days) == (3, 3, 1)
    assert b.days[day(3)].status == scoring.EMPTY and (b.current_streak, b.longest_streak) == (1, 2)
    assert life(conn, alice, day(4)).current == 3 and life(conn, bob, day(4)).current == 1


def test_health_penalty_behaviour_is_unchanged(conn, session, alice):
    conn.execute("UPDATE sessions SET health_penalty_confirmed=1 WHERE id=?", (session["id"],))
    session = db.get_session(conn, session["id"])
    fill(conn, session, alice, [1, 2])
    reports.apply_penalty(conn, alice["id"], session, day(3), "health", ADMIN, today=day(3))
    s = S(conn, session, alice, day(3))
    assert s.days[day(3)].status == scoring.HEALTH and s.penalty_total == session["penalty_health"] and s.current_streak == 2


# 7 + 8: chart
def chart_records(conn, session, today, **kw):
    at(today)
    record = []
    pngs = chart.render_attendance(session, reports.build_summaries(conn, session, today), config.now(), record=record, **kw)
    return pngs, record


def overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def check_layout(pngs, record):
    assert len(pngs) >= 1
    for n, png in enumerate(pngs, 1):
        w, h = Image.open(io.BytesIO(png)).size
        assert w + h <= 10000 and len(png) < 10_000_000  # Telegram photo limits
        items = [r for r in record if r[0] == n]
        chars = [r for r in items if r[1] == "character"]
        assert {r[3] for r in chars} == {"strategist", "tactician"}
        for _, kind, box, info in items:
            assert box[0] >= 0 and box[1] >= 0 and box[2] <= w and box[3] <= h, (kind, info)
            if kind in ("text", "cell"):
                assert not any(overlaps(box, e[2]) for e in items if e[1] == "emblem"), (kind, info)
                assert not any(overlaps(box, c[2]) for c in chars), (kind, info)
        solid = [r for r in items if r[1] in ("text", "cell")]
        for i, a in enumerate(solid):
            for b in solid[i + 1:]:
                assert not overlaps(a[2], b[2]), (a, b)


def test_snowflake_only_on_the_frozen_date_with_every_mark_type(conn, session, alice, bob):
    at(day(13))
    db.set_setting(conn, "freeze_from", day(1).isoformat())
    fill(conn, session, alice, range(1, 8))
    fill(conn, session, alice, [9])                                                    # 8th: missed, frozen
    reports.set_day_status(conn, alice["id"], session, day(10), scoring.HEALTH, ADMIN, "ill")
    holidays.declare(conn, day(11), ADMIN)
    fill(conn, session, alice, [12], indep=200)
    fill(conn, session, bob, [11, 12])
    reports.set_day_status(conn, bob["id"], session, day(9), scoring.RED, ADMIN, "wasted")
    submit(conn, session, bob, 13)
    pngs, record = chart_records(conn, session, day(13))
    snows = [r[3] for r in record if r[1] == "snowflake"]
    assert snows == [(alice["id"], day(8))]
    s = S(conn, session, alice, day(13))
    assert [s.days[day(n)].status for n in (7, 8, 10, 11, 12)] == ["GREEN", "EMPTY", "HEALTH", "HOLIDAY", "HALF"]
    b = S(conn, session, bob, day(13))
    assert [b.days[day(n)].status for n in (9, 11, 13)] == ["RED", "HOLIDAY", "PENDING"]
    assert chart.consistency(s, day(13)) == 90  # 8 full + 1 half of 10 settled days; health and holiday left out
    check_layout(pngs, record)


@pytest.mark.parametrize("people,end", [(0, None), (14, None), (3, "2027-01-15")])
def test_chart_layout_holds_for_other_sizes(conn, session, people, end):
    if end:
        conn.execute("UPDATE sessions SET end_date=? WHERE id=?", (end, session["id"]))
        session = db.get_session(conn, session["id"])
    for i in range(people):
        p = ppl.register(conn, "Very long participant name indeed " + str(i) * 3, "dummy", session["id"], telegram_user_id=3000 + i)
        fill(conn, session, p, [1, 2])
    pngs, record = chart_records(conn, session, day(10))
    check_layout(pngs, record)
    assert len({r[3][0] for r in record if r[1] == "cell"}) == people


# bot command, reminders, website, export
def test_holiday_command_is_admin_only_and_confirmed(harness, conn, session, alice):  # noqa: F811
    at(day(10))
    run(harness, harness.text(1001, "/holiday 2026-11-12 Festival"))
    assert not holidays.all_holidays(conn)
    run(harness, harness.text(ADMIN, "/holiday 2026-11-12 Festival"))
    assert not holidays.all_holidays(conn)  # needs confirmation
    row = conn.execute("SELECT token FROM pending_actions WHERE used=0").fetchone()
    run(harness, harness.press(ADMIN, f"cf:y:{row['token']}"))
    assert holidays.all_holidays(conn) == {day(12): "Festival"}
    run(harness, harness.text(ADMIN, "/holiday"))
    run(harness, harness.text(ADMIN, "/holiday remove 2026-11-12"))
    row = conn.execute("SELECT token FROM pending_actions WHERE used=0").fetchone()
    run(harness, harness.press(ADMIN, f"cf:y:{row['token']}"))
    assert not holidays.all_holidays(conn)


def test_no_missing_report_reminder_on_a_holiday(conn, session, alice):
    db.set_setting(conn, "autored_from", day(1).isoformat())
    holidays.declare(conn, day(9), ADMIN)
    assert deadlines.reminder_targets(conn, session, datetime(2026, 11, 10, 9, 30, tzinfo=config.TZ))[1] == []


def test_holiday_is_shown_on_website_and_export(conn, session, alice):
    fill(conn, session, alice, [1, 2])
    holidays.declare(conn, day(3), ADMIN)
    s = S(conn, session, alice, day(5))
    assert "day HOLIDAY" in web.day_button(s.days[day(3)]) and "Holiday" in web.legend()
    assert any("HOLIDAY" == c.value for ws in openpyxl.load_workbook(io.BytesIO(export.build_workbook(conn, session, config.now()))).worksheets for row in ws.iter_rows() for c in row)


def test_chart_is_compact_with_22_rows_per_page(conn, session):
    for i in range(30):
        ppl.register(conn, f"Person {i:02d}", "dummy", session["id"], telegram_user_id=4000 + i)
    pngs, record = chart_records(conn, session, day(10))
    assert [len({r[3][0] for r in record if r[0] == n and r[1] == "cell"}) for n in (1, 2)] == [22, 8]
    w, h = Image.open(io.BytesIO(pngs[0])).size
    assert w > h and len(pngs) == 2
    check_layout(pngs, record)


@pytest.mark.parametrize("status", scoring.ALL_STATUSES)
def test_every_status_tile_keeps_its_colour_family(status):
    r, g, b = chart_tiles.tile(status, 56).convert("RGB").resize((1, 1), Image.BOX).getpixel((0, 0))
    expected = {scoring.GREEN: g > r and g > b, scoring.HALF: g > r, scoring.RED: r > 2 * g and r > 2 * b,
                scoring.PENDING: r > g > b, scoring.HEALTH: b > g > r, scoring.HOLIDAY: max(r, g, b) - min(r, g, b) < 40 and r > 90,
                scoring.EMPTY: max(r, g, b) < 70}
    assert expected[status], (r, g, b)


def test_oversized_page_setting_stays_inside_telegram_limits(conn, session):
    for i in range(65):
        ppl.register(conn, f"Person {i:02d}", "dummy", session["id"], telegram_user_id=5000 + i)
    pngs, record = chart_records(conn, session, day(10), page_size=500)
    check_layout(pngs[:1], record)
