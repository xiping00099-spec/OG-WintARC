"""Phase 2.5: admin report-date correction and custom point adjustments (data layer)."""
import json
from datetime import date, datetime

import pytest

import achievements as ach
import adjustments as adj
import config
import database as db
import deadlines
import participants as ppl
import reports
import scoring
import targets
from conftest import ADMIN, approved_report, report_data
from utils import ValidationError

D = date


def at(m, d, hh=12, mm=0):
    return datetime(2026, m, d, hh, mm, tzinfo=config.TZ)


def day(n):
    return D(2026, 11, n)


@pytest.fixture(autouse=True)
def _clock(conn, session, alice):
    config.now_func = lambda: at(11, 25)
    db.set_setting(conn, "autored_from", "2026-11-01")
    conn.execute("UPDATE session_members SET enrolled_at='2026-11-01T08:00:00+05:30' WHERE participant_id=?", (alice["id"],))


def active_pen(conn, pid, d):
    return conn.execute("SELECT * FROM penalties WHERE participant_id=? AND penalty_date=? AND status='active'", (pid, d)).fetchall()


def submit(conn, session, person, n, hh, mins=480, tg=1001):
    """A participant submits the report for day n at hh:00 on day n (the clock really is at that moment while it is stored)."""
    config.now_func = lambda: at(11, n, hh)
    try:
        return reports.submit_report(conn, person, session, day(n), report_data(indep=mins), tg)
    finally:
        config.now_func = lambda: at(11, 25)


# ===================================================================== report date correction
def test_move_keeps_timestamp_and_history_fixes_both_dates_and_is_reversible(conn, session, alice):
    db.set_setting(conn, "autored_from", "2026-11-20")  # automatic RED applies from the 20th in this scenario
    rep = submit(conn, session, alice, 21, 8)  # sent at 08:00 on the 21st, mistakenly dated the 21st; it was meant for the 20th
    reports.review_report(conn, rep["id"], ADMIN, "approve")
    deadlines.process_missed_reports(conn, session, at(11, 21, 10, 1))  # the 20th looked missing at 10:00 -> automatic RED -5
    assert [p["amount"] for p in active_pen(conn, alice["id"], "2026-11-20")] == [5]
    before = conn.execute("SELECT * FROM daily_reports WHERE id=?", (rep["id"],)).fetchone()
    config.now_func = lambda: at(11, 22, 12)  # the 21st's own deadline (22nd 10:00) has passed
    info = reports.change_report_date(conn, rep["id"], day(20), ADMIN, "wrong day typed", at(11, 22, 12))
    after = conn.execute("SELECT * FROM daily_reports WHERE id=?", (rep["id"],)).fetchone()
    assert after["report_date"] == "2026-11-20" and after["submitted_at"] == before["submitted_at"] and after["version"] == before["version"]
    assert after["independent_minutes"] == before["independent_minutes"] and after["status"] == "approved"
    assert info["new_auto_red_reversed"] is True and info["old_penalised"] is True
    assert active_pen(conn, alice["id"], "2026-11-20") == []  # a report exists there now: the automatic RED is reversed
    pen21 = active_pen(conn, alice["id"], "2026-11-21")
    assert [(p["amount"], p["is_auto"], p["trigger_action"]) for p in pen21] == [(5, 1, "deadline_missed")]  # the newly missing day
    s = reports.get_summary(conn, session, alice["id"], day(22))
    assert s.days[day(20)].status == scoring.GREEN and s.days[day(21)].status == scoring.RED and s.net_points == 13 - 5
    h = conn.execute("SELECT * FROM report_history WHERE report_id=? ORDER BY id DESC", (rep["id"],)).fetchone()
    assert h["action"] == "date_changed" and h["actor_id"] == ADMIN and "2026-11-21 -> 2026-11-20" in h["note"] and "wrong day typed" in h["note"]
    rec = conn.execute("SELECT * FROM report_date_changes").fetchone()
    assert (rec["admin_id"], rec["old_date"], rec["new_date"], rec["reason"], rec["original_submitted_at"]) == (ADMIN, "2026-11-21", "2026-11-20", "wrong day typed", before["submitted_at"])
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='report_date_changed'").fetchone()[0] == 1
    # and back again: both dates are fixed once more, nothing is stuck
    reports.change_report_date(conn, rep["id"], day(21), ADMIN, "it was right after all", at(11, 22, 12))
    assert [p["amount"] for p in active_pen(conn, alice["id"], "2026-11-20")] == [5] and active_pen(conn, alice["id"], "2026-11-21") == []
    assert reports.get_summary(conn, session, alice["id"], day(22)).net_points == 13 - 5
    assert conn.execute("SELECT COUNT(*) FROM report_date_changes").fetchone()[0] == 2


