"""
announcements.py - automatic group announcements: daily Top 5, weekly Top 5, session report and achievements.

Design rules (each one is covered by tests/test_phase3_announcements.py):
* OFF until an admin turns it on AND chooses the group (`/announce here` + `/announce on`). Nothing is ever announced for days before
  `announce_from` (the upgrade day), so switching it on never floods the group with old results.
* One row per (kind, session, period) in the `announcements` table - the UNIQUE key makes planning idempotent: a restart, a second
  process or a repeated tick can never create a second announcement for the same day/week/session.
* The numbers are frozen into the row (`payload`) when it is planned, so a retry hours later posts exactly the same standings.
* Delivery is AT-LEAST-ONCE: the attempt is recorded BEFORE sending and retried with backoff (5 min, 15 min, 1 h, 3 h, 6 h). A crash
  between "sent" and "recorded" can in the worst case post it twice; it can never lose it silently. After 6 failures it is marked
  `failed`, admins are told once, and `/announce retry` puts it back in the queue.
* After downtime only the LATEST due day/week is announced; the older ones are stored as `skipped` (visible, never spammed).
* A day is announced only after its report deadline (10:00 next day by default) AND the configured announcement time (10:15), so
  approvals made before the deadline are included. Admins can regenerate one with `/announce redo`.
"""
import io
import json
import logging
from datetime import date, datetime, time as dtime, timedelta

import achievements
import announce_images
import config
import database as db
import rankhistory as rh
import reports
import scoring
import tg
from utils import esc

log = logging.getLogger("winter_arc")

KINDS = ("daily_top5", "weekly_top5", "session_report", "achievements")
BACKOFF_MINUTES = (5, 15, 60, 180, 360)
MAX_ATTEMPTS = len(BACKOFF_MINUTES) + 1
MAX_CATCHUP_ROWS = 14


# ------------------------------------------------------------------ settings
def _flag(conn, key, default="1") -> bool:
    return db.get_setting(conn, key, default) == "1"


def enabled(conn) -> bool:
    return _flag(conn, "announce_enabled", "0")


def chat_id(conn):
    raw = db.get_setting(conn, "announce_chat_id", "")
    try:
        return int(raw) if raw else None
    except ValueError:
        return None


def announce_from(conn) -> date:
    try:
        return date.fromisoformat(db.get_setting(conn, "announce_from", ""))
    except ValueError:
        return config.today()


def _hhmm(conn, key, default) -> dtime:
    raw = db.get_setting(conn, key, default)
    try:
        hh, mm = (int(x) for x in raw.split(":"))
        return dtime(hh, mm)
    except (ValueError, AttributeError):
        hh, mm = (int(x) for x in default.split(":"))
        return dtime(hh, mm)


def _at(d: date, t: dtime) -> datetime:
    return datetime.combine(d, t, tzinfo=config.TZ)


def set_enabled(conn, on: bool, admin_id):
    with db.transaction(conn):
        db.set_setting(conn, "announce_enabled", "1" if on else "0")
        db.audit(conn, admin_id, "announce_on" if on else "announce_off", "settings", "announce_enabled")


def set_chat(conn, chat, admin_id):
    with db.transaction(conn):
        db.set_setting(conn, "announce_chat_id", str(int(chat)))
        db.audit(conn, admin_id, "announce_chat", "settings", "announce_chat_id", {"chat_id": int(chat)})


# ------------------------------------------------------------------ small helpers
def _day_label(d: date) -> str:
    return f"{d.strftime('%a')} {d.day} {d.strftime('%b')}"


def _session_line(session) -> str:
    return f"SESSION {int(session['session_number']):02d}"


def _sub(session, d: date) -> str:
    start, end = reports.session_range(session)
    return f"{session['group_name']} · Day {(d - start).days + 1} of {(end - start).days + 1}"


def _signed(v: int) -> str:
    return f"+{v}" if v > 0 else str(v)


def _exists(conn, kind, session_id, period) -> bool:
    return conn.execute("SELECT 1 FROM announcements WHERE kind=? AND session_id=? AND period_key=?", (kind, session_id, period)).fetchone() is not None


