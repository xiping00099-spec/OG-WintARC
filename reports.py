"""
reports.py - the service layer: daily targets, daily reports, penalties, day-status overrides
and the per-participant statistics that every other module (leaderboard, chart, export,
dashboard) reuses. Points are NEVER stored: they are recomputed from approved reports,
so editing a report can never "add points on top of old points".
"""
import dataclasses
import json
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta

import config
import database as db
import participants as ppl
import scoring
import holidays
from scoring import Rules
from utils import ValidationError, clean_text

log = logging.getLogger(__name__)

REPORT_STATES = ("draft", "pending", "approved", "rejected", "correction_requested")
PENALTY_KINDS = ("wasted", "partial", "health")


# ------------------------------------------------------------------ small helpers
def parse_date(text) -> date:
    try:
        return datetime.strptime(str(text).strip(), "%Y-%m-%d").date()
    except ValueError:
        raise ValidationError("Dates must look like 2026-11-15 (YYYY-MM-DD).")


def rules_of(session) -> Rules:
    return Rules.from_row(session)


# ------------------------------------------------------------------ effective-dated daily target
def target_schedule(conn, session_id):
    """[(effective_date_iso, full_green_minutes)] ascending. Every change ever made is kept."""
    return [(r["effective_date"], int(r["full_green_minutes"])) for r in conn.execute(
        "SELECT effective_date, full_green_minutes FROM target_schedule WHERE session_id=? ORDER BY effective_date, id",
        (session_id,))]


def target_minutes_on(schedule, base_minutes, d: date) -> int:
    iso, minutes = d.isoformat(), int(base_minutes)
    for eff, mins in schedule:
        if eff <= iso:
            minutes = mins
        else:
            break
    return minutes


def rules_on(session, schedule, d: date) -> Rules:
    """The session rules as they applied on date `d` (only the study target varies by date)."""
    return dataclasses.replace(rules_of(session), full_green_minutes=target_minutes_on(schedule, session["full_green_minutes"], d))


def rules_for_date(conn, session, d: date) -> Rules:
    return rules_on(session, target_schedule(conn, session["id"]), d)


def target_on(conn, session, d: date) -> int:
    return rules_for_date(conn, session, d).full_green_minutes


def set_daily_target(conn, session, minutes: int, effective_date: date, admin_id, today=None, reason=None):
    """
    Change the daily study target FROM `effective_date` onward. History is never re-graded:
    the effective date must be today or later, and earlier days keep the target they had.
    """
    today = today or config.today()
    if not 60 <= int(minutes) <= 1440:
        raise ValidationError("The daily target must be between 1h and 24h.")
    start, end = session_range(session)
    if effective_date < today:
        raise ValidationError("A new target can only start today or later. Earlier days keep the target they had, so history is never recalculated.")
    if effective_date > end:
        raise ValidationError("That date is after the end of the session.")
    effective_date = max(effective_date, start)
    reason = clean_text(reason or "", 300, "Reason")
    with db.transaction(conn):
        sched = target_schedule(conn, session["id"])
        before = target_minutes_on(sched, session["full_green_minutes"], effective_date)
        if before == int(minutes) and not any(e == effective_date.isoformat() for e, _ in sched):
            raise ValidationError("That is already the target on that date; nothing to change.")
        conn.execute("INSERT INTO target_schedule(session_id, effective_date, full_green_minutes, set_by, set_at, reason) VALUES(?,?,?,?,?,?) "
                     "ON CONFLICT(session_id, effective_date) DO UPDATE SET full_green_minutes=excluded.full_green_minutes, "
                     "set_by=excluded.set_by, set_at=excluded.set_at, reason=excluded.reason",
                     (session["id"], effective_date.isoformat(), int(minutes), admin_id, config.now_iso(), reason or None))
        db.audit(conn, admin_id, "target_set", "session", session["id"],
                 {"from_minutes": before, "to_minutes": int(minutes), "effective": effective_date.isoformat(), "reason": reason})
        resync_partial_penalties(conn, session["id"])  # only dates from the effective date on can change
    return before


# ------------------------------------------------------------------ report deadline (due 10:00 IST on the FOLLOWING day)
def report_deadline_time(conn) -> dtime:
    raw = db.get_setting(conn, "report_deadline_time", "10:00")
    try:
        hh, mm = (int(x) for x in str(raw).split(":"))
        return dtime(hh, mm)
    except ValueError:
        return dtime(10, 0)


def report_deadline(conn, report_date: date) -> datetime:
    """The report for `report_date` is accepted strictly BEFORE this moment."""
    return datetime.combine(report_date + timedelta(days=1), report_deadline_time(conn), tzinfo=config.TZ)


def open_report_dates(conn, session, now=None, participant_id=None):
    """
    Dates a participant may still report for right now (newest first): today, and yesterday until the deadline.
    With `participant_id`, also any earlier date whose report an admin explicitly returned for correction.
    """
    now = now or config.now()
    start, end = session_range(session)
    out = []
    for d in (now.date(), now.date() - timedelta(days=1)):
        if start <= d <= end and now < report_deadline(conn, d):
            out.append(d)
    if participant_id is not None:
        for r in conn.execute("SELECT report_date FROM daily_reports WHERE participant_id=? AND session_id=? AND status='correction_requested' "
                              "ORDER BY report_date DESC", (participant_id, session["id"])):
            d = parse_date(r["report_date"])
            if d not in out and start <= d <= end:
                out.append(d)
    return out


def _closed_message(report_date, deadline):
    return (f"Reports for {report_date.strftime('%d %b')} closed on {deadline.strftime('%d %b')} at {deadline.strftime('%H:%M')} IST. "
            "Only a report an admin has returned for correction can still be resubmitted. Ask an admin if this was a mistake.")


SUBMITTED_STATES = ("pending", "approved", "correction_requested", "rejected")  # 'a report exists' (approval is a separate matter)


def session_range(session):
    return parse_date(session["start_date"]), parse_date(session["end_date"])


def total_minutes(report) -> int:
    return int(report["independent_minutes"]) + int(report["school_minutes"])


def _check_in_session(session, d: date, label="Date"):
    start, end = session_range(session)
    if not start <= d <= end:
        raise ValidationError(f"{label} {d.isoformat()} is outside the session ({start} to {end}).")


def _check_identity(participant, actor_id, by_admin):
    """Server-side rule: participants may only act for themselves."""
    if by_admin:
        return
    if participant["telegram_user_id"] is None or participant["telegram_user_id"] != actor_id:
        raise ValidationError("You can only submit your own targets and reports.")
    if not participant["is_active"]:
        raise ValidationError("Your profile is deactivated. Please contact an admin.")


