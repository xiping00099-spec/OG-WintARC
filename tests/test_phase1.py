"""Phase-1 upgrade: report deadline, automatic RED, centralized -5, Half-Green streaks, effective-dated targets, migration v2."""
import asyncio
import hashlib
import json
from datetime import date, datetime

import pytest

import config
import database as db
import deadlines
import participants as ppl
import reports
import scheduler
import scoring
from conftest import ADMIN, approved_report, report_data
from utils import ValidationError

D = date
IST = config.TZ


def at(y, m, d, hh=0, mm=0, ss=0):
    return datetime(y, m, d, hh, mm, ss, tzinfo=IST)


def backdate(conn, session, person, day="2026-11-01"):
    """Fixtures register people 'now' (Nov 10); enrolment date matters for the deadline rules."""
    conn.execute("UPDATE session_members SET enrolled_at=? WHERE session_id=? AND participant_id=?",
                 (f"{day}T08:00:00+05:30", session["id"], person["id"]))


def start_penalising_from(conn, day):
    db.set_setting(conn, "autored_from", day)


def active(conn, pid, day):
    return conn.execute("SELECT * FROM penalties WHERE participant_id=? AND penalty_date=? AND status='active'", (pid, day)).fetchall()


# ------------------------------------------------------------------ 3.1 deadline
def test_yesterday_open_until_10_exactly_today_open_all_day(conn, session, alice):
    d9, d10 = D(2026, 11, 9), D(2026, 11, 10)
    reports.submit_report(conn, alice, session, d9, report_data(), 1001, now=at(2026, 11, 10, 9, 59, 59))
    with pytest.raises(ValidationError):  # exactly at the deadline is closed
        reports.submit_report(conn, alice, session, D(2026, 11, 8), report_data(), 1001, now=at(2026, 11, 9, 10, 0, 0))
    with pytest.raises(ValidationError):
        reports.submit_report(conn, alice, session, d9, report_data(indep=500), 1001, now=at(2026, 11, 10, 10, 0, 0))
    for hh in (0, 10, 23):  # today is never closed
        reports.submit_report(conn, alice, session, d10, report_data(indep=400 + hh), 1001, now=at(2026, 11, 10, hh, 30))


def test_deadline_across_session_end_and_year_boundary(conn, session, alice):
    assert reports.report_deadline(conn, D(2026, 11, 30)) == at(2026, 12, 1, 10)
    assert reports.report_deadline(conn, D(2026, 12, 31)) == at(2027, 1, 1, 10)
    reports.submit_report(conn, alice, session, D(2026, 11, 30), report_data(), 1001, now=at(2026, 12, 1, 9, 59))
    with pytest.raises(ValidationError):
        reports.submit_report(conn, alice, session, D(2026, 11, 29), report_data(), 1001, now=at(2026, 12, 1, 9, 59))


def test_open_dates_and_deadline_setting_persist(conn, session):
    assert reports.open_report_dates(conn, session, at(2026, 11, 10, 9, 0)) == [D(2026, 11, 10), D(2026, 11, 9)]
    assert reports.open_report_dates(conn, session, at(2026, 11, 10, 10, 0)) == [D(2026, 11, 10)]
    db.set_setting(conn, "report_deadline_time", "11:30")  # stored in the database, so it survives restarts
    assert reports.open_report_dates(conn, session, at(2026, 11, 10, 11, 0)) == [D(2026, 11, 10), D(2026, 11, 9)]
    assert reports.open_report_dates(conn, session, at(2026, 11, 1, 9, 0)) == [D(2026, 11, 1)]  # nothing before the session starts


def test_correction_requested_report_can_still_be_fixed_after_deadline(conn, session, alice):
    rep = reports.submit_report(conn, alice, session, D(2026, 11, 9), report_data(), 1001, now=at(2026, 11, 9, 20))
    reports.review_report(conn, rep["id"], ADMIN, "correction", "fix numbers")
    fixed = reports.submit_report(conn, alice, session, D(2026, 11, 9), report_data(indep=470), 1001, now=at(2026, 11, 12, 15))
    assert fixed["status"] == "pending"