def _insert(conn, kind, session_id, period, title, caption, payload, now, status="pending", error=None) -> bool:
    cur = conn.execute(
        "INSERT OR IGNORE INTO announcements(kind, session_id, period_key, title, caption, payload, status, last_error, next_try_at, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (kind, session_id, period, title, caption, json.dumps(payload, ensure_ascii=False), status, error,
         now.isoformat(timespec="seconds"), now.isoformat(timespec="seconds")))
    return cur.rowcount == 1


# ------------------------------------------------------------------ building the content
def _row(rank, pid, name, value, sub, move, rank_name, streak=None):
    return {"rank": rank, "pid": pid, "name": name, "value": value, "sub": sub, "move": move, "rank_name": rank_name, "streak": streak}


def build_daily(conn, session, d: date, now=None):
    """(title, caption, payload) for the standings at the end of day `d`."""
    now = now or config.now()
    today = now.date()
    summaries = reports.build_summaries(conn, session, today)
    by_pid = {s.participant_id: s for s in summaries}
    h = rh.build(conn, session, summaries, upto=d)
    ranks = achievements.list_ranks(conn)
    now_rank, prev_rank = rh.rank_map(h, d), rh.rank_map(h, d - timedelta(days=1))
    first_day = h.index(d - timedelta(days=1)) < 0
    rows = []
    for rank, pid in rh.ranking(h, d)[:5]:
        gain = h.daily[pid].get(d, 0)
        net = h.net_on(pid, d)
        rows.append(_row(rank, pid, h.names[pid], net, f"{_signed(gain)} on the day", 0 if first_day else prev_rank[pid] - now_rank[pid],
                         achievements.rank_for(ranks, net)["name"], by_pid[pid].current_streak if d == today - timedelta(days=1) else None))
    pending = conn.execute("SELECT COUNT(*) FROM daily_reports WHERE session_id=? AND report_date=? AND status='pending'",
                           (session["id"], d.isoformat())).fetchone()[0]
    note = ("Net points = approved reports, bonuses and adjustments minus penalties."
            + (f" {pending} report(s) for this day were still awaiting approval." if pending else ""))
    payload = {"kind": "daily_top5", "heading": _day_label(d), "subheading": _sub(session, d), "session_line": _session_line(session),
               "rows": rows, "note": note, "period": d.isoformat()}
    lines = [f"{('🥇', '🥈', '🥉')[r['rank'] - 1] if r['rank'] <= 3 else str(r['rank']) + '.'} {esc(r['name'])} — <b>{r['value']}</b> ({_signed(int(r['sub'].split()[0]))})"
             for r in rows]
    caption = f"🏆 <b>Daily Top 5 — {_day_label(d)}</b>\n{esc(reports.session_title(session))}\n\n" + ("\n".join(lines) or "No ranked participants yet.")
    if pending:
        caption += f"\n\n⏳ {pending} report(s) for this day were still awaiting approval."
    return f"Daily Top 5 · {_day_label(d)}", caption, payload