# ------------------------------------------------------------------ validation
def validate_report_fields(data: dict, participant) -> dict:
    def num(key, maximum, label):
        v = data.get(key, 0)
        if isinstance(v, bool) or not isinstance(v, int):
            raise ValidationError(f"{label} must be a whole number.")
        if v < 0:
            raise ValidationError(f"{label} cannot be negative.")
        if v > maximum:
            raise ValidationError(f"{label} cannot be more than {maximum}.")
        return v

    clean = {
        "independent_minutes": num("independent_minutes", scoring.MAX_MINUTES_PER_FIELD, "Independent study time"),
        "school_minutes": num("school_minutes", scoring.MAX_MINUTES_PER_FIELD, "School study time"),
        "exercise_count": num("exercise_count", scoring.MAX_EXERCISE_COUNT, "Exercise count"),
        "physics_q": num("physics_q", scoring.MAX_QUESTIONS, "Physics questions"),
        "chemistry_q": num("chemistry_q", scoring.MAX_QUESTIONS, "Chemistry questions"),
        "biology_q": num("biology_q", scoring.MAX_QUESTIONS, "Biology questions"),
        "exercise_names": clean_text(data.get("exercise_names", ""), 200, "Exercise names"),
        "notes": clean_text(data.get("notes", ""), 500, "Notes"),
    }
    if participant["school_type"] == "dummy" and clean["school_minutes"] > 0:
        raise ValidationError("Dummy-school participants have no school study time (enter 0).")
    if clean["independent_minutes"] + clean["school_minutes"] > 24 * 60:
        raise ValidationError("Total study time cannot exceed 24 hours in one day.")
    if clean["exercise_count"] == 0:
        clean["exercise_names"] = ""
    return clean


def validate_target_fields(data: dict) -> dict:
    def num(key, maximum, label):
        v = data.get(key, 0)
        if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > maximum:
            raise ValidationError(f"{label} must be a whole number between 0 and {maximum}.")
        return v

    return {
        "planned_minutes": num("planned_minutes", 24 * 60, "Planned study time"),
        "planned_physics": num("planned_physics", scoring.MAX_QUESTIONS, "Planned Physics questions"),
        "planned_chemistry": num("planned_chemistry", scoring.MAX_QUESTIONS, "Planned Chemistry questions"),
        "planned_biology": num("planned_biology", scoring.MAX_QUESTIONS, "Planned Biology questions"),
        "planned_exercises": num("planned_exercises", scoring.MAX_EXERCISE_COUNT, "Planned exercises"),
        "notes": clean_text(data.get("notes", ""), 500, "Notes"),
    }


# ------------------------------------------------------------------ daily targets
def target_deadline(session, target_date: date) -> datetime:
    """Targets for day D must be in by `target_deadline` (default 09:00 IST) on day D."""
    hh, mm = (int(x) for x in session["target_deadline"].split(":"))
    return datetime.combine(target_date, dtime(hh, mm), tzinfo=config.TZ)


def get_target(conn, participant_id, session_id, target_date: date):
    return conn.execute(
        "SELECT * FROM daily_targets WHERE participant_id=? AND session_id=? AND target_date=?",
        (participant_id, session_id, target_date.isoformat())).fetchone()