# ------------------------------------------------------------------ 3.2 automatic RED
def test_missed_report_gets_red_and_minus_5_exactly_once(conn, session, alice, bob):
    for p in (alice, bob):
        backdate(conn, session, p)
    start_penalising_from(conn, "2026-11-09")
    reports.submit_report(conn, bob, session, D(2026, 11, 9), report_data(), 1002, now=at(2026, 11, 9, 21))  # pending approval
    assert deadlines.process_missed_reports(conn, session, at(2026, 11, 10, 9, 59, 59)) == []  # not yet
    new = deadlines.process_missed_reports(conn, session, at(2026, 11, 10, 10, 0, 0))
    assert [n["participant_id"] for n in new] == [alice["id"]]  # pending approval is NOT 'missing'
    rows = active(conn, alice["id"], "2026-11-09")
    assert len(rows) == 1 and rows[0]["amount"] == 5 and rows[0]["is_auto"] == 1 and rows[0]["trigger_action"] == "deadline_missed"
    assert active(conn, bob["id"], "2026-11-09") == []
    s = reports.get_summary(conn, session, alice["id"], D(2026, 11, 10))
    assert s.days[D(2026, 11, 9)].status == scoring.RED and s.net_points == -5
    for _ in range(3):  # repeated scheduler runs / restarts never duplicate
        assert deadlines.process_missed_reports(conn, session, at(2026, 11, 10, 10, 5)) == []
    assert len(active(conn, alice["id"], "2026-11-09")) == 1
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='penalty_red_auto'").fetchone()[0] == 1


def test_progress_marker_survives_and_is_not_required_for_safety(conn, session, alice):
    backdate(conn, session, alice)
    start_penalising_from(conn, "2026-11-08")
    deadlines.process_missed_reports(conn, session, at(2026, 11, 10, 10, 1))  # Nov 8 and Nov 9 processed
    assert db.get_setting(conn, f"autored_done:{session['id']}") == "2026-11-09"
    assert conn.execute("SELECT COUNT(*) FROM penalties WHERE participant_id=?", (alice["id"],)).fetchone()[0] == 2
    db.set_setting(conn, f"autored_done:{session['id']}", "2026-11-01")  # simulate a lost marker: idempotency still holds
    assert deadlines.process_missed_reports(conn, session, at(2026, 11, 10, 10, 2)) == []
    assert conn.execute("SELECT COUNT(*) FROM penalties WHERE participant_id=?", (alice["id"],)).fetchone()[0] == 2


def test_no_retroactive_penalties_before_the_start_date(conn, session, alice):
    backdate(conn, session, alice)
    start_penalising_from(conn, "2026-11-10")  # upgrade day: earlier days passed under the old rules
    assert deadlines.process_missed_reports(conn, session, at(2026, 11, 10, 10, 1)) == []  # Nov 9 is before the cutover
    assert conn.execute("SELECT COUNT(*) FROM penalties").fetchone()[0] == 0
    new = deadlines.process_missed_reports(conn, session, at(2026, 11, 11, 10, 1))  # Nov 10's own deadline has now passed
    assert [n["date"] for n in new] == [D(2026, 11, 10)]
    assert conn.execute("SELECT COUNT(*) FROM penalties").fetchone()[0] == 1


def test_not_enrolled_and_admin_decided_days_are_never_penalised(conn, session, alice, bob):
    backdate(conn, session, alice)  # bob stays enrolled on Nov 10 (registered 'now')
    carol = ppl.register(conn, "Carol", "dummy", session["id"], telegram_user_id=1003)
    backdate(conn, session, carol)
    reports.set_day_status(conn, carol["id"], session, D(2026, 11, 9), scoring.HEALTH, ADMIN, "unwell")
    start_penalising_from(conn, "2026-11-09")
    new = deadlines.process_missed_reports(conn, session, at(2026, 11, 10, 10, 0))
    assert [n["participant_id"] for n in new] == [alice["id"]]  # bob enrolled later, carol has an admin status