def test_a_move_can_never_bypass_the_deadline_rules(conn, session, alice):
    late = submit(conn, session, alice, 24, 15)  # submitted on the 24th at 15:00, for the 24th
    with pytest.raises(ValidationError, match="bypass the deadline"):
        reports.change_report_date(conn, late["id"], day(22), ADMIN, "please", at(11, 25))  # the 22nd closed on the 23rd at 10:00
    with pytest.raises(ValidationError, match="bypass the deadline"):
        reports.change_report_date(conn, late["id"], day(23), ADMIN, "please", at(11, 25))  # the 23rd closed on the 24th at 10:00
    on_time = submit(conn, session, alice, 21, 8, 400)  # submitted on the 21st at 08:00
    reports.change_report_date(conn, on_time["id"], day(20), ADMIN, "meant the 20th", at(11, 25))  # the 20th closes on the 21st at 10:00: still on time
    assert reports.get_report_by_id(conn, on_time["id"])["report_date"] == "2026-11-20"
    assert reports.get_report_by_id(conn, late["id"])["report_date"] == "2026-11-24"  # the refused one never moved
    assert conn.execute("SELECT COUNT(*) FROM report_date_changes").fetchone()[0] == 1  # only the legitimate move was recorded


def test_other_forbidden_moves(conn, session, alice, bob):
    rep = submit(conn, session, alice, 22, 15)
    tomorrow_rep = submit(conn, session, alice, 24, 9)
    other = submit(conn, session, bob, 22, 16, tg=1002)
    cases = [(rep, day(25), "after the day it was submitted"), (rep, D(2026, 10, 30), "outside the session"), (rep, D(2026, 12, 3), "outside the session"), (rep, day(26), "future"),
             (rep, day(22), "same as the current"), (tomorrow_rep, day(22), "already has a report")]
    for r, nd, msg in cases:
        with pytest.raises(ValidationError, match=msg):
            reports.change_report_date(conn, r["id"], nd, ADMIN, "reason", at(11, 25))
    with pytest.raises(ValidationError, match="reason is required"):
        reports.change_report_date(conn, tomorrow_rep["id"], day(23), ADMIN, "  ", at(11, 25))
    assert conn.execute("SELECT COUNT(*) FROM report_date_changes").fetchone()[0] == 0
    reports.review_report(conn, other["id"], ADMIN, "reject", "bad")
    with pytest.raises(ValidationError, match="rejected report cannot be moved"):
        reports.change_report_date(conn, other["id"], day(21), ADMIN, "x", at(11, 25))


def test_admin_entered_reports_follow_admin_rules_not_participant_deadlines(conn, session, alice):
    rep = approved_report(conn, alice, session, day(5), indep=480)  # entered by an admin today (25th)
    reports.change_report_date(conn, rep["id"], day(3), ADMIN, "logged under the wrong day", at(11, 25))  # allowed: admin entries may be any past day
    assert reports.get_report_by_id(conn, rep["id"])["report_date"] == "2026-11-03"
    with pytest.raises(ValidationError, match="future"):
        reports.change_report_date(conn, rep["id"], day(26), ADMIN, "x", at(11, 25))


