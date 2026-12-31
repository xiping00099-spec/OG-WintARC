"""Phase 2: milestones, ranks, streak-freeze ledger, badges and session finalisation."""
import json
from datetime import date, datetime

import pytest

import achievements as ach
import config
import database as db
import participants as ppl
import reports
import scoring
from conftest import ADMIN, approved_report, report_data
from utils import ValidationError

D = date


def day(n, month=11):
    return D(2026, month, n)


@pytest.fixture(autouse=True)
def _clock_and_freezes(conn):
    config.now_func = lambda: datetime(2026, 11, 25, 12, 0, tzinfo=config.TZ)  # the tests below enter reports for past days
    db.set_setting(conn, "freeze_from", "2026-11-01")
    db.set_setting(conn, "milestones_enabled", "1")


def person(conn, session, name, tg):
    return ppl.register(conn, name, "dummy", session["id"], telegram_user_id=tg)


def fill(conn, session, p, spec):
    for n, mins in spec.items():
        approved_report(conn, p, session, day(n), indep=mins)


def keys(awards):
    return sorted(a["key"] for a in awards)


# ------------------------------------------------------------------ milestones
def test_multiple_milestones_cross_at_once_award_bonus_points_once(conn, session, alice):
    fill(conn, session, alice, {n: 480 for n in range(1, 8)})  # 56 h, 7-day streak
    before = reports.get_summary(conn, session, alice["id"], day(7))
    assert before.bonus_points == 0 and before.net_points == 91
    new = ach.evaluate_session(conn, session, day(7))
    assert [k for k in keys(new) if k.startswith("s_")] == ["s_hours_25", "s_hours_50", "s_streak_3", "s_streak_7"]
    assert sum(a["points"] for a in new if a["scope"] == "session") == 2 + 3 + 1 + 3
    s = reports.get_summary(conn, session, alice["id"], day(7))
    assert s.bonus_points == 9 and s.net_points == 100 and s.gross_points == 91  # gross untouched; bonus is its own line
    assert ach.evaluate_session(conn, session, day(7)) == []  # repeat run: nothing again
    assert ach.evaluate_session(conn, session, day(7)) == []
    assert conn.execute("SELECT COUNT(*) FROM milestone_awards WHERE scope='session'").fetchone()[0] == 4


def test_unlock_dates_are_the_day_the_threshold_was_reached(conn, session, alice):
    fill(conn, session, alice, {n: 480 for n in range(1, 8)})
    ach.evaluate_session(conn, session, day(7))
    got = {r["milestone_key"]: r["unlocked_on"] for r in conn.execute("SELECT milestone_key, unlocked_on FROM milestone_awards")}
    assert got["s_hours_25"] == "2026-11-04" and got["s_hours_50"] == "2026-11-07"  # 24 h after day 3, 32 h after day 4
    assert got["s_streak_3"] == "2026-11-03" and got["s_streak_7"] == "2026-11-07"


def test_half_green_days_count_toward_streak_milestones_and_unverified_hours_do_not(conn, session, alice):
    fill(conn, session, alice, {1: 480, 2: 360, 3: 360})  # G, H, H = 3-day streak
    reports.submit_report(conn, alice, session, day(4), report_data(indep=900), 1001, now=datetime(2026, 11, 4, 20, tzinfo=config.TZ))  # pending: not verified
    new = ach.evaluate_session(conn, session, day(4))
    assert "s_streak_3" in keys(new)
    assert "s_hours_25" not in keys(new)  # 20 verified hours so far; the pending 15 h do not count
    assert reports.get_summary(conn, session, alice["id"], day(4)).verified_minutes == 480 + 360 + 360


def test_milestones_can_be_switched_off_and_stay_off_on_upgrade(conn, session, alice):
    fill(conn, session, alice, {n: 480 for n in range(1, 5)})
    db.set_setting(conn, "milestones_enabled", "0")
    assert ach.evaluate_session(conn, session, day(4)) == []
    assert conn.execute("SELECT COUNT(*) FROM milestone_awards").fetchone()[0] == 0
    db.set_setting(conn, "milestones_enabled", "1")  # an admin decides when: bonus points for what was already reached are then granted
    new = ach.evaluate_session(conn, session, day(4))
    assert {"s_hours_25", "s_streak_3"} <= set(keys(new))
    assert reports.get_summary(conn, session, alice["id"], day(4)).bonus_points == 2 + 1