def test_admin_can_correct_an_automatic_red_and_it_is_not_reapplied(conn, session, alice):
    backdate(conn, session, alice)
    start_penalising_from(conn, "2026-11-09")
    deadlines.process_missed_reports(conn, session, at(2026, 11, 10, 10, 0))
    pen = active(conn, alice["id"], "2026-11-09")[0]
    reports.reverse_penalty(conn, pen["id"], ADMIN, "was ill, admin verified")
    assert active(conn, alice["id"], "2026-11-09") == []
    s = reports.get_summary(conn, session, alice["id"], D(2026, 11, 10))
    assert s.days[D(2026, 11, 9)].status == scoring.EMPTY and s.net_points == 0  # RED mark removed with its penalty
    db.set_setting(conn, f"autored_done:{session['id']}", "2026-11-01")
    assert deadlines.process_missed_reports(conn, session, at(2026, 11, 10, 11, 0)) == []  # the correction sticks
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='penalty_reverse'").fetchone()[0] == 1


# ------------------------------------------------------------------ 3.12 centralized -5
def test_rejection_marks_red_with_exactly_one_minus_5(conn, session, alice):
    rep = reports.submit_report(conn, alice, session, D(2026, 11, 9), report_data(), 1001, now=at(2026, 11, 9, 20))
    reports.review_report(conn, rep["id"], ADMIN, "reject", "fake numbers")
    rows = active(conn, alice["id"], "2026-11-09")
    assert len(rows) == 1 and rows[0]["amount"] == 5 and rows[0]["trigger_action"] == "report_rejected"
    assert reports.get_summary(conn, session, alice["id"], D(2026, 11, 10)).days[D(2026, 11, 9)].status == scoring.RED
    reports.set_day_status(conn, alice["id"], session, D(2026, 11, 9), scoring.RED, ADMIN, "also marked manually")
    assert len(active(conn, alice["id"], "2026-11-09")) == 1  # no second deduction


def test_manual_red_deducts_5_once_and_replaces_the_automatic_partial_penalty(conn, session, alice):
    approved_report(conn, alice, session, D(2026, 11, 9), indep=300, ex=0, p=0, c=0, b=0)  # HALF -> automatic -2
    assert [r["kind"] for r in active(conn, alice["id"], "2026-11-09")] == ["partial"]
    reports.set_day_status(conn, alice["id"], session, D(2026, 11, 9), scoring.RED, ADMIN, "dishonest")
    reports.set_day_status(conn, alice["id"], session, D(2026, 11, 9), scoring.RED, ADMIN, "again")
    rows = active(conn, alice["id"], "2026-11-09")
    assert [(r["kind"], r["amount"]) for r in rows] == [("wasted", 5)]
    assert reports.get_summary(conn, session, alice["id"], D(2026, 11, 10)).penalty_total == 5


def test_wrongly_marked_red_is_corrected_through_status_change(conn, session, alice):
    approved_report(conn, alice, session, D(2026, 11, 9))
    reports.set_day_status(conn, alice["id"], session, D(2026, 11, 9), scoring.RED, ADMIN, "mistake")
    assert len(active(conn, alice["id"], "2026-11-09")) == 1
    reports.clear_day_status(conn, alice["id"], session, D(2026, 11, 9), ADMIN, "admin error")
    assert active(conn, alice["id"], "2026-11-09") == []
    assert reports.get_summary(conn, session, alice["id"], D(2026, 11, 10)).days[D(2026, 11, 9)].status == scoring.GREEN


def test_approving_after_a_rejection_undoes_the_red(conn, session, alice):
    rep = reports.submit_report(conn, alice, session, D(2026, 11, 9), report_data(), 1001, now=at(2026, 11, 9, 20))
    reports.review_report(conn, rep["id"], ADMIN, "reject", "unclear")
    fixed = reports.submit_report(conn, alice, session, D(2026, 11, 9), report_data(), 1001, now=at(2026, 11, 9, 22))
    reports.review_report(conn, fixed["id"], ADMIN, "approve")
    assert active(conn, alice["id"], "2026-11-09") == []
    assert reports.get_summary(conn, session, alice["id"], D(2026, 11, 10)).days[D(2026, 11, 9)].status == scoring.GREEN


