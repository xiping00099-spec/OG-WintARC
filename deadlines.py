"""
deadlines.py - report-deadline processing (pure database logic, no Telegram).

Rule: the report for day D is accepted until 10:00 IST on day D+1 (setting `report_deadline_time`).
At that moment a participant who is enrolled and has NO report for D gets RED + the wasted-day penalty, once.
A report that exists but is still pending approval counts as submitted.

Restart-safe: progress is stored in the database (`autored_done:<session id>` = last date fully processed) and every
step is idempotent (see reports.apply_missed_report_red), so a missed run, a restart or a second run cannot duplicate anything.
"""
import logging
from datetime import date, datetime, timedelta

import config
import database as db
import participants as ppl
import reports
import holidays
import scoring

log = logging.getLogger("winter_arc")


def _date_setting(conn, key):
    raw = db.get_setting(conn, key, None)
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def _enrolled_dates(conn, session_id, fallback: date):
    out = {}
    for r in conn.execute("SELECT participant_id, enrolled_at FROM session_members WHERE session_id=?", (session_id,)):
        try:
            out[r["participant_id"]] = datetime.fromisoformat(r["enrolled_at"]).date()
        except (TypeError, ValueError):
            out[r["participant_id"]] = fallback
    return out


def process_missed_reports(conn, session, now=None):
    """Penalise every missed report whose deadline has passed. Returns [{participant_id, name, date, telegram_user_id}] of NEW penalties."""
    now = now or config.now()
    sid = session["id"]
    start, end = reports.session_range(session)
    from_date = _date_setting(conn, "autored_from")
    if from_date is None:
        return []
    done = _date_setting(conn, f"autored_done:{sid}")
    d = max(start, from_date, (done + timedelta(days=1)) if done else start)
    last = min(end, now.date() - timedelta(days=1))
    newly = []
    if d > last:
        return newly
    members = ppl.list_members(conn, sid, only_active=True)
    enrolled = _enrolled_dates(conn, sid, start)
    while d <= last:
        if reports.report_deadline(conn, d) > now:  # that day's deadline has not passed yet
            break
        for m in members:
            if enrolled.get(m["id"], start) > d:  # not yet enrolled on that date: never penalised for it
                continue
            if reports.apply_missed_report_red(conn, m["id"], session, d):
                newly.append({"participant_id": m["id"], "name": m["display_name"], "date": d, "telegram_user_id": m["telegram_user_id"]})
        db.set_setting(conn, f"autored_done:{sid}", d.isoformat())
        d += timedelta(days=1)
    if newly:
        log.info("Automatic RED applied to %d participant-day(s)", len(newly))
    return newly


def reminder_targets(conn, session, now=None):
    """Participants still missing yesterday's report (nothing at all submitted) while the deadline is still ahead."""
    now = now or config.now()
    start, end = reports.session_range(session)
    d = now.date() - timedelta(days=1)
    from_date = _date_setting(conn, "autored_from")
    if from_date is None or not (start <= d <= end) or d < from_date or now >= reports.report_deadline(conn, d):
        return d, []
    if holidays.is_holiday(conn, d):
        return d, []
    enrolled = _enrolled_dates(conn, session["id"], start)
    out = []
    for m in ppl.list_members(conn, session["id"], only_active=True):
        if not m["telegram_user_id"] or enrolled.get(m["id"], start) > d:
            continue
        rep = reports.get_report(conn, m["id"], session["id"], d)
        if rep is not None and rep["status"] in reports.SUBMITTED_STATES:
            continue
        if conn.execute("SELECT 1 FROM day_status WHERE participant_id=? AND session_id=? AND status_date=?", (m["id"], session["id"], d.isoformat())).fetchone():
            continue
        out.append(m)
    return d, out