def test_streaks_points_and_partial_penalties_are_recalculated(conn, session, alice):
    for n in range(1, 8):
        approved_report(conn, alice, session, day(n), indep=480)
    base = reports.get_summary(conn, session, alice["id"], day(10))
    assert base.longest_streak == 7
    rep = reports.get_report(conn, alice["id"], session["id"], day(4))
    reports.change_report_date(conn, rep["id"], day(9), ADMIN, "wrong day", at(11, 25))
    s = reports.get_summary(conn, session, alice["id"], day(10))
    assert s.longest_streak == 3 and s.days[day(4)].status != scoring.GREEN and s.days[day(9)].status == scoring.GREEN  # 1-3 | gap | 5-7 | gap | 9
    assert s.gross_points == base.gross_points  # the report's own points moved with it
    # a half-green report carries the automatic -2 partial penalty: it follows the report to its new date
    half = approved_report(conn, alice, session, day(12), indep=360)
    assert [p["amount"] for p in active_pen(conn, alice["id"], "2026-11-12")] == [2]
    reports.change_report_date(conn, half["id"], day(13), ADMIN, "wrong day", at(11, 25))
    assert [p["penalty_date"] for p in conn.execute("SELECT penalty_date FROM penalties WHERE status='active' AND kind='partial'")] == ["2026-11-13"]


def test_no_penalty_for_the_old_date_before_the_cutover_or_before_its_deadline(conn, session, alice):
    db.set_setting(conn, "autored_from", "2026-11-20")
    rep = approved_report(conn, alice, session, day(10), indep=480)
    info = reports.change_report_date(conn, rep["id"], day(11), ADMIN, "x", at(11, 25))
    assert info["old_penalised"] is False and active_pen(conn, alice["id"], "2026-11-10") == []  # before autored_from: never penalised
    rep2 = approved_report(conn, alice, session, day(24), indep=480)
    config.now_func = lambda: at(11, 25, 9)  # the 24th's deadline is the 25th 10:00: still open
    info = reports.change_report_date(conn, rep2["id"], day(23), ADMIN, "x", at(11, 25, 9))
    assert info["old_penalised"] is False


def test_a_failure_halfway_changes_nothing(conn, session, alice, monkeypatch):
    rep = submit(conn, session, alice, 21, 8)
    reports.review_report(conn, rep["id"], ADMIN, "approve")
    monkeypatch.setattr(reports, "apply_missed_report_red", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("database went away")))
    with pytest.raises(RuntimeError):
        reports.change_report_date(conn, rep["id"], day(20), ADMIN, "x", at(11, 25))
    assert reports.get_report_by_id(conn, rep["id"])["report_date"] == "2026-11-21"
    assert conn.execute("SELECT COUNT(*) FROM report_date_changes").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM report_history WHERE action='date_changed'").fetchone()[0] == 0


def test_finalised_sessions_are_frozen(conn, session, alice):
    rep = approved_report(conn, alice, session, day(5), indep=480)
    config.now_func = lambda: at(12, 2)
    ach.finalize_session(conn, session, at(12, 2), force=True, admin_id=ADMIN)
    with pytest.raises(ValidationError, match="finalised"):
        reports.change_report_date(conn, rep["id"], day(6), ADMIN, "x", at(12, 2))


# ===================================================================== custom point adjustments
def pts(conn, session, p, today=None):
    return reports.get_summary(conn, session, p["id"], today or day(25)).net_points


def test_adjustments_award_and_deduct_and_count_in_the_totals(conn, session, alice, bob):
    approved_report(conn, alice, session, day(5), indep=480)
    approved_report(conn, bob, session, day(5), indep=480)
    base = pts(conn, session, alice)
    a = adj.add_adjustment(conn, session, alice["id"], 7, "helped organise the group", ADMIN)
    b = adj.add_adjustment(conn, session, alice["id"], -3, "disturbed the study room", ADMIN)
    s = reports.get_summary(conn, session, alice["id"], day(25))
    assert s.adjustment_total == 4 and s.net_points == base + 4 and s.gross_points == 13 and s.penalty_total == 0  # penalties untouched
    assert conn.execute("SELECT COUNT(*) FROM penalties").fetchone()[0] == 0
    assert pts(conn, session, bob) == base  # only the chosen participant
    import leaderboard
    ranked = leaderboard.rank(reports.build_summaries(conn, session, day(25)), "net")
    assert [(r, s.name) for r, s in ranked][0][1] == "Alice"  # the adjustment decides the ranking
    assert (a["amount"], b["amount"], a["admin_id"], a["status"]) == (7, -3, ADMIN, "active")