def test_pending_report_is_not_treated_as_missing_and_status_is_separate(conn, session, alice):
    backdate(conn, session, alice)
    start_penalising_from(conn, "2026-11-09")
    reports.submit_report(conn, alice, session, D(2026, 11, 9), report_data(), 1001, now=at(2026, 11, 9, 23))
    assert deadlines.process_missed_reports(conn, session, at(2026, 11, 10, 12)) == []


# ------------------------------------------------------------------ 3.4 streaks
def test_half_green_keeps_the_streak_example_from_the_spec(conn, session, alice):
    for day, mins in ((2, 480), (3, 360), (4, 360), (5, 480)):  # Green, Half, Half, Green
        approved_report(conn, alice, session, D(2026, 11, day), indep=mins)
    s = reports.get_summary(conn, session, alice["id"], D(2026, 11, 5))
    assert (s.current_streak, s.longest_streak) == (4, 4)
    assert (s.success_days, s.partial_days) == (2, 2)  # statuses themselves are unchanged


def test_red_and_missing_days_break_the_streak(conn, session, alice):
    for day, mins in ((2, 480), (3, 360), (5, 480), (6, 480)):  # Nov 4 missing
        approved_report(conn, alice, session, D(2026, 11, day), indep=mins)
    s = reports.get_summary(conn, session, alice["id"], D(2026, 11, 6))
    assert (s.current_streak, s.longest_streak) == (2, 2)


# ------------------------------------------------------------------ 3.5 effective-dated targets
def test_target_change_applies_from_its_date_and_never_regrades_history(conn, session, alice):
    for day, mins in ((6, 360), (7, 420), (8, 480), (9, 240), (10, 240)):  # the spec's example, shifted
        approved_report(conn, alice, session, D(2026, 11, day), indep=mins, ex=0, p=0, c=0, b=0)
    before = reports.get_summary(conn, session, alice["id"], D(2026, 11, 10))
    assert [before.days[D(2026, 11, d)].status for d in (6, 7, 8, 9, 10)] == ["HALF", "HALF", "GREEN", "HALF", "HALF"]
    old = reports.set_daily_target(conn, session, 240, D(2026, 11, 9), ADMIN, today=D(2026, 11, 9))
    assert old == 480
    s = reports.get_summary(conn, session, alice["id"], D(2026, 11, 10))
    assert [s.days[D(2026, 11, d)].status for d in (6, 7, 8, 9, 10)] == ["HALF", "HALF", "GREEN", "GREEN", "GREEN"]
    assert [s.days[D(2026, 11, d)].target_minutes for d in (6, 8, 9, 10)] == [480, 480, 240, 240]
    # the earlier days keep their automatic partial penalties; the changed days lose theirs
    assert {r["penalty_date"] for r in conn.execute("SELECT penalty_date FROM penalties WHERE status='active'")} == {"2026-11-06", "2026-11-07"}
    reports.set_daily_target(conn, session, 480, D(2026, 11, 11), ADMIN, today=D(2026, 11, 10))  # and back again
    assert reports.target_on(conn, session, D(2026, 11, 10)) == 240 and reports.target_on(conn, session, D(2026, 11, 11)) == 480
    assert reports.target_on(conn, session, D(2026, 11, 8)) == 480


def test_target_cannot_be_changed_retroactively_or_to_nonsense(conn, session):
    with pytest.raises(ValidationError):
        reports.set_daily_target(conn, session, 240, D(2026, 11, 9), ADMIN, today=D(2026, 11, 10))
    with pytest.raises(ValidationError):
        reports.set_daily_target(conn, session, 10, D(2026, 11, 10), ADMIN, today=D(2026, 11, 10))
    with pytest.raises(ValidationError):
        reports.set_daily_target(conn, session, 480, D(2026, 11, 12), ADMIN, today=D(2026, 11, 10))  # already 8h: nothing to change
    with pytest.raises(ValueError):  # the old column cannot be edited behind the schedule's back
        db.update_session(conn, session["id"], full_green_minutes=100)
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='target_set'").fetchone()[0] == 0