def test_session_milestones_reset_with_a_new_session_lifetime_ones_never_do(conn, session, alice):
    fill(conn, session, alice, {n: 480 for n in range(1, 8)})  # 56 h, streak 7
    ach.evaluate_session(conn, session, day(7))
    sid = db.create_session(conn, "WINTER ARC", 3, "G", "2026-12-01", "2026-12-31", copy_rules_from=session["id"])
    s3 = db.get_session(conn, sid)
    conn.execute("INSERT INTO session_members(session_id, participant_id, enrolled_at, is_active) VALUES(?,?,?,1)", (sid, alice["id"], "2026-12-01T00:00:00+05:30"))
    config.now_func = lambda: datetime(2026, 12, 10, 12, 0, tzinfo=config.TZ)
    fresh = reports.get_summary(conn, s3, alice["id"], day(2, 12))
    assert (fresh.net_points, fresh.bonus_points, fresh.longest_streak) == (0, 0, 0)  # session 3 starts from zero
    lifetime_before = {r["milestone_key"] for r in conn.execute("SELECT milestone_key FROM milestone_awards WHERE scope='lifetime'")}
    assert lifetime_before == {"l_hours_50", "l_streak_7"}  # earned during session 2 and permanent
    for n in range(1, 7):
        approved_report(conn, alice, s3, day(n, 12), indep=480)  # +48 h in session 3 -> 104 h lifetime
    new = ach.evaluate_session(conn, s3, day(6, 12))
    got = {a["key"] for a in new}
    assert {"s_hours_25", "s_streak_3"} <= got and not {"s_hours_50", "s_streak_7"} & got  # session milestones start over
    assert "l_hours_100" in got  # 56 h (session 2) + 48 h (session 3): only the SUM crosses 100 h
    assert not {"l_hours_50", "l_streak_7"} & got  # already held: never awarded twice
    assert conn.execute("SELECT SUM(points) FROM milestone_awards WHERE scope='lifetime'").fetchone()[0] == 0  # badges only
    # the first session's own awards are untouched and still count there
    assert reports.get_summary(conn, session, alice["id"], day(7)).bonus_points == 9
    assert reports.get_summary(conn, s3, alice["id"], day(6, 12)).bonus_points == 2 + 1


def test_reward_table_is_configurable_and_history_keeps_what_was_granted(conn, session, alice):
    fill(conn, session, alice, {n: 480 for n in range(1, 5)})
    ach.evaluate_session(conn, session, day(4))
    assert conn.execute("SELECT points FROM milestone_awards WHERE milestone_key='s_hours_25'").fetchone()[0] == 2
    ach.set_milestone(conn, "s_hours_25", ADMIN, bonus=9)  # change the reward afterwards
    assert conn.execute("SELECT points FROM milestone_awards WHERE milestone_key='s_hours_25'").fetchone()[0] == 2  # past award unchanged
    ach.set_milestone(conn, "s_hours_50", ADMIN, threshold=30, bonus=4)
    new = ach.evaluate_session(conn, session, day(4))  # 32 h now meets the lowered 30 h threshold
    assert [(a["key"], a["points"]) for a in new] == [("s_hours_50", 4)]
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='milestone_set'").fetchone()[0] == 2
    with pytest.raises(ValidationError):
        ach.set_milestone(conn, "l_hours_100", ADMIN, bonus=5)  # lifetime milestones are badges
    with pytest.raises(ValidationError):
        ach.set_milestone(conn, "nope", ADMIN, bonus=1)
    ach.set_milestone(conn, "s_streak_3", ADMIN, active=False)
    fill(conn, session, alice, {5: 480})
    assert "s_streak_3" not in keys(ach.evaluate_session(conn, session, day(5)))


def test_default_definitions_match_the_specification(conn):
    hours = [(d["threshold"], d["bonus_points"]) for d in ach.list_defs(conn, "session") if d["kind"] == "hours"]
    streak = [(d["threshold"], d["bonus_points"]) for d in ach.list_defs(conn, "session") if d["kind"] == "streak"]
    assert hours == [(25, 2), (50, 3), (100, 5), (150, 7), (200, 10), (300, 15), (500, 25)]
    assert streak == [(3, 1), (7, 3), (14, 5), (21, 7), (30, 10), (50, 15), (100, 25)]


