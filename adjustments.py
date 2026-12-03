"""
adjustments.py - admin custom points (award or deduct any amount) with a permanent, audited history.

Kept completely separate from automatic scoring and from the `penalties` table: an adjustment is a deliberate admin decision,
stored once, never rewritten. Reversal does not delete anything: the row is marked reversed (who, when, why) and stops counting.
Valid (active) adjustments are included in the participant's net points everywhere (leaderboards, ranks, exports, charts).
"""
from datetime import date

import config
import database as db
import participants as ppl
import reports
from utils import ValidationError, clean_text

MIN_REASON = 3


def max_amount(conn) -> int:
    try:
        return max(1, int(db.get_setting(conn, "adjust_max", "500")))
    except ValueError:
        return 500


def validate(conn, session, participant_id, amount, reason):
    """Returns (amount:int, reason:str); raises ValidationError. Used by the confirmation screen and by the real write."""
    if isinstance(amount, bool) or not isinstance(amount, int):
        raise ValidationError("The amount must be a whole number such as 5 or -3.")
    if amount == 0:
        raise ValidationError("The amount cannot be zero.")
    limit = max_amount(conn)
    if abs(amount) > limit:
        raise ValidationError(f"The amount must be between -{limit} and +{limit} (the limit can be changed in settings: adjust_max).")
    reason = clean_text(reason or "", 300, "Reason")
    if len(reason) < MIN_REASON:
        raise ValidationError("A reason is required (at least a few words).")
    if not ppl.is_member(conn, session["id"], participant_id):
        raise ValidationError("That participant is not enrolled in this session.")
    if conn.execute("SELECT 1 FROM session_finalized WHERE session_id=?", (session["id"],)).fetchone():
        raise ValidationError("This session is finalised: its results and badges are frozen, so points can no longer be adjusted.")
    return amount, reason


def add_adjustment(conn, session, participant_id, amount, reason, admin_id, effective_date: date = None):
    amount, reason = validate(conn, session, participant_id, amount, reason)
    start, end = reports.session_range(session)
    day = min(max(effective_date or config.today(), start), end)  # keeps day-by-day / weekly boards inside the session
    with db.transaction(conn):
        cur = conn.execute(
            "INSERT INTO point_adjustments(participant_id, session_id, amount, reason, admin_id, effective_date, created_at) VALUES(?,?,?,?,?,?,?)",
            (participant_id, session["id"], amount, reason, admin_id, day.isoformat(), config.now_iso()))
        db.audit(conn, admin_id, "points_adjusted", "participant", participant_id,
                 {"adjustment": cur.lastrowid, "amount": amount, "reason": reason, "session": session["id"], "effective_date": day.isoformat()})
    return get(conn, cur.lastrowid)


def get(conn, adjustment_id):
    return conn.execute("SELECT * FROM point_adjustments WHERE id=?", (adjustment_id,)).fetchone()


def reverse_adjustment(conn, adjustment_id, admin_id, reason):
    reason = clean_text(reason or "", 300, "Reason")
    if len(reason) < MIN_REASON:
        raise ValidationError("A reason is required to reverse an adjustment.")
    with db.transaction(conn):
        a = get(conn, adjustment_id)
        if a is None:
            raise ValidationError("Adjustment not found.")
        if a["status"] != "active":
            raise ValidationError("That adjustment was already reversed.")
        if conn.execute("SELECT 1 FROM session_finalized WHERE session_id=?", (a["session_id"],)).fetchone():
            raise ValidationError("That session is finalised: its results are frozen, so the adjustment can no longer be reversed.")
        conn.execute("UPDATE point_adjustments SET status='reversed', reversed_by=?, reversed_at=?, reversal_reason=? WHERE id=? AND status='active'",
                     (admin_id, config.now_iso(), reason, adjustment_id))
        db.audit(conn, admin_id, "points_adjustment_reversed", "participant", a["participant_id"],
                 {"adjustment": adjustment_id, "amount": a["amount"], "reason": reason})
    return get(conn, adjustment_id)


def list_adjustments(conn, session_id=None, participant_id=None, limit=50):
    sql = ("SELECT a.*, p.display_name FROM point_adjustments a JOIN participants p ON p.id=a.participant_id WHERE 1=1")
    args = []
    if session_id is not None:
        sql += " AND a.session_id=?"
        args.append(session_id)
    if participant_id is not None:
        sql += " AND a.participant_id=?"
        args.append(participant_id)
    return conn.execute(sql + " ORDER BY a.id DESC LIMIT ?", args + [limit]).fetchall()


def totals(conn, session_id):
    """{participant_id: total of ACTIVE adjustments} for one session."""
    return {r["participant_id"]: r["t"] for r in conn.execute(
        "SELECT participant_id, SUM(amount) AS t FROM point_adjustments WHERE session_id=? AND status='active' GROUP BY participant_id", (session_id,))}