def test_adjustment_history_is_permanent_and_audited(conn, session, alice):
    a = adj.add_adjustment(conn, session, alice["id"], 12, "won the weekly quiz", ADMIN)
    row = conn.execute("SELECT * FROM audit_log WHERE action='points_adjusted'").fetchone()
    detail = json.loads(row["details"])
    assert row["actor_id"] == ADMIN and row["entity_id"] == str(alice["id"])
    assert (detail["amount"], detail["reason"], detail["adjustment"]) == (12, "won the weekly quiz", a["id"]) and row["created_at"]
    stored = adj.get(conn, a["id"])
    assert (stored["participant_id"], stored["amount"], stored["reason"], stored["admin_id"]) == (alice["id"], 12, "won the weekly quiz", ADMIN) and stored["created_at"]


def test_reversal_is_audited_keeps_the_row_and_stops_counting(conn, session, alice):
    a = adj.add_adjustment(conn, session, alice["id"], 20, "bonus", ADMIN)
    base = pts(conn, session, alice) - 20
    r = adj.reverse_adjustment(conn, a["id"], 99, "typed the wrong person")
    assert r["status"] == "reversed" and r["reversed_by"] == 99 and r["reversal_reason"] == "typed the wrong person" and r["reversed_at"]
    assert pts(conn, session, alice) == base and adj.get(conn, a["id"]) is not None  # nothing deleted
    with pytest.raises(ValidationError, match="already reversed"):
        adj.reverse_adjustment(conn, a["id"], ADMIN, "again")
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='points_adjustment_reversed'").fetchone()[0] == 1
    assert len(adj.list_adjustments(conn, session["id"], alice["id"])) == 1  # still in the history, marked reversed


@pytest.mark.parametrize("amount,reason,msg", [(0, "x reason", "zero"), (501, "too much", "between"), (-501, "too much", "between"),
                                               (5, "", "reason is required"), (5, "ab", "reason is required"), (2.5, "half point", "whole number"), (True, "bool", "whole number")])
def test_adjustment_validation(conn, session, alice, amount, reason, msg):
    with pytest.raises(ValidationError, match=msg):
        adj.add_adjustment(conn, session, alice["id"], amount, reason, ADMIN)
    assert conn.execute("SELECT COUNT(*) FROM point_adjustments").fetchone()[0] == 0


def test_adjustment_limit_is_configurable_and_membership_enforced(conn, session, alice):
    db.set_setting(conn, "adjust_max", "2000")
    adj.add_adjustment(conn, session, alice["id"], 1500, "special award", ADMIN)
    stranger = ppl.register(conn, "Zed", "dummy", session["id"], telegram_user_id=4040)
    sid = db.create_session(conn, "WINTER ARC", 3, "G", "2026-12-01", "2026-12-31", copy_rules_from=session["id"])
    with pytest.raises(ValidationError, match="not enrolled"):
        adj.add_adjustment(conn, db.get_session(conn, sid), stranger["id"], 5, "wrong session", ADMIN)


def test_adjustments_belong_to_one_session_and_feed_ranks_but_not_other_sessions(conn, session, alice):
    adj.add_adjustment(conn, session, alice["id"], 250, "champion bonus", ADMIN)
    ranks = ach.list_ranks(conn)
    assert ach.rank_for(ranks, pts(conn, session, alice))["name"] == "Warrior"  # 250+ points counts toward the rank (210-319)
    adj.add_adjustment(conn, session, alice["id"], 80, "more", ADMIN)
    assert ach.rank_for(ranks, pts(conn, session, alice))["name"] == "Elite"  # 330+ >= 320
    sid = db.create_session(conn, "WINTER ARC", 3, "G", "2026-12-01", "2026-12-31", copy_rules_from=session["id"])
    conn.execute("INSERT INTO session_members(session_id, participant_id, enrolled_at, is_active) VALUES(?,?,?,1)", (sid, alice["id"], "2026-12-01T08:00:00+05:30"))
    config.now_func = lambda: at(12, 5)
    assert reports.get_summary(conn, db.get_session(conn, sid), alice["id"], D(2026, 12, 5)).net_points == 0


def test_adjustments_are_blocked_after_a_session_is_finalised(conn, session, alice):
    a = adj.add_adjustment(conn, session, alice["id"], 5, "before the end", ADMIN)
    config.now_func = lambda: at(12, 2)
    ach.finalize_session(conn, session, at(12, 2), force=True, admin_id=ADMIN)
    with pytest.raises(ValidationError, match="finalised"):
        adj.add_adjustment(conn, session, alice["id"], 5, "too late", ADMIN)
    with pytest.raises(ValidationError, match="finalised"):
        adj.reverse_adjustment(conn, a["id"], ADMIN, "too late")