# ------------------------------------------------------------------ ranks (session points only)
def test_rank_ladder_uses_current_session_points_and_is_configurable(conn, session, alice):
    ranks = ach.list_ranks(conn)
    assert [(r["name"], r["min_points"]) for r in ranks] == [
        ("Initiate", 0), ("Disciplined", 120), ("Warrior", 210), ("Elite", 320), ("Legend", 450), ("Arcane", 500), ("Ascendant", 650),
        ("Vanguard", 850), ("Sovereign", 1100), ("Mythic", 1400), ("Eternal", 1750), ("Transcendent", 2150)]
    for low, high in zip(ranks, ranks[1:]):
        assert ach.rank_for(ranks, high["min_points"] - 1)["key"] == low["key"]
        assert ach.rank_for(ranks, high["min_points"])["key"] == high["key"]
    p = ach.rank_progress(ranks, 210)
    assert p["next"]["name"] == "Elite" and p["needed"] == 110
    assert ach.rank_progress(ranks, 2150)["next"] is None
    ach.set_rank_points(conn, "elite", 250, ADMIN)
    assert ach.rank_for(ach.list_ranks(conn), 250)["name"] == "Elite"
    for bad in (("initiate", 5), ("elite", 100), ("elite", 460), ("arcane", 100), ("zzz", 9)):
        with pytest.raises(ValidationError):
            ach.set_rank_points(conn, *bad, ADMIN)
    # a new session starts every participant at Initiate again, however many points they had before
    fill(conn, session, alice, {n: 480 for n in range(1, 11)})
    old = reports.get_summary(conn, session, alice["id"], day(10))
    assert ach.rank_for(ach.list_ranks(conn), old.net_points)["name"] != "Initiate"
    sid = db.create_session(conn, "WINTER ARC", 3, "G", "2026-12-01", "2026-12-31", copy_rules_from=session["id"])
    conn.execute("INSERT INTO session_members(session_id, participant_id, enrolled_at, is_active) VALUES(?,?,?,1)", (sid, alice["id"], "2026-12-01T00:00:00+05:30"))
    fresh = reports.get_summary(conn, db.get_session(conn, sid), alice["id"], day(1, 12))
    assert ach.rank_for(ach.list_ranks(conn), fresh.net_points)["name"] == "Initiate"


# ------------------------------------------------------------------ streak-freeze ledger
def test_freeze_ledger_records_events_silently_first_then_announces_new_ones_and_voids_on_correction(conn, session, alice):
    fill(conn, session, alice, {n: 480 for n in range(1, 8)})  # freeze earned on day 7
    summaries = reports.build_summaries(conn, session, day(7))
    assert ach.sync_freeze_ledger(conn, session, summaries) == []  # first run: history recorded, nothing announced
    assert [(r["event"], r["event_date"]) for r in ach.freeze_history(conn, alice["id"], session["id"])] == [("earned", "2026-11-07")]
    assert ach.unnotified_freeze_events(conn, session["id"]) == []
    fill(conn, session, alice, {9: 480})  # day 8 missed -> freeze used
    new = ach.sync_freeze_ledger(conn, session, reports.build_summaries(conn, session, day(9)))
    assert [(n["event"], n["date"]) for n in new] == [("used", day(8))]
    assert ach.sync_freeze_ledger(conn, session, reports.build_summaries(conn, session, day(9))) == []  # idempotent
    fill(conn, session, alice, {8: 480})  # an admin supplies the missing report: the 'used' event is no longer true
    ach.sync_freeze_ledger(conn, session, reports.build_summaries(conn, session, day(9)))
    hist = {(r["event"], r["event_date"]): (r["status"], r["void_reason"]) for r in ach.freeze_history(conn, alice["id"], session["id"])}
    assert hist[("used", "2026-11-08")] == ("void", "recalculated after a correction")  # kept, not deleted
    assert hist[("earned", "2026-11-07")][0] == "active"


# ------------------------------------------------------------------ finalisation, results, badges
def finalize_clock():
    config.now_func = lambda: datetime(2026, 12, 2, 12, 0, tzinfo=config.TZ)


