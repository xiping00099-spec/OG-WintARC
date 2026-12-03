"""Phase 2: Streak Freeze, tested through the real summaries and the Phase-1 penalty rules."""
from datetime import date, datetime

import pytest

import config
import database as db
import deadlines
import participants as ppl
import reports
import scoring
from conftest import ADMIN, approved_report, report_data

D = date
HALF_MIN = 360  # 6h < 8h target -> HALF


@pytest.fixture(autouse=True)
def _freezes_from_session_start(conn):
    db.set_setting(conn, "freeze_from", "2026-11-01")  # production sets this to the upgrade day; tests exercise the whole month


def day(n):
    return D(2026, 11, n)


def S(conn, session, person, today):
    return reports.get_summary(conn, session, person["id"], today)


def fill(conn, session, person, spec):
    """spec: {day_number: minutes}; 480 = GREEN, 360 = HALF."""
    for n, mins in spec.items():
        approved_report(conn, person, session, day(n), indep=mins)


def test_seven_eligible_days_earn_one_freeze_half_green_counts(conn, session, alice):
    fill(conn, session, alice, {1: 480, 2: HALF_MIN, 3: HALF_MIN, 4: 480, 5: 480, 6: HALF_MIN, 7: 480})
    s = S(conn, session, alice, day(7))
    assert (s.current_streak, s.freeze_stock, s.freezes_earned) == (7, 1, (day(7),))
    assert S(conn, session, alice, day(6)).freeze_stock == 0  # six days is not enough


def test_missed_day_uses_the_freeze_streak_survives_penalty_stays(conn, session, alice):
    fill(conn, session, alice, {n: 480 for n in range(1, 8)})
    # day 8 missed: Phase-1 automatic RED + -5 once the deadline has passed
    conn.execute("UPDATE session_members SET enrolled_at='2026-11-01T08:00:00+05:30' WHERE participant_id=?", (alice["id"],))
    db.set_setting(conn, "autored_from", "2026-11-08")
    deadlines.process_missed_reports(conn, session, datetime(2026, 11, 9, 10, 0, tzinfo=config.TZ))
    fill(conn, session, alice, {9: 480})
    s = S(conn, session, alice, day(9))
    assert s.days[day(8)].frozen is True
    assert s.days[day(8)].status == scoring.RED  # a freeze does NOT turn the missed day green...
    assert s.days[day(8)].penalty == 5 and s.penalty_total == 5  # ...and does NOT remove its -5
    assert (s.current_streak, s.longest_streak, s.freeze_stock) == (8, 8, 0)  # the frozen day adds nothing; day 9 continues the streak
    assert s.freezes_used == (day(8),)
    assert s.unsuccessful_days == 1 and s.success_days == 8


def test_a_freeze_never_protects_two_days_in_a_row(conn, session, alice):
    config.now_func = lambda: datetime(2026, 11, 20, 12, 0, tzinfo=config.TZ)  # the reports below are for past days
    fill(conn, session, alice, {n: 480 for n in range(1, 15)})  # 14 days: two freezes in stock
    assert S(conn, session, alice, day(14)).freeze_stock == 2
    fill(conn, session, alice, {17: 480})  # days 15 and 16 missed
    s = S(conn, session, alice, day(17))
    assert s.days[day(15)].frozen is True and s.days[day(16)].frozen is False
    assert (s.current_streak, s.longest_streak) == (1, 14)  # the second miss broke it even though a freeze was left
    assert s.freeze_stock == 1


def test_health_day_keeps_breaking_streaks_but_a_freeze_can_protect_it(conn, session, alice):
    fill(conn, session, alice, {n: 480 for n in range(1, 8)})
    reports.set_day_status(conn, alice["id"], session, day(8), scoring.HEALTH, ADMIN, "fever")
    fill(conn, session, alice, {9: 480})
    s = S(conn, session, alice, day(9))
    assert s.days[day(8)].status == scoring.HEALTH and s.days[day(8)].frozen and s.current_streak == 8
    # without a freeze the existing policy applies: HEALTH breaks the streak
    other = ppl.register(conn, "Bo", "dummy", session["id"], telegram_user_id=1099)
    fill(conn, session, other, {1: 480, 2: 480, 4: 480})
    reports.set_day_status(conn, other["id"], session, day(3), scoring.HEALTH, ADMIN, "fever")
    o = S(conn, session, other, day(4))
    assert o.days[day(3)].frozen is False and o.current_streak == 1 and o.longest_streak == 2