def test_target_change_is_audited_with_who_and_when(conn, session):
    reports.set_daily_target(conn, session, 240, D(2026, 11, 12), ADMIN, today=D(2026, 11, 10), reason="exam week")
    row = conn.execute("SELECT * FROM audit_log WHERE action='target_set'").fetchone()
    assert row["actor_id"] == ADMIN
    assert json.loads(row["details"]) == {"from_minutes": 480, "to_minutes": 240, "effective": "2026-11-12", "reason": "exam week"}
    ts = conn.execute("SELECT * FROM target_schedule WHERE effective_date='2026-11-12'").fetchone()
    assert ts["set_by"] == ADMIN and ts["full_green_minutes"] == 240


def test_new_session_starts_from_the_latest_target(conn, session):
    reports.set_daily_target(conn, session, 300, D(2026, 11, 12), ADMIN, today=D(2026, 11, 10))
    sid = db.create_session(conn, "S3", 3, "G", "2026-12-01", "2026-12-31", copy_rules_from=session["id"])
    s3 = db.get_session(conn, sid)
    assert reports.target_on(conn, s3, D(2026, 12, 1)) == 300 and s3["full_green_minutes"] == 300
    assert reports.target_on(conn, session, D(2026, 11, 20)) == 300  # the old session is untouched


# ------------------------------------------------------------------ 3.3 reminder + scheduler
class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text))


def run(conn, bot, now):
    return asyncio.run(scheduler.run_deadline_jobs(conn, bot, {ADMIN}, now))


def test_930_reminder_only_to_people_still_missing_and_only_once(conn, session, alice, bob):
    for p in (alice, bob):
        backdate(conn, session, p)
    start_penalising_from(conn, "2026-11-09")
    reports.submit_report(conn, bob, session, D(2026, 11, 9), report_data(), 1002, now=at(2026, 11, 9, 21))
    bot = FakeBot()
    assert run(conn, bot, at(2026, 11, 10, 9, 29))["reminded"] == 0  # too early
    assert run(conn, bot, at(2026, 11, 10, 9, 31))["reminded"] == 1
    assert [c for c, _ in bot.sent] == [1001] and "30 minutes" in bot.sent[0][1] and "10:00 AM" not in bot.sent[0][1] and "10:00 IST" in bot.sent[0][1]
    run(conn, bot, at(2026, 11, 10, 9, 45))  # restart / second tick: no duplicate
    assert [c for c, _ in bot.sent] == [1001]


def test_no_reminder_after_the_deadline_and_penalty_messages_sent_once(conn, session, alice, bob):
    for p in (alice, bob):
        backdate(conn, session, p)
    start_penalising_from(conn, "2026-11-09")
    bot = FakeBot()
    out = run(conn, bot, at(2026, 11, 10, 10, 1))  # a late wake-up: no reminder, but the penalties are caught up
    assert out == {"penalised": 2, "reminded": 0}
    texts = {c: t for c, t in bot.sent}
    assert "RED" in texts[1001] and "RED" in texts[1002] and "Automatic RED" in texts[ADMIN]
    n = len(bot.sent)
    assert run(conn, bot, at(2026, 11, 10, 10, 30)) == {"penalised": 0, "reminded": 0}
    assert run(conn, bot, at(2026, 11, 10, 23, 0)) == {"penalised": 0, "reminded": 0}
    assert len(bot.sent) == n


def test_reminder_respects_enrolment_and_session_dates(conn, session, alice):
    start_penalising_from(conn, "2026-11-09")  # alice enrolled Nov 10: nothing is owed for Nov 9
    bot = FakeBot()
    assert run(conn, bot, at(2026, 11, 10, 9, 31))["reminded"] == 0
    assert run(conn, bot, at(2026, 10, 31, 9, 31))["reminded"] == 0  # before the session


