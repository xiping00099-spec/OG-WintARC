"""
holidays.py - admin-declared GLOBAL holidays.

A holiday is one calendar date that applies to every participant and every session. It is stored as one row in
`bot_settings` (key `holiday:YYYY-MM-DD`, value = reason), so there is no schema migration and backups carry it.

On a holiday: the day shows GREY, it neither counts towards nor breaks a streak, and it carries no penalty.
Reports can still be submitted and approved, and approved reports earn points as usual.
"""
from datetime import date

import config
import database as db
from utils import ValidationError, clean_text

PREFIX = "holiday:"
REVERSAL = "Holiday declared"  # penalties reversed by a declaration start with this, so removing it can restore them


def all_holidays(conn) -> dict:
    """{date: reason}"""
    out = {}
    for r in conn.execute("SELECT key, value FROM bot_settings WHERE key LIKE 'holiday:%'"):
        try:
            out[date.fromisoformat(r["key"][len(PREFIX):])] = r["value"]
        except ValueError:
            continue
    return out


def is_holiday(conn, d: date) -> bool:
    return db.get_setting(conn, PREFIX + d.isoformat()) is not None


def _refuse_if_finalised(conn, d: date):
    row = conn.execute("SELECT 1 FROM sessions s JOIN session_finalized f ON f.session_id=s.id "
                       "WHERE s.start_date<=? AND s.end_date>=?", (d.isoformat(), d.isoformat())).fetchone()
    if row:
        raise ValidationError(f"{d} belongs to a finalised session. Its results are frozen, so its holidays cannot change.")


def declare(conn, d: date, admin_id, reason="Holiday") -> int:
    """Declare `d` a holiday and reverse every active penalty on it. Returns the number of penalties reversed."""
    reason = clean_text(reason or "Holiday", 200, "Reason") or "Holiday"
    with db.transaction(conn):
        _refuse_if_finalised(conn, d)
        if is_holiday(conn, d):
            raise ValidationError(f"{d} is already a holiday.")
        db.set_setting(conn, PREFIX + d.isoformat(), reason)
        rows = conn.execute("SELECT id, kind, is_auto FROM penalties WHERE penalty_date=? AND status='active'", (d.isoformat(),)).fetchall()
        for p in rows:
            # reversed_by=0 on automatic partial penalties: they may be recreated if the holiday is removed
            by = 0 if (p["kind"] == "partial" and p["is_auto"]) else admin_id
            conn.execute("UPDATE penalties SET status='reversed', reversed_by=?, reversed_at=?, reversal_reason=? WHERE id=?",
                         (by, config.now_iso(), f"{REVERSAL}: {reason}"[:300], p["id"]))
            db.audit(conn, admin_id, "penalty_reverse", "penalty", p["id"], {"reason": REVERSAL, "date": d.isoformat()})
        db.audit(conn, admin_id, "holiday_declare", "holiday", d.isoformat(), {"reason": reason, "penalties_reversed": len(rows)})
    return len(rows)


def remove(conn, d: date, admin_id) -> int:
    """
    Undo a declaration. Penalties it reversed come back if they are still justified by the report on that date.
    Nothing NEW is invented for days that were never penalised. Returns the number of penalties restored.
    """
    import reports  # reports imports this module
    restored = 0
    with db.transaction(conn):
        _refuse_if_finalised(conn, d)
        if not is_holiday(conn, d):
            raise ValidationError(f"{d} is not a holiday.")
        conn.execute("DELETE FROM bot_settings WHERE key=?", (PREFIX + d.isoformat(),))
        rows = conn.execute("SELECT * FROM penalties WHERE penalty_date=? AND status='reversed' AND reversal_reason LIKE ? ORDER BY id DESC",
                            (d.isoformat(), REVERSAL + "%")).fetchall()
        for p in rows:
            if p["kind"] == "partial" and p["is_auto"]:
                continue  # recalculated below from the current report
            pid, sid = p["participant_id"], p["session_id"]
            rep = reports.get_report(conn, pid, sid, d)
            status = rep["status"] if rep else None
            stale = ((p["trigger_action"] == "deadline_missed" and status in reports.SUBMITTED_STATES)
                     or (p["trigger_action"] == "report_rejected" and status != "rejected"))
            if stale:  # the RED mark that came with it must not reappear either
                conn.execute("DELETE FROM day_status WHERE participant_id=? AND session_id=? AND status_date=? AND status='RED' "
                             "AND (reason LIKE 'red-penalty:%' OR reason LIKE 'wasted day:%')", (pid, sid, d.isoformat()))
            elif not reports.active_penalty(conn, pid, sid, d):
                conn.execute("UPDATE penalties SET status='active', reversed_by=NULL, reversed_at=NULL, reversal_reason=NULL WHERE id=?", (p["id"],))
                db.audit(conn, admin_id, "penalty_restore", "penalty", p["id"], {"why": "holiday removed"})
                restored += 1
        for r in conn.execute("SELECT participant_id, session_id FROM daily_reports WHERE report_date=?", (d.isoformat(),)).fetchall():
            reports.sync_partial_penalty(conn, r["participant_id"], db.get_session(conn, r["session_id"]), d)
        db.audit(conn, admin_id, "holiday_remove", "holiday", d.isoformat(), {"penalties_restored": restored})
    return restored