def test_rejected_report_red_can_be_frozen_and_keeps_its_single_penalty(conn, session, alice):
    fill(conn, session, alice, {n: 480 for n in range(1, 8)})
    rep = reports.submit_report(conn, alice, session, day(8), report_data(), 1001, now=datetime(2026, 11, 8, 20, tzinfo=config.TZ))
    reports.review_report(conn, rep["id"], ADMIN, "reject", "fake")
    fill(conn, session, alice, {9: 480})
    s = S(conn, session, alice, day(9))
    assert s.days[day(8)].frozen and s.days[day(8)].status == scoring.RED and s.penalty_total == 5 and s.current_streak == 8


def test_pending_and_open_days_do_not_consume_a_freeze(conn, session, alice):
    fill(conn, session, alice, {n: 480 for n in range(1, 8)})
    reports.submit_report(conn, alice, session, day(8), report_data(), 1001, now=datetime(2026, 11, 8, 20, tzinfo=config.TZ))  # pending
    s = S(conn, session, alice, day(9))
    assert s.days[day(8)].frozen is False and s.freeze_stock == 1 and s.current_streak == 7  # undecided: not counted, not broken
    reports.review_report(conn, reports.get_report(conn, alice["id"], session["id"], day(8))["id"], ADMIN, "approve")
    assert S(conn, session, alice, day(9)).current_streak == 8
    # yesterday still inside the 10:00 deadline (test clock = Nov 10 20:00, so use a morning clock)
    config.now_func = lambda: datetime(2026, 11, 10, 9, 0, tzinfo=config.TZ)
    fill(conn, session, alice, {9: 480})
    s = S(conn, session, alice, day(10))  # day 10 (today) empty, nothing broken
    assert s.current_streak == 9 and s.freeze_stock >= 1


def test_open_yesterday_before_deadline_then_closed_after(conn, session, alice):
    fill(conn, session, alice, {n: 480 for n in range(1, 9)})  # days 1-8; day 9 (yesterday) not reported yet
    config.now_func = lambda: datetime(2026, 11, 10, 9, 59, tzinfo=config.TZ)
    s = S(conn, session, alice, day(10))
    assert s.current_streak == 8 and s.freezes_used == ()  # still inside the deadline: undecided
    config.now_func = lambda: datetime(2026, 11, 10, 10, 1, tzinfo=config.TZ)
    s = S(conn, session, alice, day(10))
    assert s.freezes_used == (day(9),) and s.current_streak == 8  # deadline passed: the freeze now covers it


def test_correcting_the_missed_day_refunds_the_freeze(conn, session, alice):
    fill(conn, session, alice, {n: 480 for n in range(1, 8)} | {9: 480})
    assert S(conn, session, alice, day(9)).freezes_used == (day(8),)
    fill(conn, session, alice, {8: 480})  # admin enters the missing report
    s = S(conn, session, alice, day(9))
    assert s.freezes_used == () and s.freeze_stock == 1 and s.current_streak == 9
    assert s.freezes_earned == (day(7),)


def test_freeze_threshold_is_configurable_and_can_be_switched_off(conn, session, alice):
    db.set_setting(conn, "freeze_every", "3")
    fill(conn, session, alice, {1: 480, 2: HALF_MIN, 3: 480})
    assert S(conn, session, alice, day(3)).freeze_stock == 1
    db.set_setting(conn, "freeze_every", "0")
    fill(conn, session, alice, {4: 480, 5: 480, 6: 480})
    s = S(conn, session, alice, day(6))
    assert s.freeze_stock == 0 and s.freezes_earned == ()


def test_freezes_are_per_session_and_start_fresh(conn, session, alice):
    fill(conn, session, alice, {n: 480 for n in range(1, 8)})
    assert S(conn, session, alice, day(7)).freeze_stock == 1
    sid = db.create_session(conn, "WINTER ARC", 3, "G", "2026-12-01", "2026-12-31", copy_rules_from=session["id"])
    s3 = db.get_session(conn, sid)
    ppl.enroll(conn, s3["id"], alice["id"]) if hasattr(ppl, "enroll") else conn.execute(
        "INSERT INTO session_members(session_id, participant_id, enrolled_at, is_active) VALUES(?,?,?,1)", (sid, alice["id"], "2026-12-01T00:00:00+05:30"))
    fresh = reports.get_summary(conn, s3, alice["id"], D(2026, 12, 2))
    assert (fresh.freeze_stock, fresh.current_streak, fresh.longest_streak, fresh.net_points) == (0, 0, 0, 0)
    assert S(conn, session, alice, day(7)).freeze_stock == 1  # the old session keeps its own history


def test_streak_series_on_the_website_honours_freezes(conn, session, alice):
    import web
    fill(conn, session, alice, {n: 480 for n in range(1, 8)} | {9: 480})  # day 8 missed -> frozen
    act = reports.build_summaries(conn, session, day(9))
    series = web.streak_series(act, [day(n) for n in range(1, 10)])
    assert series == [1, 2, 3, 4, 5, 6, 7, 7, 8]  # the frozen day 8 holds the line; day 9 continues it