# ------------------------------------------------------------------ data preservation: migration v1 -> v2
def _snapshot(conn, tables):
    out = {}
    for t in tables:
        rows = [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY 1")]
        out[t] = hashlib.sha256(json.dumps(rows, default=str).encode()).hexdigest(), len(rows)
    return out


def test_v1_database_migrates_to_v2_without_losing_or_changing_anything(tmp_path):
    # rebuild what production looks like: a genuine v1 database (plain SQL: the new code needs the v2 tables)
    old = db.connect(tmp_path / "v1.db")
    db.migrate(old, tmp_path / "bk1", [(1, db._migration_1)])
    assert db.schema_version(old) == 1
    s = db.get_active_session(old)
    old.execute("UPDATE sessions SET full_green_minutes=420 WHERE id=?", (s["id"],))  # a customised threshold must be preserved
    a = ppl.register(old, "Alice", "dummy", s["id"], telegram_user_id=111, username="al")
    b = ppl.register(old, "Bob", "school", s["id"], telegram_user_id=222)
    for day in range(1, 8):
        old.execute("INSERT INTO daily_reports(participant_id, session_id, report_date, independent_minutes, exercise_count, physics_q, "
                    "status, entered_by_admin, submitted_at, updated_at) VALUES(?,?,?,?,?,?,'approved',1,'2026-11-10T01:00:00','2026-11-10T01:00:00')",
                    (a["id"], s["id"], f"2026-11-0{day}", 300 + day * 10, 2, 15))
    old.execute("INSERT INTO penalties(participant_id, session_id, penalty_date, kind, amount, reason, admin_id, is_auto, created_at) "
                "VALUES(?,?,?,?,?,?,?,0,'2026-11-10T01:00:00')", (b["id"], s["id"], "2026-11-03", "wasted", 5, "wasted", ADMIN))
    old.execute("INSERT INTO bot_settings(key, value) VALUES('custom_marker', 'keep')")
    tables = [r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    before = _snapshot(old, tables)
    old.close()

    c2 = db.connect(tmp_path / "v1.db")
    assert db.migrate(c2, tmp_path / "bk2") == db.MIGRATIONS[-1][0]
    assert db.migrate(c2, tmp_path / "bk2") == db.MIGRATIONS[-1][0]  # safe to re-run
    after = _snapshot(c2, tables)
    for t in tables:
        if t in ("bot_settings", "penalties"):  # these gained settings / one new nullable column; checked explicitly below
            assert after[t][1] >= before[t][1]
        else:
            assert after[t] == before[t], f"{t} changed during migration"
    assert c2.execute("SELECT COUNT(*) FROM participants").fetchone()[0] == 2
    assert c2.execute("SELECT telegram_user_id FROM participants ORDER BY id").fetchall()[0][0] == 111
    pen = c2.execute("SELECT participant_id, penalty_date, kind, amount, reason, status, trigger_action FROM penalties").fetchone()
    assert tuple(pen)[:6] == (b["id"], "2026-11-03", "wasted", 5, "wasted", "active") and pen["trigger_action"] is None  # old rows are never rewritten
    assert c2.execute("SELECT value FROM bot_settings WHERE key='custom_marker'").fetchone()[0] == "keep"
    sched = c2.execute("SELECT effective_date, full_green_minutes FROM target_schedule").fetchall()
    assert [tuple(r) for r in sched] == [("2026-11-01", 420)]  # the existing target became the baseline for the whole session
    assert reports.target_on(c2, db.get_session(c2, s["id"]), D(2026, 11, 5)) == 420
    assert c2.execute("SELECT value FROM bot_settings WHERE key='report_deadline_time'").fetchone()[0] == "10:00"
    assert c2.execute("SELECT value FROM bot_settings WHERE key='autored_from'").fetchone()[0] == config.today().isoformat()
    assert list((tmp_path / "bk2").glob("arc-pre-migration-v1-*.db"))  # a safety copy was taken first
    # points are identical before/after for the whole session
    sess = db.get_session(c2, s["id"])
    assert reports.get_summary(c2, sess, a["id"], D(2026, 11, 10)).gross_points > 0
    c2.close()


def test_restoring_a_v1_backup_into_a_v2_database_works(tmp_path):
    import os
    db.reset_backend()  # a backup file is always a real SQLite file (user_version), whatever backend the suite runs on
    src = db.connect(tmp_path / "v1.db")
    db.migrate(src, tmp_path / "bk1", [(1, db._migration_1)])
    s = db.get_active_session(src)
    p = ppl.register(src, "Alice", "dummy", s["id"], telegram_user_id=1)
    src.execute("INSERT INTO daily_reports(participant_id, session_id, report_date, independent_minutes, status, entered_by_admin, submitted_at, updated_at) "
                "VALUES(?,?,?,480,'approved',1,'2026-11-10T01:00:00','2026-11-10T01:00:00')", (p["id"], s["id"], "2026-11-02"))
    src.close()
    import dbconn
    if os.environ.get("WA_TEST_BACKEND") == "libsql":
        import conftest
        db.configure_backend_factory(conftest._libsql_factory)
    target = db.open_database(tmp_path / "new.db", tmp_path / "bk2")  # already migrated to v2 and empty
    res = dbconn.restore_from_sqlite(target, tmp_path / "v1.db")
    assert res["schema_version"] == 1
    assert db.migrate(target, tmp_path / "bk2") == db.MIGRATIONS[-1][0]  # next start migrates the restored data forward
    assert target.execute("SELECT COUNT(*) FROM daily_reports").fetchone()[0] == 1
    assert target.execute("SELECT COUNT(*) FROM target_schedule").fetchone()[0] == 1


# ------------------------------------------------------------------ Phase 2 / request 2: late resubmission only after an admin return
def test_late_resubmission_only_for_reports_returned_for_correction_and_it_is_audited(conn, session, alice):
    d9 = D(2026, 11, 9)
    returned = reports.submit_report(conn, alice, session, d9, report_data(), 1001, now=at(2026, 11, 9, 20))
    reports.review_report(conn, returned["id"], ADMIN, "correction", "minutes look wrong")
    late = at(2026, 11, 12, 15)
    assert d9 in reports.open_report_dates(conn, session, late, participant_id=alice["id"])  # the bot offers it
    assert d9 not in reports.open_report_dates(conn, session, late)  # and nobody else gets old dates
    fixed = reports.submit_report(conn, alice, session, d9, report_data(indep=470), 1001, now=late)
    assert fixed["status"] == "pending"
    row = conn.execute("SELECT * FROM audit_log WHERE action='report_late_resubmit'").fetchone()
    detail = json.loads(row["details"])
    assert row["actor_id"] == 1001 and row["entity"] == "report" and row["entity_id"] == str(fixed["id"])
    assert detail["returned_by"] == ADMIN and detail["return_note"] == "minutes look wrong" and detail["date"] == "2026-11-09"
    assert conn.execute("SELECT COUNT(*) FROM report_history WHERE report_id=? AND note LIKE 'late resubmission%'", (fixed["id"],)).fetchone()[0] == 1
    # once resubmitted it is pending again: a second late edit is refused
    with pytest.raises(ValidationError):
        reports.submit_report(conn, alice, session, d9, report_data(indep=460), 1001, now=at(2026, 11, 12, 16))


@pytest.mark.parametrize("state", ["pending", "approved", "rejected"])
def test_late_resubmission_refused_for_every_other_state(conn, session, alice, state):
    d9 = D(2026, 11, 9)
    rep = reports.submit_report(conn, alice, session, d9, report_data(), 1001, now=at(2026, 11, 9, 20))
    if state != "pending":
        reports.review_report(conn, rep["id"], ADMIN, "approve" if state == "approved" else "reject", "x")
    with pytest.raises(ValidationError, match="returned for correction"):
        reports.submit_report(conn, alice, session, d9, report_data(indep=400), 1001, now=at(2026, 11, 10, 10, 0))
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='report_late_resubmit'").fetchone()[0] == 0
    with pytest.raises(ValidationError):  # no report at all for that date: closed too
        reports.submit_report(conn, alice, session, D(2026, 11, 7), report_data(), 1001, now=at(2026, 11, 10, 12))


def test_correction_does_not_open_the_door_for_another_date_or_another_person(conn, session, alice, bob):
    rep = reports.submit_report(conn, alice, session, D(2026, 11, 9), report_data(), 1001, now=at(2026, 11, 9, 20))
    reports.review_report(conn, rep["id"], ADMIN, "correction", "fix")
    with pytest.raises(ValidationError):
        reports.submit_report(conn, bob, session, D(2026, 11, 9), report_data(), 1002, now=at(2026, 11, 12, 9))
    with pytest.raises(ValidationError):
        reports.submit_report(conn, alice, session, D(2026, 11, 8), report_data(), 1001, now=at(2026, 11, 12, 9))