def build_weekly(conn, session, week_end: date, now=None):
    """(title, caption, payload) ranking the points EARNED during the ISO week ending on `week_end` (a Sunday)."""
    now = now or config.now()
    mon, sun = rh.week_bounds(week_end)
    summaries = reports.build_summaries(conn, session, now.date())
    by_pid = {s.participant_id: s for s in summaries}
    h = rh.build(conn, session, summaries, upto=sun)
    ranks = achievements.list_ranks(conn)
    start, _ = reports.session_range(session)
    before = rh.rank_map(h, mon - timedelta(days=1))
    first_week = h.index(mon - timedelta(days=1)) < 0
    scored = []
    for pid in h.names:
        gain = h.gain(pid, max(mon, start), sun)
        scored.append((-gain, -h.minutes_between(pid, max(mon, start), sun), -h.net_on(pid, sun), h.names[pid].casefold(), pid, gain))
    scored.sort()
    now_total = rh.rank_map(h, sun)
    rows, last, last_rank = [], None, 0
    for pos, (_, _, _, _, pid, gain) in enumerate(scored[:5], 1):
        last_rank = last_rank if gain == last else pos
        last = gain
        rows.append(_row(last_rank, pid, h.names[pid], gain, f"{h.net_on(pid, sun)} total", 0 if first_week else before[pid] - now_total[pid],
                         achievements.rank_for(ranks, h.net_on(pid, sun))["name"], by_pid[pid].current_streak if sun >= now.date() - timedelta(days=1) else None))
    payload = {"kind": "weekly_top5", "heading": f"{mon.day} {mon.strftime('%b')} – {sun.day} {sun.strftime('%b')}", "subheading": _sub(session, sun),
               "session_line": _session_line(session), "rows": rows, "period": sun.isoformat(),
               "note": "Ranked by net points earned this week. The arrow shows the change in the overall standing."}
    lines = [f"{('🥇', '🥈', '🥉')[r['rank'] - 1] if r['rank'] <= 3 else str(r['rank']) + '.'} {esc(r['name'])} — <b>{r['value']}</b> this week ({r['sub']})" for r in rows]
    caption = f"📅 <b>Weekly Top 5 — {payload['heading']}</b>\n{esc(reports.session_title(session))}\n\n" + ("\n".join(lines) or "No ranked participants yet.")
    return f"Weekly Top 5 · {payload['heading']}", caption, payload


def build_session_report(conn, session, now=None):
    results = achievements.session_results(conn, session["id"])
    ranks = {r["key"]: r["name"] for r in achievements.list_ranks(conn)}
    rows, last, last_rank = [], None, 0
    for pos, r in enumerate(results[:5], 1):
        rows.append(_row(r["final_rank"], r["participant_id"], r["display_name"], r["net_points"], f"{r['verified_minutes'] // 60} h studied", "hide",
                         ranks.get(r["rank_key"], ""), r["longest_streak"]))
    badge_count = conn.execute("SELECT COUNT(*) FROM badges WHERE session_id=?", (session["id"],)).fetchone()[0]
    high = []
    if results:
        s = max(results, key=lambda r: (r["longest_streak"], -r["final_rank"]))
        high.append(f"Longest streak: {s['display_name']} — {s['longest_streak']} days")
        s = max(results, key=lambda r: (r["verified_minutes"], -r["final_rank"]))
        high.append(f"Most study: {s['display_name']} — {s['verified_minutes'] / 60:.0f} hours")
        s = max(results, key=lambda r: (r["questions_total"], -r["final_rank"]))
        high.append(f"Most questions: {s['display_name']} — {s['questions_total']}")
        high.append(f"{sum(r['milestones'] for r in results)} milestones unlocked this session")
    stats = {"participants": len(results), "hours": sum(r["verified_minutes"] for r in results) / 60,
             "reports": sum(r["approved_reports"] for r in results), "badges": badge_count}
    start, end = reports.session_range(session)
    payload = {"kind": "session_report", "heading": reports.session_title(session), "subheading": f"{session['group_name']} · {reports.date_range_label(session)}",
               "session_line": _session_line(session), "rows": rows, "stats": stats, "highlights": high, "period": str(session["id"])}
    lines = [f"{('🥇', '🥈', '🥉')[r['rank'] - 1] if r['rank'] <= 3 else str(r['rank']) + '.'} {esc(r['name'])} — <b>{r['value']}</b> pts" for r in rows]
    caption = (f"🏁 <b>{esc(reports.session_title(session))} — final results</b>\n\n" + ("\n".join(lines) or "No results.")
               + f"\n\n{stats['participants']} participants · {stats['hours']:.0f} study hours · {badge_count} badges")
    return f"Session report · {reports.session_title(session)}", caption, payload


def _new_awards(conn, session, after_id):
    return conn.execute(
        "SELECT a.id, a.participant_id, a.scope, a.points, a.unlocked_on, d.title, p.display_name FROM milestone_awards a "
        "JOIN milestone_defs d ON d.key=a.milestone_key JOIN participants p ON p.id=a.participant_id "
        "JOIN session_members m ON m.participant_id=a.participant_id AND m.session_id=? AND m.is_active=1 "
        "WHERE a.id>? AND (a.session_id=? OR a.scope='lifetime') ORDER BY a.id", (session["id"], after_id, session["id"])).fetchall()