def test_finalisation_waits_for_the_last_deadline_is_idempotent_and_stores_results(conn, session, alice, bob):
    fill(conn, session, alice, {n: 480 for n in range(1, 8)})
    fill(conn, session, bob, {n: 360 for n in range(1, 5)})
    assert ach.finalize_session(conn, session, datetime(2026, 11, 30, 23, 0, tzinfo=config.TZ)) is None  # still running
    assert ach.finalize_session(conn, session, datetime(2026, 12, 1, 9, 59, tzinfo=config.TZ)) is None  # last day's deadline not reached
    finalize_clock()
    totals = ach.finalize_session(conn, session, datetime(2026, 12, 1, 10, 0, tzinfo=config.TZ))
    assert totals["participants"] == 2 and totals["reports"] == 11
    assert ach.finalize_session(conn, session, datetime(2026, 12, 2, tzinfo=config.TZ)) is None  # exactly once
    res = ach.session_results(conn, session["id"])
    assert [(r["display_name"], r["final_rank"]) for r in res] == [("Alice", 1), ("Bob", 2)]
    assert res[0]["net_points"] == res[0]["gross_points"] + res[0]["bonus_points"] - res[0]["penalty_total"]
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='session_finalized'").fetchone()[0] == 1
    assert ach.session_is_finalized(conn, session["id"])


def test_badges_use_the_exact_titles_and_the_highest_placement_tier(conn, session):
    people = [person(conn, session, f"P{i:02d}", 3000 + i) for i in range(12)]
    for i, p in enumerate(people):  # P00 best ... P11 weakest, no ties
        fill(conn, session, p, {n: 480 for n in range(1, 13 - i)})
    finalize_clock()
    ach.finalize_session(conn, session, datetime(2026, 12, 2, 12, tzinfo=config.TZ))
    b = ach.badges_by_participant(conn)
    tiers = {p["display_name"]: next(x["badge_key"] for x in b[p["id"]] if x["badge_key"] in ("champion", "top3", "top5", "top10")) if p["id"] in b and any(
        x["badge_key"] in ("champion", "top3", "top5", "top10") for x in b[p["id"]]) else None for p in conn.execute("SELECT * FROM participants")}
    assert tiers["P00"] == "champion" and tiers["P01"] == "top3" and tiers["P02"] == "top3"
    assert tiers["P03"] == "top5" and tiers["P04"] == "top5" and tiers["P05"] == "top10" and tiers["P09"] == "top10"
    assert tiers["P10"] is None and tiers["P11"] is None
    top = b[people[0]["id"]]
    assert "OG ACHIEVER — SESSION 2" in [x["title"] for x in top]
    assert "STREAK CHAMPION — SESSION 2" in [x["title"] for x in top] and "STUDY HOURS CHAMPION — SESSION 2" in [x["title"] for x in top]
    assert top[0]["badge_key"] == "champion"  # the most prestigious badge sorts first (for display beside the name)


def test_ties_share_rank_and_badges_consistently(conn, session, alice, bob):
    fill(conn, session, alice, {n: 480 for n in range(1, 8)})
    fill(conn, session, bob, {n: 480 for n in range(1, 8)})  # identical in every respect
    finalize_clock()
    ach.finalize_session(conn, session, datetime(2026, 12, 2, 12, tzinfo=config.TZ))
    res = ach.session_results(conn, session["id"])
    assert [r["final_rank"] for r in res] == [1, 1]  # the leaderboard's own policy: equal points share a rank
    champs = conn.execute("SELECT COUNT(*) FROM badges WHERE badge_key='champion'").fetchone()[0]
    streak = conn.execute("SELECT COUNT(*) FROM badges WHERE badge_key='streak_champion'").fetchone()[0]
    assert champs == 2 and streak == 2


def test_special_badges_and_comeback_criteria_are_transparent(conn, session, alice, bob):
    fill(conn, session, alice, {n: 480 for n in range(1, 11)})  # long, steady: streak champion
    fill(conn, session, bob, {1: 480, 2: 480, 7: 480, 8: 480, 9: 480, 10: 480, 11: 480})  # days 3-6 missed (4 days), then 5 in a row
    finalize_clock()
    ach.finalize_session(conn, session, datetime(2026, 12, 2, 12, tzinfo=config.TZ))
    kinds = lambda p: {x["badge_key"] for x in ach.badges_by_participant(conn)[p["id"]]}
    assert "streak_champion" in kinds(alice) and "comeback" not in kinds(alice)
    assert "comeback" in kinds(bob)  # >= 3 missed days, then >= 5 eligible days in a row (both configurable)


