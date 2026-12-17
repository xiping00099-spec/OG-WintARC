"""Phase 3: the rank-history engine must agree exactly with the leaderboard (single source of truth)."""
from datetime import date, datetime

import pytest

import achievements as ach
import adjustments
import config
import database as db
import leaderboard
import participants as ppl
import rankhistory as rh
import reports
from conftest import ADMIN, approved_report

D = date


def day(n):
    return D(2026, 11, n)


@pytest.fixture(autouse=True)
def _clock(conn):
    config.now_func = lambda: datetime(2026, 11, 12, 12, 0, tzinfo=config.TZ)
    db.set_setting(conn, "freeze_from", "2026-11-01")
    db.set_setting(conn, "milestones_enabled", "1")


def scenario(conn, session):
    a = ppl.register(conn, "Alice", "dummy", session["id"], telegram_user_id=1)
    b = ppl.register(conn, "Bob", "dummy", session["id"], telegram_user_id=2)
    c = ppl.register(conn, "Cara", "dummy", session["id"], telegram_user_id=3)
    for n in range(1, 11):
        approved_report(conn, a, session, day(n), indep=480)
    for n in range(1, 9):
        approved_report(conn, b, session, day(n), indep=360)
    approved_report(conn, c, session, day(9), indep=480)
    reports.apply_penalty(conn, b["id"], session, day(9), "wasted", ADMIN, "test")
    adjustments.add_adjustment(conn, session, c["id"], 7, "bonus for helping", ADMIN, day(10))
    today = config.today()
    ach.evaluate_session(conn, session, today, reports.build_summaries(conn, session, today))
    return a, b, c


def test_final_cumulative_equals_summary_net_points(conn, session):
    scenario(conn, session)
    summaries = reports.build_summaries(conn, session, config.today())
    h = rh.build(conn, session, summaries)
    assert h.dates[0] == day(1) and h.dates[-1] == config.today()
    assert any(s.bonus_points for s in summaries), "scenario must include milestone bonus points"
    for s in summaries:
        assert h.cum[s.participant_id][-1] == s.net_points, s.name


def test_ranking_numbers_match_the_leaderboard(conn, session):
    scenario(conn, session)
    summaries = reports.build_summaries(conn, session, config.today())
    h = rh.build(conn, session, summaries)
    board = {s.participant_id: r for r, s in leaderboard.rank(summaries, "net")}
    assert rh.rank_map(h, config.today()) == board


def test_past_standing_is_a_replay_not_todays_numbers(conn, session):
    a, b, c = scenario(conn, session)
    summaries = reports.build_summaries(conn, session, config.today())
    h = rh.build(conn, session, summaries)
    assert h.net_on(c["id"], day(8)) == 0            # Cara's only report is for day 9, her adjustment is dated day 10
    assert h.net_on(c["id"], day(10)) > h.net_on(c["id"], day(9))
    assert h.net_on(a["id"], day(0 + 1)) < h.net_on(a["id"], day(10))
    assert h.net_on(a["id"], D(2026, 10, 20)) == 0   # before the session started
    # Bob's manual penalty lands on its own day only
    assert h.daily[b["id"]][day(9)] < 0 and h.daily[b["id"]][day(8)] >= 0


def test_weekly_gain_and_week_bounds(conn, session):
    a, b, c = scenario(conn, session)
    h = rh.build(conn, session, reports.build_summaries(conn, session, config.today()))
    mon, sun = rh.week_bounds(day(5))          # 2026-11-05 is a Thursday
    assert (mon, sun) == (D(2026, 11, 2), D(2026, 11, 8))
    total = sum(h.gain(a["id"], day(1), day(12)) for _ in [0])
    assert total == h.cum[a["id"]][-1]
    assert h.gain(a["id"], mon, sun) == sum(h.daily[a["id"]][d] for d in h.dates if mon <= d <= sun)