def submit_target(conn, participant, session, target_date: date, data: dict, actor_id, by_admin=False, now=None):
    """Create or edit a target. Every version is kept in target_history."""
    now = now or config.now()
    _check_identity(participant, actor_id, by_admin)
    _check_in_session(session, target_date, "Target date")
    if not ppl.is_member(conn, session["id"], participant["id"]):
        raise ValidationError("You are not enrolled in this session.")
    if target_date < now.date() and not by_admin:
        raise ValidationError("That day is already over - targets can no longer be set for it.")
    late = now > target_deadline(session, target_date)
    if late and not by_admin:
        raise ValidationError(
            f"The deadline for {target_date.isoformat()} targets was {session['target_deadline']} IST, so it is closed.")
    clean = validate_target_fields(data)
    ts = now.isoformat(timespec="seconds")
    with db.transaction(conn):
        existing = get_target(conn, participant["id"], session["id"], target_date)
        if existing:
            version = existing["version"] + 1
            conn.execute(
                """UPDATE daily_targets SET planned_minutes=?, planned_physics=?, planned_chemistry=?,
                   planned_biology=?, planned_exercises=?, notes=?, version=?, updated_at=? WHERE id=?""",
                (clean["planned_minutes"], clean["planned_physics"], clean["planned_chemistry"],
                 clean["planned_biology"], clean["planned_exercises"], clean["notes"], version, ts, existing["id"]))
            tid = existing["id"]
        else:
            version = 1
            cur = conn.execute(
                """INSERT INTO daily_targets(participant_id, session_id, target_date, planned_minutes,
                   planned_physics, planned_chemistry, planned_biology, planned_exercises, notes, version,
                   is_late, submitted_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (participant["id"], session["id"], target_date.isoformat(), clean["planned_minutes"],
                 clean["planned_physics"], clean["planned_chemistry"], clean["planned_biology"],
                 clean["planned_exercises"], clean["notes"], version, 1 if late else 0, ts, ts))
            tid = cur.lastrowid
        conn.execute("INSERT INTO target_history(target_id, version, snapshot, actor_id, created_at) VALUES(?,?,?,?,?)",
                     (tid, version, json.dumps(clean, ensure_ascii=False), actor_id, ts))
        if by_admin:
            db.audit(conn, actor_id, "admin_target", "target", tid, clean)
    return conn.execute("SELECT * FROM daily_targets WHERE id=?", (tid,)).fetchone(), existing is None


# ------------------------------------------------------------------ daily reports
def get_report(conn, participant_id, session_id, report_date: date):
    return conn.execute(
        "SELECT * FROM daily_reports WHERE participant_id=? AND session_id=? AND report_date=?",
        (participant_id, session_id, report_date.isoformat())).fetchone()


def get_report_by_id(conn, report_id):
    return conn.execute("SELECT * FROM daily_reports WHERE id=?", (report_id,)).fetchone()


def _snapshot(row) -> str:
    keys = ("independent_minutes", "school_minutes", "exercise_count", "exercise_names", "physics_q",
            "chemistry_q", "biology_q", "notes", "status")
    return json.dumps({k: row[k] for k in keys}, ensure_ascii=False)


def _history(conn, report_id, action, actor_id, note=None):
    row = get_report_by_id(conn, report_id)
    conn.execute(
        "INSERT INTO report_history(report_id, version, action, snapshot, actor_id, note, created_at) VALUES(?,?,?,?,?,?,?)",
        (report_id, row["version"], action, _snapshot(row), actor_id, note, config.now_iso()))


def provisional_points(report, session):
    """Points this report WOULD earn if approved (shown to the participant as provisional)."""
    return scoring.compute_daily_points(total_minutes(report), report["exercise_count"], report["physics_q"],
                                        report["chemistry_q"], report["biology_q"], rules_of(session))


def submit_report(conn, participant, session, report_date: date, data: dict, actor_id, by_admin=False, today=None, now=None):
    """
    Participant submission (status -> pending) or admin entry (status -> approved).
    One report per participant/session/date; re-submitting replaces the content and
    keeps the old version in report_history.
    """
    now = now or (datetime.combine(today, dtime(0, 0), tzinfo=config.TZ) if today else config.now())
    today = today or now.date()
    _check_identity(participant, actor_id, by_admin)
    _check_in_session(session, report_date, "Report date")
    if report_date > today:
        raise ValidationError("You can't report a future date.")
    if not ppl.is_member(conn, session["id"], participant["id"]) and not by_admin:
        raise ValidationError("You are not enrolled in this session.")
    deadline = report_deadline(conn, report_date)
    late = (not by_admin) and now >= deadline
    if late:  # fast, friendly refusal; re-checked inside the transaction below, where it cannot race
        prior = get_report(conn, participant["id"], session["id"], report_date)
        if not (prior and prior["status"] == "correction_requested"):
            raise ValidationError(_closed_message(report_date, deadline))
    clean = validate_report_fields(data, participant)
    ts = config.now_iso()
    new_status = "approved" if by_admin else "pending"
    with db.transaction(conn):
        existing = get_report(conn, participant["id"], session["id"], report_date)
        # After the deadline ONLY a report that an admin explicitly returned for correction can be resubmitted.
        if late and not (existing and existing["status"] == "correction_requested"):
            raise ValidationError(_closed_message(report_date, deadline))
        returned = dict(by=existing["reviewed_by"], at=existing["reviewed_at"], note=existing["review_note"]) if late else None
        if existing:
            if existing["status"] == "approved" and not by_admin:
                raise ValidationError("This report is already approved. Ask an admin if it needs a correction.")
            conn.execute(
                """UPDATE daily_reports SET independent_minutes=?, school_minutes=?, exercise_count=?, exercise_names=?,
                   physics_q=?, chemistry_q=?, biology_q=?, notes=?, status=?, version=version+1, entered_by_admin=?,
                   updated_at=?, reviewed_by=?, reviewed_at=?, review_note=NULL WHERE id=?""",
                (clean["independent_minutes"], clean["school_minutes"], clean["exercise_count"], clean["exercise_names"],
                 clean["physics_q"], clean["chemistry_q"], clean["biology_q"], clean["notes"], new_status,
                 1 if by_admin else 0, ts, actor_id if by_admin else None, ts if by_admin else None, existing["id"]))
            rid, action = existing["id"], ("admin_entry" if by_admin else "resubmitted")
        else:
            cur = conn.execute(
                """INSERT INTO daily_reports(participant_id, session_id, report_date, independent_minutes, school_minutes,
                   exercise_count, exercise_names, physics_q, chemistry_q, biology_q, notes, status, entered_by_admin,
                   submitted_at, updated_at, reviewed_by, reviewed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (participant["id"], session["id"], report_date.isoformat(), clean["independent_minutes"],
                 clean["school_minutes"], clean["exercise_count"], clean["exercise_names"], clean["physics_q"],
                 clean["chemistry_q"], clean["biology_q"], clean["notes"], new_status, 1 if by_admin else 0, ts, ts,
                 actor_id if by_admin else None, ts if by_admin else None))
            rid, action = cur.lastrowid, ("admin_entry" if by_admin else "submitted")
        _history(conn, rid, action, actor_id, "late resubmission after an admin returned it for correction" if late else None)
        if late:
            db.audit(conn, actor_id, "report_late_resubmit", "report", rid,
                     {"participant": participant["id"], "date": report_date.isoformat(), "deadline": deadline.isoformat(),
                      "resubmitted_at": ts, "returned_by": returned["by"], "returned_at": returned["at"], "return_note": returned["note"]})
        if by_admin:
            db.audit(conn, actor_id, "admin_report", "report", rid, clean)
        sync_partial_penalty(conn, participant["id"], session, report_date)
    return get_report_by_id(conn, rid)


def review_report(conn, report_id, admin_id, decision, note=None):
    """decision: approve | reject | correction. Only a *pending* report can be reviewed (safe to press twice)."""
    target = {"approve": "approved", "reject": "rejected", "correction": "correction_requested"}.get(decision)
    if target is None:
        raise ValueError("bad decision")
    note = clean_text(note, 300, "Note")
    if target != "approved" and not note:
        raise ValidationError("A reason is required when rejecting or requesting a correction.")
    with db.transaction(conn):
        rep = get_report_by_id(conn, report_id)
        if rep is None:
            raise ValidationError("Report not found.")
        if rep["status"] != "pending":
            raise ValidationError(f"This report is already '{rep['status'].replace('_', ' ')}'.")
        ts = config.now_iso()
        conn.execute("UPDATE daily_reports SET status=?, reviewed_by=?, reviewed_at=?, review_note=?, "
                     "version=version+1, updated_at=? WHERE id=?", (target, admin_id, ts, note or None, ts, report_id))
        _history(conn, report_id, target, admin_id, note)
        db.audit(conn, admin_id, f"report_{target}", "report", report_id, {"note": note})
        session = db.get_session(conn, rep["session_id"])
        day = parse_date(rep["report_date"])
        if decision == "approve":
            _undo_rejection_red(conn, rep["participant_id"], session, day, admin_id)
        sync_partial_penalty(conn, rep["participant_id"], session, day)
        if decision == "reject" and not holidays.is_holiday(conn, day):  # rejected => that date is RED with exactly one penalty (never doubled)
            set_day_status(conn, rep["participant_id"], session, day, scoring.RED, admin_id,
                           ("red-penalty: report rejected - " + note)[:300], trigger="report_rejected")
    return get_report_by_id(conn, report_id)


def admin_edit_report(conn, report_id, admin_id, changes: dict, reason):
    """Admin correction. Points are recalculated automatically (they are derived, not stored)."""
    reason = clean_text(reason, 300, "Reason", allow_empty=False)
    with db.transaction(conn):
        rep = get_report_by_id(conn, report_id)
        if rep is None:
            raise ValidationError("Report not found.")
        participant = ppl.get(conn, rep["participant_id"])
        merged = {k: rep[k] for k in ("independent_minutes", "school_minutes", "exercise_count", "exercise_names",
                                      "physics_q", "chemistry_q", "biology_q", "notes")}
        merged.update(changes)
        clean = validate_report_fields(merged, participant)
        ts = config.now_iso()
        conn.execute(
            """UPDATE daily_reports SET independent_minutes=?, school_minutes=?, exercise_count=?, exercise_names=?,
               physics_q=?, chemistry_q=?, biology_q=?, notes=?, version=version+1, updated_at=? WHERE id=?""",
            (clean["independent_minutes"], clean["school_minutes"], clean["exercise_count"], clean["exercise_names"],
             clean["physics_q"], clean["chemistry_q"], clean["biology_q"], clean["notes"], ts, report_id))
        _history(conn, report_id, "admin_edit", admin_id, reason)
        db.audit(conn, admin_id, "report_edit", "report", report_id,
                 {"reason": reason, "before": {k: rep[k] for k in changes if k in rep.keys()}, "after": changes})
        session = db.get_session(conn, rep["session_id"])
        sync_partial_penalty(conn, rep["participant_id"], session, parse_date(rep["report_date"]))
    return get_report_by_id(conn, report_id)


def pending_reports(conn, session_id):
    return conn.execute(
        """SELECT r.*, p.display_name FROM daily_reports r JOIN participants p ON p.id=r.participant_id
           WHERE r.session_id=? AND r.status='pending' ORDER BY r.report_date, r.submitted_at, r.id""",
        (session_id,)).fetchall()


def recent_reports(conn, session_id, limit=200):
    return conn.execute(
        """SELECT r.*, p.display_name FROM daily_reports r JOIN participants p ON p.id=r.participant_id
           WHERE r.session_id=? ORDER BY r.report_date DESC, r.id DESC LIMIT ?""", (session_id, limit)).fetchall()


# ------------------------------------------------------------------ day status overrides
def set_day_status(conn, participant_id, session, status_date: date, status, admin_id, reason, trigger=None):
    if status == scoring.RED and holidays.is_holiday(conn, status_date):
        raise ValidationError(f"{status_date} is a holiday: it cannot be marked as a failed day.")
    if status not in scoring.OVERRIDE_STATUSES:
        raise ValidationError("Unknown status.")
    reason = clean_text(reason, 300, "Reason", allow_empty=False)
    _check_in_session(session, status_date)
    with db.transaction(conn):
        old = conn.execute("SELECT status FROM day_status WHERE participant_id=? AND session_id=? AND status_date=?",
                           (participant_id, session["id"], status_date.isoformat())).fetchone()
        conn.execute(
            """INSERT INTO day_status(participant_id, session_id, status_date, status, set_by, reason, set_at)
               VALUES(?,?,?,?,?,?,?) ON CONFLICT(participant_id, session_id, status_date)
               DO UPDATE SET status=excluded.status, set_by=excluded.set_by, reason=excluded.reason, set_at=excluded.set_at""",
            (participant_id, session["id"], status_date.isoformat(), status, admin_id, reason, config.now_iso()))
        db.audit(conn, admin_id, "day_status_set", "participant", participant_id,
                 {"date": status_date.isoformat(), "from": old["status"] if old else None, "to": status, "reason": reason})
        if status == scoring.RED:  # every RED carries exactly one -5 penalty (idempotent)
            _ensure_red_penalty(conn, participant_id, session, status_date, admin_id, reason, trigger or "manual_red", False)
        elif old and old["status"] == scoring.RED:  # RED corrected to something else: undo its penalty, audited
            _reverse_active_wasted(conn, participant_id, session, status_date, admin_id, f"RED corrected to {status}: {reason}")


def clear_day_status(conn, participant_id, session, status_date: date, admin_id, reason):
    reason = clean_text(reason, 300, "Reason", allow_empty=False)
    with db.transaction(conn):
        old = conn.execute("SELECT status FROM day_status WHERE participant_id=? AND session_id=? AND status_date=?",
                           (participant_id, session["id"], status_date.isoformat())).fetchone()
        conn.execute("DELETE FROM day_status WHERE participant_id=? AND session_id=? AND status_date=?",
                     (participant_id, session["id"], status_date.isoformat()))
        db.audit(conn, admin_id, "day_status_clear", "participant", participant_id,
                 {"date": status_date.isoformat(), "reason": reason})
        if old and old["status"] == scoring.RED:
            _reverse_active_wasted(conn, participant_id, session, status_date, admin_id, f"RED override cleared: {reason}")


# ------------------------------------------------------------------ penalties
def active_penalty(conn, participant_id, session_id, d: date):
    return conn.execute(
        "SELECT * FROM penalties WHERE participant_id=? AND session_id=? AND penalty_date=? AND status='active'",
        (participant_id, session_id, d.isoformat())).fetchone()


def penalty_amount(session, kind) -> int:
    return {"wasted": session["penalty_wasted"], "partial": session["penalty_partial"],
            "health": session["penalty_health"]}[kind]


def apply_penalty(conn, participant_id, session, penalty_date: date, kind, admin_id, reason=None, today=None):
    """
    Admin-confirmed penalty. Rules:
      * only one ACTIVE penalty per participant per day (duplicate-proof, enforced by a unique index)
      * 'health' is refused unless the session's health_penalty_confirmed policy is switched on
      * 'wasted' marks the day RED, 'health' marks the day HEALTH (status stays separate from points)
    """
    today = today or config.today()
    if kind not in PENALTY_KINDS:
        raise ValidationError("Unknown penalty type.")
    _check_in_session(session, penalty_date, "Penalty date")
    if holidays.is_holiday(conn, penalty_date):
        raise ValidationError(f"{penalty_date} is a holiday: no penalties apply to it.")
    if penalty_date > today:
        raise ValidationError("You can't penalise a future date.")
    if kind == "health" and not session["health_penalty_confirmed"]:
        raise ValidationError("The health-day penalty is not enabled: the group has not confirmed it as final policy. "
                              "Record the day as HEALTH (no deduction) instead, or enable the policy in settings.")
    reason = clean_text(reason or {"wasted": "Completely wasted day", "partial": "Partial day below threshold",
                                   "health": "Health-related disruption"}[kind], 300, "Reason", allow_empty=False)
    amount = penalty_amount(session, kind)
    with db.transaction(conn):
        if active_penalty(conn, participant_id, session["id"], penalty_date):
            raise ValidationError("An active penalty already exists for this participant on that date. "
                                  "Reverse it first if it was a mistake.")
        cur = conn.execute(
            """INSERT INTO penalties(participant_id, session_id, penalty_date, kind, amount, reason, admin_id, is_auto, created_at, trigger_action)
               VALUES(?,?,?,?,?,?,?,0,?,'manual_penalty')""",
            (participant_id, session["id"], penalty_date.isoformat(), kind, amount, reason, admin_id, config.now_iso()))
        db.audit(conn, admin_id, "penalty_apply", "penalty", cur.lastrowid,
                 {"participant": participant_id, "date": penalty_date.isoformat(), "kind": kind, "amount": amount})
        if kind in ("wasted", "health"):
            has_override = conn.execute(
                "SELECT 1 FROM day_status WHERE participant_id=? AND session_id=? AND status_date=?",
                (participant_id, session["id"], penalty_date.isoformat())).fetchone()
            if not has_override:
                set_day_status(conn, participant_id, session, penalty_date,
                               scoring.RED if kind == "wasted" else scoring.HEALTH, admin_id, f"{kind} day: {reason}")
    return cur.lastrowid


def reverse_penalty(conn, penalty_id, admin_id, reason):
    reason = clean_text(reason, 300, "Reversal reason", allow_empty=False)
    with db.transaction(conn):
        p = conn.execute("SELECT * FROM penalties WHERE id=?", (penalty_id,)).fetchone()
        if p is None:
            raise ValidationError("Penalty not found.")
        if p["status"] != "active":
            raise ValidationError("That penalty was already reversed.")
        conn.execute("UPDATE penalties SET status='reversed', reversed_by=?, reversed_at=?, reversal_reason=? WHERE id=?",
                     (admin_id, config.now_iso(), reason, penalty_id))
        db.audit(conn, admin_id, "penalty_reverse", "penalty", penalty_id, {"reason": reason})
        if p["kind"] == "wasted":  # the RED mark that this penalty created goes with it (an admin's own status choice stays)
            cleared = conn.execute("DELETE FROM day_status WHERE participant_id=? AND session_id=? AND status_date=? AND status='RED' "
                                   "AND (reason LIKE 'red-penalty:%' OR reason LIKE 'wasted day:%')",
                                   (p["participant_id"], p["session_id"], p["penalty_date"])).rowcount
            if cleared:
                db.audit(conn, admin_id, "day_status_clear", "participant", p["participant_id"],
                         {"date": p["penalty_date"], "reason": f"RED mark removed with penalty #{penalty_id}"})
    return p


def _ensure_red_penalty(conn, participant_id, session, d: date, admin_id, reason, trigger, is_auto):
    """
    THE single place that creates the -5 (session.penalty_wasted) for a RED day. Idempotent: a day can never carry
    two active penalties (also enforced by a unique index). Returns (penalty_id, created).
    """
    cur = active_penalty(conn, participant_id, session["id"], d)
    if cur is not None:
        if cur["kind"] == "wasted":
            return cur["id"], False
        if cur["kind"] == "partial" and cur["is_auto"]:  # RED replaces the automatic partial-day penalty (no stacking)
            conn.execute("UPDATE penalties SET status='reversed', reversed_by=0, reversed_at=?, "
                         "reversal_reason='Automatic: replaced by the RED penalty' WHERE id=?", (config.now_iso(), cur["id"]))
            db.audit(conn, 0, "penalty_auto_reverse", "penalty", cur["id"], {"why": "replaced by RED"})
        else:
            return cur["id"], False  # a health/manual penalty already covers this date
    cur2 = conn.execute(
        """INSERT INTO penalties(participant_id, session_id, penalty_date, kind, amount, reason, admin_id, is_auto, created_at, trigger_action)
           VALUES(?,?,?,'wasted',?,?,?,?,?,?)""",
        (participant_id, session["id"], d.isoformat(), session["penalty_wasted"], reason[:300], admin_id, 1 if is_auto else 0,
         config.now_iso(), trigger))
    db.audit(conn, admin_id, "penalty_red_auto" if is_auto else "penalty_red", "penalty", cur2.lastrowid,
             {"participant": participant_id, "date": d.isoformat(), "amount": session["penalty_wasted"], "trigger": trigger})
    return cur2.lastrowid, True


def _reverse_active_wasted(conn, participant_id, session, d: date, admin_id, reason):
    p = active_penalty(conn, participant_id, session["id"], d)
    if p is not None and p["kind"] == "wasted":
        conn.execute("UPDATE penalties SET status='reversed', reversed_by=?, reversed_at=?, reversal_reason=? WHERE id=?",
                     (admin_id, config.now_iso(), reason[:300], p["id"]))
        db.audit(conn, admin_id, "penalty_reverse", "penalty", p["id"], {"reason": reason[:300], "via": "status_correction"})


def _undo_rejection_red(conn, participant_id, session, d: date, admin_id):
    """A rejected report that is later approved is no longer a failed day: undo the RED mark and its penalty."""
    p = active_penalty(conn, participant_id, session["id"], d)
    if p is not None and p["kind"] == "wasted" and p["trigger_action"] == "report_rejected":
        conn.execute("UPDATE penalties SET status='reversed', reversed_by=?, reversed_at=?, reversal_reason=? WHERE id=?",
                     (admin_id, config.now_iso(), "Report approved after an earlier rejection", p["id"]))
        conn.execute("DELETE FROM day_status WHERE participant_id=? AND session_id=? AND status_date=? AND status='RED' "
                     "AND reason LIKE 'red-penalty:%'", (participant_id, session["id"], d.isoformat()))
        db.audit(conn, admin_id, "penalty_reverse", "penalty", p["id"], {"reason": "approved after rejection"})


def apply_missed_report_red(conn, participant_id, session, d: date) -> bool:
    """
    Deadline passed with no report for `d`: mark RED and deduct the penalty - ONCE. True only if something new was written.
    Skips: a report exists (pending approval counts as submitted), an admin already set a status for the day,
    a penalty already exists, or this job already handled the date (even if an admin later reversed it).
    """
    if holidays.is_holiday(conn, d):
        return False
    with db.transaction(conn):
        if conn.execute("SELECT 1 FROM penalties WHERE participant_id=? AND session_id=? AND penalty_date=? AND trigger_action='deadline_missed' "
                        "AND NOT (status='reversed' AND reversal_reason LIKE 'Date correction:%')",
                        (participant_id, session["id"], d.isoformat())).fetchone():
            return False
        if active_penalty(conn, participant_id, session["id"], d):
            return False
        if conn.execute("SELECT 1 FROM day_status WHERE participant_id=? AND session_id=? AND status_date=?",
                        (participant_id, session["id"], d.isoformat())).fetchone():
            return False
        rep = get_report(conn, participant_id, session["id"], d)
        if rep is not None and rep["status"] in SUBMITTED_STATES:
            return False
        reason = "No report was submitted before the deadline (automatic)"
        _, created = _ensure_red_penalty(conn, participant_id, session, d, 0, reason, "deadline_missed", True)
        if created:
            conn.execute("INSERT INTO day_status(participant_id, session_id, status_date, status, set_by, reason, set_at) VALUES(?,?,?,'RED',0,?,?)",
                         (participant_id, session["id"], d.isoformat(), "red-penalty: " + reason, config.now_iso()))
        return created


def sync_partial_penalty(conn, participant_id, session, d: date):
    """
    Keep the automatic partial-day penalty (-2) consistent with the report on date `d`.
    Called whenever an approved report changes. It never doubles up:
      * eligible + no penalty yet            -> one is created
      * eligible + already penalised (auto)  -> nothing happens (edits don't re-deduct)
      * no longer eligible                   -> the automatic penalty is reversed (by system)
      * an admin manually reversed it before -> it is NOT re-applied
    """
    rules = rules_for_date(conn, session, d)
    rep = get_report(conn, participant_id, session["id"], d)
    eligible = bool(not holidays.is_holiday(conn, d) and rules.apply_partial_penalty and rep and rep["status"] == "approved"
                    and scoring.is_partial(total_minutes(rep), rules))
    current = active_penalty(conn, participant_id, session["id"], d)
    if current and current["kind"] == "partial" and current["is_auto"] and not eligible:
        conn.execute("UPDATE penalties SET status='reversed', reversed_by=0, reversed_at=?, "
                     "reversal_reason='Automatic: report is no longer a partial day' WHERE id=?",
                     (config.now_iso(), current["id"]))
        db.audit(conn, 0, "penalty_auto_reverse", "penalty", current["id"])
    elif eligible and current is None:
        manual = conn.execute(
            """SELECT 1 FROM penalties WHERE participant_id=? AND session_id=? AND penalty_date=? AND kind='partial'
               AND status='reversed' AND reversed_by != 0""", (participant_id, session["id"], d.isoformat())).fetchone()
        if not manual:
            cur = conn.execute(
                """INSERT INTO penalties(participant_id, session_id, penalty_date, kind, amount, reason, admin_id, is_auto, created_at, trigger_action)
                   VALUES(?,?,?,'partial',?,?,0,1,?,'partial_auto')""",
                (participant_id, session["id"], d.isoformat(), session["penalty_partial"],
                 "Partial day below the full-green threshold", config.now_iso()))
            db.audit(conn, 0, "penalty_auto_apply", "penalty", cur.lastrowid, {"date": d.isoformat()})


def list_penalties(conn, session_id, participant_id=None, include_reversed=True):
    sql = ("SELECT pe.*, p.display_name FROM penalties pe JOIN participants p ON p.id=pe.participant_id "
           "WHERE pe.session_id=?")
    args = [session_id]
    if participant_id is not None:
        sql += " AND pe.participant_id=?"
        args.append(participant_id)
    if not include_reversed:
        sql += " AND pe.status='active'"
    return conn.execute(sql + " ORDER BY pe.penalty_date DESC, pe.id DESC", args).fetchall()


# ------------------------------------------------------------------ admin: correct the DATE of a submitted report
DATE_CHANGE_STATES = ("pending", "approved", "correction_requested")  # a rejected report already carries its own RED/-5: not movable


def _enrolled_date(conn, session_id, participant_id):
    r = conn.execute("SELECT enrolled_at FROM session_members WHERE session_id=? AND participant_id=?", (session_id, participant_id)).fetchone()
    try:
        return datetime.fromisoformat(r["enrolled_at"]).date() if r else None
    except (TypeError, ValueError):
        return None


def missed_report_applies(conn, session, participant_id, d: date, now=None) -> bool:
    """Would the deadline job treat a MISSING report for `d` as penalisable right now? (same conditions as deadlines.process_missed_reports)"""
    now = now or config.now()
    start, end = session_range(session)
    from_date = db.get_setting(conn, "autored_from", "")
    if not from_date or d.isoformat() < from_date or not (start <= d <= end) or report_deadline(conn, d) > now:
        return False
    enrolled = _enrolled_date(conn, session["id"], participant_id)
    return not (enrolled and enrolled > d)


def _penalty_would_be_created(conn, session, participant_id, d: date, now) -> bool:
    if holidays.is_holiday(conn, d):
        return False
    if not missed_report_applies(conn, session, participant_id, d, now):
        return False
    if active_penalty(conn, participant_id, session["id"], d):
        return False
    return conn.execute("SELECT 1 FROM day_status WHERE participant_id=? AND session_id=? AND status_date=?", (participant_id, session["id"], d.isoformat())).fetchone() is None


def check_date_change(conn, rep, session, new_date: date, now=None):
    """
    Validate moving report `rep` to `new_date` and describe the consequences (used by the confirmation screen AND by the real change).
    Raises ValidationError when the move is not allowed. A date change can never bypass the deadline rules:
      * a participant-submitted report may only move to a date it could still have been submitted for ON TIME at its original
        submission moment (original timestamp < that date's deadline, and not a date after the day it was submitted);
      * nothing can be moved to a future date, outside the session, or onto a date that already has a report.
    """
    now = now or config.now()
    if rep["status"] not in DATE_CHANGE_STATES:
        raise ValidationError(f"A {rep['status']} report cannot be moved. Only pending, approved or correction-requested reports can.")
    old = parse_date(rep["report_date"])
    if new_date == old:
        raise ValidationError("The new date is the same as the current date.")
    start, end = session_range(session)
    if not (start <= new_date <= end):
        raise ValidationError(f"{new_date} is outside the session ({start} to {end}).")
    if new_date > now.date():
        raise ValidationError("A report cannot be moved to a future date.")
    if conn.execute("SELECT 1 FROM session_finalized WHERE session_id=?", (session["id"],)).fetchone():
        raise ValidationError("This session is finalised: its results and badges are frozen, so reports can no longer be moved.")
    if get_report(conn, rep["participant_id"], session["id"], new_date):
        raise ValidationError(f"The participant already has a report for {new_date}; two reports for one date are not allowed.")
    submitted = datetime.fromisoformat(rep["submitted_at"])
    if not rep["entered_by_admin"]:
        if new_date > submitted.astimezone(config.TZ).date():
            raise ValidationError("A report cannot be moved to a date after the day it was submitted.")
        deadline = report_deadline(conn, new_date)
        if submitted >= deadline:
            raise ValidationError(f"It was submitted on {submitted.astimezone(config.TZ):%d %b %H:%M}, after the {deadline:%d %b %H:%M} IST deadline "
                                  f"for {new_date:%d %b}. Moving it there would bypass the deadline.")
    pid = rep["participant_id"]
    new_pen = active_penalty(conn, pid, session["id"], new_date)
    return {"old": old, "new": new_date, "submitted_at": submitted, "status": rep["status"],
            "old_will_be_penalised": _penalty_would_be_created(conn, session, pid, old, now),
            "new_auto_red_reversed": bool(new_pen and new_pen["kind"] == "wasted" and new_pen["trigger_action"] == "deadline_missed"),
            "new_other_penalty": bool(new_pen and not (new_pen["kind"] == "wasted" and new_pen["trigger_action"] == "deadline_missed"))}


def _reverse_missed_penalty_for_date_change(conn, participant_id, session, d: date, admin_id):
    """A report now exists on `d`: an automatic missed-report RED there was wrong, so undo it (audited)."""
    p = active_penalty(conn, participant_id, session["id"], d)
    if p is None or p["kind"] != "wasted" or p["trigger_action"] != "deadline_missed":
        return False
    conn.execute("UPDATE penalties SET status='reversed', reversed_by=?, reversed_at=?, reversal_reason=? WHERE id=?",
                 (admin_id, config.now_iso(), "Date correction: a report now exists for this date", p["id"]))
    conn.execute("DELETE FROM day_status WHERE participant_id=? AND session_id=? AND status_date=? AND status='RED' AND reason LIKE 'red-penalty:%'",
                 (participant_id, session["id"], d.isoformat()))
    db.audit(conn, admin_id, "penalty_reverse", "penalty", p["id"], {"reason": "date correction", "date": d.isoformat()})
    return True


def change_report_date(conn, report_id, new_date: date, admin_id, reason, now=None):
    """
    Move a submitted report to another date, atomically. The original submission timestamp, content and history are kept;
    the move itself is recorded in report_history, report_date_changes and the audit log. Everything derived (status, points,
    streaks, penalties) follows automatically; the two penalty rules that are STORED facts are fixed here:
      * the old date, now without a report, gets the automatic RED -5 if the deadline job would have given it one;
      * an automatic missed-report RED on the new date is reversed, because a report now exists there.
    """
    now = now or config.now()
    reason = clean_text(reason or "", 300, "Reason")
    if not reason:
        raise ValidationError("A reason is required.")
    with db.transaction(conn):
        rep = get_report_by_id(conn, report_id)
        if rep is None:
            raise ValidationError("Report not found.")
        session = db.get_session(conn, rep["session_id"])
        info = check_date_change(conn, rep, session, new_date, now)
        old, pid = info["old"], rep["participant_id"]
        conn.execute("UPDATE daily_reports SET report_date=?, updated_at=? WHERE id=?", (new_date.isoformat(), config.now_iso(), report_id))
        _history(conn, report_id, "date_changed", admin_id, f"{old} -> {new_date}: {reason}")
        conn.execute("INSERT INTO report_date_changes(report_id, participant_id, session_id, old_date, new_date, admin_id, reason, original_submitted_at, changed_at) "
                     "VALUES(?,?,?,?,?,?,?,?,?)", (report_id, pid, session["id"], old.isoformat(), new_date.isoformat(), admin_id, reason,
                                                     rep["submitted_at"], config.now_iso()))
        db.audit(conn, admin_id, "report_date_changed", "report", report_id,
                 {"participant": pid, "old_date": old.isoformat(), "new_date": new_date.isoformat(), "reason": reason, "original_submitted_at": rep["submitted_at"]})
        reversed_new = _reverse_missed_penalty_for_date_change(conn, pid, session, new_date, admin_id)
        sync_partial_penalty(conn, pid, session, old)
        sync_partial_penalty(conn, pid, session, new_date)
        penalised = missed_report_applies(conn, session, pid, old, now) and apply_missed_report_red(conn, pid, session, old)
    return {**info, "old_penalised": penalised, "new_auto_red_reversed": reversed_new}


# ------------------------------------------------------------------ statistics
@dataclass
class DayRecord:
    day: date
    status: str
    source: str                     # 'override' | 'report' | 'none'
    report_status: str = None
    minutes: int = 0                # VERIFIED minutes only (approved reports)
    points: scoring.DailyPoints = None
    penalty: int = 0
    future: bool = False
    report_id: int = None
    target_minutes: int = None      # the daily target that applied on this date
    open: bool = False              # still inside the report deadline with no decision yet
    frozen: bool = False            # a Streak Freeze protected the streak on this (missed) day; its status/penalty are unchanged


@dataclass
class Summary:
    participant_id: int
    name: str
    school_type: str
    active: bool
    days: dict = field(default_factory=dict)
    verified_minutes: int = 0
    gross_points: int = 0
    penalty_total: int = 0
    current_streak: int = 0
    longest_streak: int = 0
    success_days: int = 0
    partial_days: int = 0
    unsuccessful_days: int = 0
    health_days: int = 0
    pending_reports: int = 0
    correction_requests: int = 0
    missing_reports: int = 0
    approved_reports: int = 0
    avg_minutes: float = 0.0
    physics_total: int = 0
    chemistry_total: int = 0
    biology_total: int = 0
    physics_days: int = 0
    chemistry_days: int = 0
    biology_days: int = 0
    exercise_total: int = 0
    exercise_days: int = 0
    exercise_points_total: int = 0
    study_points_total: int = 0
    subject_points_total: int = 0
    bonus_points: int = 0               # session-milestone bonus points (stored awards)
    adjustment_total: int = 0           # admin custom point adjustments (active ones only); separate from penalties and automatic scoring
    freeze_stock: int = 0               # Streak Freezes available now
    freezes_earned: tuple = ()          # dates on which a freeze was earned
    freezes_used: tuple = ()            # dates a freeze protected
    streak_reached: dict = field(default_factory=dict)  # streak length -> first date reached

    @property
    def net_points(self) -> int:
        return self.gross_points + self.bonus_points + self.adjustment_total - self.penalty_total


def build_summaries(conn, session, today=None, only_active=True):
    """Compute every statistic from the database for one session (single source of truth)."""
    today = today or config.today()
    start, end = session_range(session)
    sid = session["id"]
    sched = target_schedule(conn, sid)  # each calendar day is graded against the target that applied to THAT day
    rules_by_day = {d: rules_on(session, sched, d) for d in scoring.daterange(start, end)}
    members = ppl.list_members(conn, sid, only_active=only_active)

    reports, overrides, penalties = {}, {}, {}
    for r in conn.execute("SELECT * FROM daily_reports WHERE session_id=?", (sid,)):
        reports[(r["participant_id"], r["report_date"])] = r
    for o in conn.execute("SELECT * FROM day_status WHERE session_id=?", (sid,)):
        overrides[(o["participant_id"], o["status_date"])] = o["status"]
    for p in conn.execute("SELECT participant_id, penalty_date, SUM(amount) AS amt FROM penalties "
                          "WHERE session_id=? AND status='active' GROUP BY participant_id, penalty_date", (sid,)):
        penalties[(p["participant_id"], p["penalty_date"])] = p["amt"]
    pen_total = {}
    for (pid, _), amt in penalties.items():
        pen_total[pid] = pen_total.get(pid, 0) + amt
    bonus = {r["participant_id"]: r["pts"] for r in conn.execute(
        "SELECT participant_id, SUM(points) AS pts FROM milestone_awards WHERE session_id=? AND scope='session' GROUP BY participant_id", (sid,))}
    try:
        freeze_every = max(0, int(db.get_setting(conn, "freeze_every", "7")))
    except ValueError:
        freeze_every = 7
    adjust = {r["participant_id"]: r["t"] for r in conn.execute(
        "SELECT participant_id, SUM(amount) AS t FROM point_adjustments WHERE session_id=? AND status='active' GROUP BY participant_id", (sid,))}
    try:
        freeze_from = date.fromisoformat(db.get_setting(conn, "freeze_from", ""))
    except ValueError:
        freeze_from = None
    hols = holidays.all_holidays(conn)
    now_ = config.now()
    open_days = set()  # yesterday is still open for reporting until the deadline: it neither breaks nor counts yet
    if today == now_.date() and start <= today - timedelta(days=1) and now_ < report_deadline(conn, today - timedelta(days=1)):
        open_days.add(today - timedelta(days=1))

    out = []
    last = min(end, today)
    for m in members:
        pid = m["id"]
        s = Summary(pid, m["display_name"], m["school_type"], bool(m["is_active"] and m["member_active"]))
        statuses = {}
        countable = 0
        for d in scoring.daterange(start, end):
            key = (pid, d.isoformat())
            rep = reports.get(key)
            override = overrides.get(key)
            future = d > today
            approved = rep is not None and rep["status"] == "approved"
            minutes = total_minutes(rep) if approved else 0
            rules = rules_by_day[d]
            st = scoring.day_status(rep["status"] if rep else None, minutes, rules, override)
            if future:
                st = override or scoring.EMPTY
            source = "override" if override else ("report" if rep else "none")
            if d in hols:  # global: wins over any report or override; approved points below are still earned
                st, source = scoring.HOLIDAY, "holiday"
            pts = None
            if approved and not future:
                pts = scoring.compute_daily_points(minutes, rep["exercise_count"], rep["physics_q"],
                                                   rep["chemistry_q"], rep["biology_q"], rules)
            rec = DayRecord(d, st, source, rep["status"] if rep else None, minutes, pts,
                            penalties.get(key, 0), future, rep["id"] if rep else None, rules.full_green_minutes)
            s.days[d] = rec
            statuses[d] = st
            if future:
                continue
            if approved:
                s.approved_reports += 1
                s.verified_minutes += minutes
                s.gross_points += pts.gross
                s.study_points_total += pts.study_points
                s.exercise_points_total += pts.exercise_points
                s.subject_points_total += pts.subject_points
                s.physics_total += rep["physics_q"]
                s.chemistry_total += rep["chemistry_q"]
                s.biology_total += rep["biology_q"]
                s.physics_days += int(pts.subjects_met[0])
                s.chemistry_days += int(pts.subjects_met[1])
                s.biology_days += int(pts.subjects_met[2])
                s.exercise_total += rep["exercise_count"]
                s.exercise_days += int(rep["exercise_count"] > 0)
            if rep is not None and rep["status"] == "pending":
                s.pending_reports += 1
            if rep is not None and rep["status"] == "correction_requested":
                s.correction_requests += 1
            if st == scoring.GREEN:
                s.success_days += 1
            elif st == scoring.HALF:
                s.partial_days += 1
            elif st == scoring.RED:
                s.unsuccessful_days += 1
            elif st == scoring.HEALTH:
                s.health_days += 1
            elif st == scoring.EMPTY and d < today:
                s.missing_reports += 1
            if approved or (d < today and st != scoring.HOLIDAY):
                countable += 1
        s.penalty_total = pen_total.get(pid, 0)
        s.avg_minutes = (s.verified_minutes / countable) if countable else 0.0
        sim = scoring.simulate_streaks(statuses, start, end, today, freeze_every, open_days, freeze_from)
        s.current_streak, s.longest_streak = sim.current, sim.longest
        s.freeze_stock, s.freezes_earned, s.freezes_used, s.streak_reached = sim.stock, sim.earned, sim.frozen, sim.reached
        for od in open_days:
            if od in s.days:
                s.days[od].open = True
        for fd in sim.frozen:
            s.days[fd].frozen = True
        s.bonus_points = bonus.get(pid, 0)
        s.adjustment_total = adjust.get(pid, 0)
        out.append(s)
    return out


def get_summary(conn, session, participant_id, today=None):
    for s in build_summaries(conn, session, today, only_active=False):
        if s.participant_id == participant_id:
            return s
    return None


# ------------------------------------------------------------------ lifetime streak (across sessions)
@dataclass
class Lifetime:
    current: int = 0
    longest: int = 0
    reached: dict = field(default_factory=dict)  # streak length -> first date reached
    uncovered_days: int = 0                      # days between/after sessions with no attendance record (they break the chain)
    runs: list = field(default_factory=list)     # [(session_id, session_number, that session's own streak_reached)], oldest first


def lifetime_streaks(conn, today=None, known=None, participant_ids=None) -> dict:
    """
    {participant_id: Lifetime}, derived from the recorded days of every session the participant belongs to. Writes nothing.
    Each day is judged by its own session's rules (targets, overrides, freezes) through build_summaries; session streaks are
    not changed. `known` = {session_id: summaries already built for `today`}, to avoid building a session twice.
    """
    today = today or config.today()
    now = config.now()
    open_days = set()
    if today == now.date() and now < report_deadline(conn, today - timedelta(days=1)):
        open_days.add(today - timedelta(days=1))
    hols = frozenset(holidays.all_holidays(conn))
    kinds, out = {}, {}
    for s in conn.execute("SELECT * FROM sessions ORDER BY start_date, id").fetchall():
        if parse_date(s["start_date"]) > today:
            continue
        summaries = (known or {}).get(s["id"])
        if summaries is None:
            summaries = build_summaries(conn, s, today, only_active=False)
        for m in summaries:
            pid = m.participant_id
            if participant_ids is not None and pid not in participant_ids:
                continue
            days = kinds.setdefault(pid, {})
            for d, rec in m.days.items():
                if d <= today:
                    kind = scoring.chain_kind(rec.status, d, today, open_days, rec.frozen)
                    days[d] = max(kind, days.get(d, kind))
            out.setdefault(pid, Lifetime()).runs.append((s["id"], s["session_number"], m.streak_reached or {}))
    for pid, life in out.items():
        life.current, life.longest, life.reached, life.uncovered_days = scoring.chain_streak(kinds[pid], today, hols)
    return out


# ------------------------------------------------------------------ labels
def session_title(session) -> str:
    return f"{session['name']} · Session {int(session['session_number']):02d}"


def date_range_label(session) -> str:
    s, e = session_range(session)
    return f"{s.strftime('%d %b %Y')} – {e.strftime('%d %b %Y')}".upper()


def resync_partial_penalties(conn, session_id):
    """After a rule change (threshold, tolerance, partial-penalty switch) bring every automatic
    partial-day penalty back in line with the new rules. Safe to run repeatedly."""
    session = db.get_session(conn, session_id)
    rows = conn.execute("SELECT DISTINCT participant_id, report_date FROM daily_reports WHERE session_id=?", (session_id,)).fetchall()
    rows += conn.execute("SELECT participant_id, penalty_date AS report_date FROM penalties WHERE session_id=? "
                         "AND status='active' AND kind='partial' AND is_auto=1", (session_id,)).fetchall()
    with db.transaction(conn):
        for r in {(x["participant_id"], x["report_date"]) for x in rows}:
            sync_partial_penalty(conn, r[0], session, parse_date(r[1]))