def test_nobody_is_ranked_or_badged_without_a_verified_report(conn, session, alice, bob):
    fill(conn, session, alice, {1: 480})
    finalize_clock()
    ach.finalize_session(conn, session, datetime(2026, 12, 2, 12, tzinfo=config.TZ))
    owners = {r["participant_id"] for r in conn.execute("SELECT participant_id FROM badges")}
    assert owners == {alice["id"]} and bob["id"] not in owners
    assert conn.execute("SELECT COUNT(*) FROM session_results").fetchone()[0] == 2  # results list everyone; badges need a verified report


def test_only_sessions_that_end_after_the_upgrade_finalise_automatically(conn, session, alice):
    fill(conn, session, alice, {1: 480})
    finalize_clock()
    now = datetime(2026, 12, 2, 12, tzinfo=config.TZ)
    db.set_setting(conn, "finalize_from", "2026-12-01")  # this session ended Nov 30: before the cutover
    assert ach.due_for_finalization(conn, now) == []
    db.set_setting(conn, "finalize_from", "2026-11-10")
    assert ach.due_for_finalization(conn, now) == []  # the deadline job has not processed the last day yet
    db.set_setting(conn, f"autored_done:{session['id']}", "2026-11-30")
    assert [s["id"] for s in ach.due_for_finalization(conn, now)] == [session["id"]]
    assert ach.due_for_finalization(conn, datetime(2026, 12, 1, 9, 0, tzinfo=config.TZ)) == []  # not before the last deadline
    ach.finalize_session(conn, session, now, force=True, admin_id=ADMIN)
    assert ach.due_for_finalization(conn, now) == []


# ------------------------------------------------------------------ scheduler job (announcements, restart safety)
class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text))


def job(conn, bot, now):
    import asyncio
    import scheduler
    config.now_func = lambda: now  # the job and the data it reads share one clock
    return asyncio.run(scheduler.run_achievement_jobs(conn, bot, {ADMIN}, now))


def at(y, m, d, hh=12):
    return datetime(y, m, d, hh, 0, tzinfo=config.TZ)


def test_job_awards_announces_once_and_survives_restarts(conn, session, alice):
    fill(conn, session, alice, {n: 480 for n in range(1, 5)})
    bot = FakeBot()
    out = job(conn, bot, at(2026, 11, 25))
    assert out["milestones"] == 2  # 32 h -> s_hours_25 (+2) and a 4-day streak -> s_streak_3 (+1)
    texts = [t for c, t in bot.sent if c == 1001]
    assert len(texts) == 1 and "milestones unlocked" in texts[0] and "+2 points" in texts[0] and "+1 point" in texts[0]
    for _ in range(3):  # ticks and restarts: nothing is announced or awarded again
        assert job(conn, bot, at(2026, 11, 25))["milestones"] == 0
    assert len([1 for c, _ in bot.sent if c == 1001]) == 1
    assert conn.execute("SELECT COUNT(*) FROM milestone_awards").fetchone()[0] == 2


def test_job_announces_freeze_events_but_not_history_on_first_run(conn, session, alice):
    config.now_func = lambda: at(2026, 11, 8)
    fill(conn, session, alice, {n: 480 for n in range(1, 8)})  # a freeze is already earned when the job first runs
    bot = FakeBot()
    out = job(conn, bot, at(2026, 11, 8))
    assert out["freezes"] == 0 and not any("Freeze" in t for _, t in bot.sent)  # history is recorded silently
    config.now_func = lambda: at(2026, 11, 10, 11)
    fill(conn, session, alice, {9: 480})  # day 8 was missed: its deadline (Nov 9 10:00) has passed, so a freeze is used
    out = job(conn, bot, at(2026, 11, 10, 11))
    assert out["freezes"] == 1
    msg = [t for c, t in bot.sent if c == 1001 and "Streak Freeze used" in t][0]
    assert "08 Nov" in msg and "penalty are unchanged" in msg
    assert job(conn, bot, at(2026, 11, 10, 12))["freezes"] == 0  # not announced twice