# ===================================================================== migration v4 keeps everything
def test_v3_database_migrates_to_v4_with_every_existing_row_unchanged(tmp_path):
    import hashlib
    c = db.connect(tmp_path / "prod.db")
    db.migrate(c, tmp_path / "bk", db.MIGRATIONS[:3])  # exactly what the previous release created
    s = db.get_active_session(c)
    a = ppl.register(c, "Alice", "dummy", s["id"], telegram_user_id=111)
    b = ppl.register(c, "Bob", "school", s["id"], telegram_user_id=222)
    for n in range(1, 6):
        c.execute("INSERT INTO daily_reports(participant_id, session_id, report_date, independent_minutes, exercise_count, physics_q, status, submitted_at, updated_at) "
                  "VALUES(?,?,?,?,?,?,'approved','2026-11-10T01:00:00+05:30','2026-11-10T01:00:00+05:30')", (a["id"], s["id"], f"2026-11-0{n}", 400 + n, 2, 15))
    c.execute("INSERT INTO daily_targets(participant_id, session_id, target_date, planned_minutes, planned_physics, submitted_at, updated_at) VALUES(?,?,?,?,?,?,?)",
              (a["id"], s["id"], "2026-11-04", 480, 40, "2026-11-04T07:00:00+05:30", "2026-11-04T07:00:00+05:30"))
    c.execute("INSERT INTO penalties(participant_id, session_id, penalty_date, kind, amount, reason, admin_id, is_auto, created_at) VALUES(?,?,?,?,?,?,?,0,'2026-11-10T01:00:00+05:30')",
              (b["id"], s["id"], "2026-11-03", "wasted", 5, "wasted", ADMIN))
    c.execute("INSERT INTO milestone_awards(participant_id, milestone_key, scope, session_id, points, unlocked_on, awarded_at) VALUES(?,?,?,?,?,?,?)",
              (a["id"], "s_hours_25", "session", s["id"], 2, "2026-11-04", "2026-11-10T01:00:00+05:30"))
    c.execute("INSERT INTO bot_settings(key, value) VALUES('custom_marker', 'keep')")
    tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    digest = lambda t: hashlib.sha256(json.dumps([tuple(r) for r in c.execute(f"SELECT * FROM {t} ORDER BY 1")], default=str).encode()).hexdigest()
    before = {t: digest(t) for t in tables}
    counts = {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
    c.close()

    c = db.connect(tmp_path / "prod.db")
    assert db.migrate(c, tmp_path / "bk2") == db.MIGRATIONS[-1][0] and db.migrate(c, tmp_path / "bk2") == db.MIGRATIONS[-1][0]  # safe to re-run
    for t in tables:
        if t == "bot_settings":
            continue  # new settings are added; checked below
        assert digest(t) == before[t] and c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == counts[t], f"{t} changed during migration"
    assert c.execute("SELECT value FROM bot_settings WHERE key='custom_marker'").fetchone()[0] == "keep"
    assert {r[0]: r[1] for r in c.execute("SELECT key, value FROM bot_settings WHERE key IN ('adjust_max','checklist_max_items','backup_include_media')")} == {
        "adjust_max": "500", "checklist_max_items": "20", "backup_include_media": "0"}
    for t in ("media", "target_lists", "target_items", "target_list_history", "point_adjustments", "report_date_changes"):
        assert c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == 0  # new, empty
    # the old planned-hours target is still there and still readable next to the new checklists
    hist = targets.history(c, a["id"], s["id"])
    assert len(hist) == 1 and hist[0]["legacy"]["planned_minutes"] == 480 and hist[0]["checklist"] is None
    summ = reports.get_summary(c, s, a["id"], D(2026, 11, 10))
    assert summ.adjustment_total == 0 and summ.bonus_points == 2 and summ.gross_points > 0  # old awards and points intact
    assert list((tmp_path / "bk2").glob("arc-pre-migration-v3-*.db"))  # a safety copy was written first