def build_achievements(conn, session, d: date, awards):
    items = [{"pid": a["participant_id"], "name": a["display_name"], "title": a["title"], "points": a["points"],
              "tag": None if a["points"] else "LIFETIME"} for a in awards]
    shown = items[:10]
    payload = {"kind": "achievements", "heading": _day_label(d), "subheading": _sub(session, d), "session_line": _session_line(session),
               "items": shown, "more": max(0, len(items) - len(shown)), "period": d.isoformat()}
    lines = [f"🏅 {esc(i['name'])} — {esc(i['title'])}" + (f" (+{i['points']})" if i["points"] else "") for i in shown]
    caption = f"✨ <b>Achievements unlocked — {_day_label(d)}</b>\n\n" + "\n".join(lines) + (f"\n+ {payload['more']} more" if payload["more"] else "")
    return f"Achievements · {_day_label(d)}", caption, payload


# ------------------------------------------------------------------ planning
def _latest_due(days, due_at):
    """Index of the latest day in `days` (ascending) whose due time has passed, or None."""
    for i in range(len(days) - 1, -1, -1):
        if due_at(days[i]) is not None:
            return i
    return None


def _daily_days(conn, session, now):
    start, end = reports.session_range(session)
    lo, hi = max(start, announce_from(conn)), min(end, now.date() - timedelta(days=1))
    days = [lo + timedelta(days=i) for i in range((hi - lo).days + 1)] if hi >= lo else []
    return days[-MAX_CATCHUP_ROWS:]


def _daily_due(conn, now):
    t = _hhmm(conn, "announce_daily_time", "10:15")

    def due(d):
        return d if now >= max(reports.report_deadline(conn, d), _at(d + timedelta(days=1), t)) else None
    return due