def test_job_is_a_cheap_no_op_when_nothing_changed(conn, session, alice):
    fill(conn, session, alice, {1: 480})
    bot = FakeBot()
    job(conn, bot, at(2026, 11, 25))
    calls = []
    real = reports.build_summaries
    reports.build_summaries = lambda *a, **k: calls.append(1) or real(*a, **k)
    try:
        job(conn, bot, at(2026, 11, 25, 13))
        assert calls == []  # unchanged data: no recomputation (matters on Turso)
        fill(conn, session, alice, {2: 480})
        job(conn, bot, at(2026, 11, 25, 14))
        assert calls != []
    finally:
        reports.build_summaries = real


def test_job_finalises_after_the_last_deadline_job_and_announces_once(conn, session, alice, bob):
    fill(conn, session, alice, {n: 480 for n in range(1, 8)})
    fill(conn, session, bob, {1: 480})
    db.set_setting(conn, "finalize_from", "2026-11-10")
    bot = FakeBot()
    assert job(conn, bot, at(2026, 12, 2))["finalized"] == 0  # the deadline job has not processed the last day yet
    db.set_setting(conn, f"autored_done:{session['id']}", "2026-11-30")
    assert job(conn, bot, at(2026, 12, 2))["finalized"] == 1
    assert job(conn, bot, at(2026, 12, 3))["finalized"] == 0  # exactly once
    admin_msgs = [t for c, t in bot.sent if c == ADMIN]
    assert len(admin_msgs) == 1 and "finalised" in admin_msgs[0] and "1. Alice" in admin_msgs[0]
    mine = [t for c, t in bot.sent if c == 1001]
    assert any("OG ACHIEVER — SESSION 2" in t for t in mine) and any("permanent" in t for t in mine)


# ------------------------------------------------------------------ upgrade safety switches (production-like databases)
def _old_production_db(tmp_path):
    """A database as the PREVIOUS release created it: schema v2, real participants, and none of the Phase-2 settings."""
    c = db.connect(tmp_path / "prod.db")
    db.migrate(c, tmp_path / "bk", db.MIGRATIONS[:2])
    for k in ("milestones_enabled", "freeze_every", "freeze_from", "finalize_from"):
        c.execute("DELETE FROM bot_settings WHERE key=?", (k,))
    s = db.get_active_session(c)
    ppl.register(c, "Alice", "dummy", s["id"], telegram_user_id=1)
    return c


def test_upgrading_a_populated_database_switches_milestones_off_and_starts_freezes_and_finalising_today(tmp_path):
    c = _old_production_db(tmp_path)
    assert db.migrate(c, tmp_path / "bk") == db.MIGRATIONS[-1][0]
    assert db.get_setting(c, "milestones_enabled") == "0"  # an admin must turn awards on
    today = config.today().isoformat()
    assert db.get_setting(c, "freeze_from") == today and db.get_setting(c, "finalize_from") == today and db.get_setting(c, "freeze_every") == "7"
    assert c.execute("SELECT COUNT(*) FROM milestone_awards").fetchone()[0] == 0
    # off means off: nothing is awarded and no bonus appears until /milestones on
    s = db.get_active_session(c)
    assert ach.evaluate_session(c, s, config.today()) == []
    assert db.migrate(c, tmp_path / "bk") == db.MIGRATIONS[-1][0]  # re-running changes nothing
    assert db.get_setting(c, "milestones_enabled") == "0"


def test_a_brand_new_database_starts_with_milestones_on(tmp_path):
    c = db.open_database(tmp_path / "new.db", tmp_path / "bk")
    assert db.get_setting(c, "milestones_enabled") == "1"


def test_upgrade_does_not_retroactively_grant_freezes(tmp_path):
    c = _old_production_db(tmp_path)
    db.migrate(c, tmp_path / "bk")
    config.now_func = lambda: datetime(2026, 11, 25, 12, 0, tzinfo=config.TZ)
    db.set_setting(c, "freeze_from", "2026-11-25")  # upgrade day
    s = db.get_active_session(c)
    p = ppl.get(c, 1)
    for n in range(1, 10):  # a 9-day streak that already existed before the upgrade
        approved_report(c, p, s, day(n), indep=480)
    summ = reports.get_summary(c, s, p["id"], day(9))
    assert summ.current_streak == 9 and summ.freeze_stock == 0 and summ.freezes_earned == ()  # nothing earned for the past