def plan(conn, now=None) -> dict:
    """
    Create the announcements that are due. Cheap when nothing is due (existence checks only), idempotent, safe to call every minute.
    Returns counts {"planned": n, "skipped": n} (used by tests).
    """
    now = now or config.now()
    out = {"planned": 0, "skipped": 0}
    if not enabled(conn) or chat_id(conn) is None:
        return out
    session = db.get_active_session(conn)
    from_date = announce_from(conn)
    with db.transaction(conn):
        if session is not None:
            start, end = reports.session_range(session)
            sid = session["id"]
            # ---- daily Top 5 + achievements share the day logic
            days = _daily_days(conn, session, now)
            idx = _latest_due(days, _daily_due(conn, now))
            if idx is not None:
                for i, d in enumerate(days[:idx + 1]):
                    key = d.isoformat()
                    if _flag(conn, "announce_daily_enabled") and not _exists(conn, "daily_top5", sid, key):
                        if i < idx:
                            out["skipped"] += _insert(conn, "daily_top5", sid, key, f"Daily Top 5 · {_day_label(d)}", "", {}, now, "skipped", "Missed while the bot was offline")
                        elif conn.execute("SELECT 1 FROM daily_reports WHERE session_id=? AND report_date<=? AND status='approved' LIMIT 1", (sid, key)).fetchone() is None:
                            out["skipped"] += _insert(conn, "daily_top5", sid, key, f"Daily Top 5 · {_day_label(d)}", "", {}, now, "skipped", "No approved report yet: nothing to rank")
                        else:
                            title, caption, payload = build_daily(conn, session, d, now)
                            out["planned"] += _insert(conn, "daily_top5", sid, key, title, caption, payload, now)
                d = days[idx]
                key = d.isoformat()
                if _flag(conn, "announce_achievements_enabled") and not _exists(conn, "achievements", sid, key):
                    last_id = int(db.get_setting(conn, f"announce_ach_last:{sid}", "0") or 0)
                    awards = [a for a in _new_awards(conn, session, last_id) if date.fromisoformat(a["unlocked_on"]) >= from_date]
                    top_id = max([a["id"] for a in _new_awards(conn, session, last_id)] or [last_id])
                    if awards:
                        title, caption, payload = build_achievements(conn, session, d, awards)
                        out["planned"] += _insert(conn, "achievements", sid, key, title, caption, payload, now)
                    db.set_setting(conn, f"announce_ach_last:{sid}", str(top_id))   # awards from before the cut-off are consumed silently
            # ---- weekly Top 5 (completed Mon-Sun weeks of a session that is still running)
            if _flag(conn, "announce_weekly_enabled"):
                t = _hhmm(conn, "announce_weekly_time", "10:30")
                sunday = now.date() - timedelta(days=(now.date().weekday() + 1))   # the most recent Sunday before today
                # Only THE most recent week is ever considered: if it is not due yet nothing is announced (an older week would be stale),
                # and after downtime it is announced late rather than never. Older missed weeks are not announced.
                if (sunday >= start and sunday >= from_date and sunday < end
                        and now >= max(reports.report_deadline(conn, sunday), _at(sunday + timedelta(days=1), t))):
                    key = sunday.isoformat()
                    if not _exists(conn, "weekly_top5", sid, key):
                        if conn.execute("SELECT 1 FROM daily_reports WHERE session_id=? AND report_date<=? AND status='approved' LIMIT 1", (sid, key)).fetchone() is None:
                            out["skipped"] += _insert(conn, "weekly_top5", sid, key, f"Weekly Top 5 · week ending {sunday.isoformat()}", "", {}, now, "skipped", "No approved report yet: nothing to rank")
                        else:
                            title, caption, payload = build_weekly(conn, session, sunday, now)
                            out["planned"] += _insert(conn, "weekly_top5", sid, key, title, caption, payload, now)
        # ---- session report for every finalised session that ended after the cut-off (the finished one is no longer "active")
        if _flag(conn, "announce_session_enabled"):
            for s in db.list_sessions(conn)[:3]:
                if (achievements.session_is_finalized(conn, s["id"]) and date.fromisoformat(s["end_date"]) >= from_date
                        and not _exists(conn, "session_report", s["id"], str(s["id"]))):
                    title, caption, payload = build_session_report(conn, s, now)
                    out["planned"] += _insert(conn, "session_report", s["id"], str(s["id"]), title, caption, payload, now)
    return out


# ------------------------------------------------------------------ delivery
def due_rows(conn, now, limit=5):
    return conn.execute("SELECT * FROM announcements WHERE status='pending' AND next_try_at<=? ORDER BY id LIMIT ?",
                        (now.isoformat(timespec="seconds"), limit)).fetchall()


def _record_attempt(conn, row, now, error=None):
    """Count the attempt BEFORE sending and schedule the next one: a crash mid-send therefore leads to a retry, never to a loss."""
    attempts = row["attempts"] + 1
    wait = BACKOFF_MINUTES[min(attempts - 1, len(BACKOFF_MINUTES) - 1)]
    with db.transaction(conn):
        conn.execute("UPDATE announcements SET attempts=?, next_try_at=?, last_error=? WHERE id=?",
                     (attempts, (now + timedelta(minutes=wait)).isoformat(timespec="seconds"), error, row["id"]))
    return attempts


async def deliver_due(conn, bot, admin_ids, now=None) -> dict:
    """Send every announcement that is due. Returns {"sent": n, "retry": n, "failed": n} (used by tests)."""
    now = now or config.now()
    out = {"sent": 0, "retry": 0, "failed": 0}
    chat = chat_id(conn)
    if chat is None or not enabled(conn):
        return out
    for row in due_rows(conn, now):
        attempts = _record_attempt(conn, row, now)
        error = None
        try:
            png = announce_images.render(conn, row["kind"], json.loads(row["payload"]))
            buf = io.BytesIO(png)
            buf.name = f"{row['kind']}-{row['period_key']}.png"
            msg = await bot.send_photo(chat, photo=buf, caption=row["caption"][:1024], parse_mode="HTML")
            with db.transaction(conn):
                conn.execute("UPDATE announcements SET status='sent', sent_at=?, chat_id=?, message_id=?, last_error=NULL WHERE id=?",
                             (now.isoformat(timespec="seconds"), chat, getattr(msg, "message_id", None), row["id"]))
            out["sent"] += 1
            continue
        except Exception as e:  # noqa: BLE001 - any failure (Telegram, drawing, database) is recorded and retried, never raised
            error = f"{type(e).__name__}: {str(e)[:200]}"
            log.warning("Announcement %s (%s) attempt %s failed: %s", row["id"], row["kind"], attempts, error)
        with db.transaction(conn):
            conn.execute("UPDATE announcements SET last_error=? WHERE id=?", (error, row["id"]))
        if attempts >= MAX_ATTEMPTS:
            with db.transaction(conn):
                conn.execute("UPDATE announcements SET status='failed' WHERE id=?", (row["id"],))
            out["failed"] += 1
            import scheduler
            for aid in sorted(admin_ids):
                await scheduler._send_once(conn, bot, f"announce-fail:{row['id']}:{aid}", None, aid,
                                           f"⚠️ <b>Announcement not delivered:</b> {esc(row['title'])}\nLast error: <code>{esc(error)}</code>\n"
                                           "Check the bot is an admin in the announcement group (/announce status), then /announce retry.")
        else:
            out["retry"] += 1
    return out


# ------------------------------------------------------------------ admin helpers
def retry_failed(conn, admin_id, now=None) -> int:
    now = now or config.now()
    with db.transaction(conn):
        cur = conn.execute("UPDATE announcements SET status='pending', attempts=0, next_try_at=?, last_error=NULL WHERE status='failed'",
                           (now.isoformat(timespec="seconds"),))
        db.audit(conn, admin_id, "announce_retry", "announcements", None, {"count": cur.rowcount})
    return cur.rowcount


def build_for(conn, session, kind, period=None, now=None):
    """Rebuild one announcement from today's data (preview and redo). Returns (title, caption, payload, period_key)."""
    now = now or config.now()
    if kind == "daily_top5":
        d = date.fromisoformat(period) if period else now.date() - timedelta(days=1)
        return (*build_daily(conn, session, d, now), d.isoformat())
    if kind == "weekly_top5":
        if period:
            sun = date.fromisoformat(period)
        else:
            sun = now.date() - timedelta(days=now.date().weekday() + 1)
        return (*build_weekly(conn, session, sun, now), sun.isoformat())
    if kind == "session_report":
        return (*build_session_report(conn, session, now), str(session["id"]))
    d = date.fromisoformat(period) if period else now.date() - timedelta(days=1)
    awards = _new_awards(conn, session, 0)
    awards = [a for a in awards if a["unlocked_on"] == d.isoformat()]
    return (*build_achievements(conn, session, d, awards), d.isoformat())


def redo(conn, session, kind, period, admin_id, now=None):
    """Regenerate an announcement with the CURRENT data and queue it again (e.g. after late approvals). Returns the period key."""
    now = now or config.now()
    title, caption, payload, key = build_for(conn, session, kind, period, now)
    with db.transaction(conn):
        conn.execute("DELETE FROM announcements WHERE kind=? AND session_id=? AND period_key=?", (kind, session["id"], key))
        _insert(conn, kind, session["id"], key, title, caption, payload, now)
        db.audit(conn, admin_id, "announce_redo", "announcements", f"{kind}:{key}")
    return key


def status(conn) -> dict:
    counts = {r["status"]: r["n"] for r in conn.execute("SELECT status, COUNT(*) AS n FROM announcements GROUP BY status")}
    last = conn.execute("SELECT title, sent_at FROM announcements WHERE status='sent' ORDER BY sent_at DESC, id DESC LIMIT 1").fetchone()
    failing = conn.execute("SELECT title, last_error, attempts FROM announcements WHERE status IN ('pending','failed') AND attempts>0 ORDER BY id DESC LIMIT 3").fetchall()
    return {"enabled": enabled(conn), "chat_id": chat_id(conn), "counts": counts, "last_sent": dict(last) if last else None,
            "problems": [dict(r) for r in failing], "from": announce_from(conn).isoformat()}
