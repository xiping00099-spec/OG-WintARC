"""
scheduler.py - automatic reminders using python-telegram-bot's JobQueue.

One job runs every minute (`tick`). It looks at the reminder settings stored in the database
(bot_settings) and the Asia/Kolkata clock. Every reminder is first "claimed" in the table
reminders_sent (primary key = kind+date+session+recipient), so the same reminder is never sent twice,
even after a restart. People who never started the bot (Telegram refuses) are marked 'blocked',
skipped quietly and shown to admins in the participant profile.
"""
import asyncio
import hashlib
import logging
from pathlib import Path
from datetime import date, datetime, time as dtime, timedelta

import config
import database as db
import dbconn
import achievements
import announcements
import deadlines
import integrity
import notices
import targets as checklists
import participants as ppl
import reports
import holidays
import tg
import webauth
from utils import esc
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError

log = logging.getLogger(__name__)
CATCH_UP_MINUTES = 120  # after a restart, a reminder is still sent if we are at most this late


def due(now: datetime, hhmm: str) -> bool:
    hh, mm = (int(x) for x in hhmm.split(":"))
    at = datetime.combine(now.date(), dtime(hh, mm), tzinfo=config.TZ)
    return timedelta(0) <= now - at <= timedelta(minutes=CATCH_UP_MINUTES)


def claim(conn, key, participant_id) -> bool:
    cur = conn.execute("INSERT OR IGNORE INTO reminders_sent(key, participant_id, status, created_at) VALUES(?,?,'claimed',?)",
                       (key, participant_id, config.now_iso()))
    return cur.rowcount == 1


async def _send_once(conn, bot, key, participant_id, chat_id, text):
    if not claim(conn, key, participant_id):
        return None
    try:
        status = await tg.safe_send(bot, chat_id, text)
    except Exception:  # noqa: BLE001 - an unexpected delivery error must not abort the job that is sending
        log.exception("Send failed (%s)", key)
        status = "error"
    conn.execute("UPDATE reminders_sent SET status=? WHERE key=?", (status, key))
    await asyncio.sleep(0.05)  # stay far below Telegram's flood limits
    return status


async def run_due(conn, bot, admin_ids, now=None):
    """Send every reminder that is due right now. Returns {kind: number_sent} (used by tests)."""
    now = now or config.now()
    session = db.get_active_session(conn)
    result = {}
    if session is None:
        return result
    start, end = reports.session_range(session)
    today = now.date()
    if not start <= today <= end:
        return result
    sid = session["id"]
    members = [m for m in ppl.list_members(conn, sid) if m["telegram_user_id"]]
    for kind in ("morning", "evening", "correction", "admin"):
        if db.get_setting(conn, f"rem_{kind}_enabled", "1") != "1" or not due(now, db.get_setting(conn, f"rem_{kind}_time", "08:00")):
            continue
        sent = 0
        if kind == "admin":
            n = len(reports.pending_reports(conn, sid))
            if n:
                for aid in sorted(admin_ids):
                    if await _send_once(conn, bot, f"admin:{today}:{sid}:{aid}", None, aid,
                                        f"📥 <b>{n}</b> report(s) are waiting for approval. Open /admin → Pending reports.") == "sent":
                        sent += 1
        else:
            for m in members:
                text = None
                if kind == "morning":
                    if now <= reports.target_deadline(session, today) and not checklists.has_any_target(conn, m["id"], sid, today):
                        text = f"🎯 Good morning! Set today's targets before {session['target_deadline']} IST: /target (a list of tasks and/or a picture)"
                elif kind == "evening":
                    if not holidays.is_holiday(conn, today) and reports.get_report(conn, m["id"], sid, today) is None:
                        text = "📝 Evening check-in: you haven't submitted today's report yet. Send /report"
                elif kind == "correction":
                    n = conn.execute("SELECT COUNT(*) FROM daily_reports WHERE participant_id=? AND session_id=? "
                                     "AND status='correction_requested'", (m["id"], sid)).fetchone()[0]
                    if n:
                        text = f"✏️ An admin asked you to correct {n} report(s). Please resubmit with /report."
                if text and await _send_once(conn, bot, f"{kind}:{today}:{sid}:{m['id']}", m["id"], m["telegram_user_id"], text) == "sent":
                    sent += 1
        result[kind] = sent
    return result


DEADLINE_REMINDER = ("🔔 <b>REMINDER — WINTER ARC</b>\n\nOnly 30 minutes remain to submit yesterday's daily report.\n\n"
                     "The submission deadline is {deadline} IST.\n\nReports not submitted before the deadline will automatically receive "
                     "a RED mark and a penalty of −{amount} points.\n\nSubmit your report before the deadline: /report")


async def run_deadline_jobs(conn, bot, admin_ids, now=None):
    """
    Report-deadline work, safe to call every minute and after any restart/sleep:
      1. penalise missed reports whose deadline has passed (catch-up, persistent progress, idempotent)
      2. send the 09:30 reminder to participants still missing yesterday's report (only while the deadline is ahead)
    Returns {"penalised": n, "reminded": n} (used by tests).
    """
    now = now or config.now()
    session = db.get_active_session(conn)
    result = {"penalised": 0, "reminded": 0}
    if session is None:
        return result
    sid = session["id"]
    amount = session["penalty_wasted"]
    newly = deadlines.process_missed_reports(conn, session, now)
    by_date = {}
    for n in newly:
        by_date.setdefault(n["date"], []).append(n)
        result["penalised"] += 1
        if n["telegram_user_id"]:
            await _send_once(conn, bot, f"autored:{sid}:{n['participant_id']}:{n['date']}", n["participant_id"], n["telegram_user_id"],
                             f"🟥 No report was submitted for {n['date'].strftime('%d %b')} before the deadline, so the day was marked "
                             f"<b>RED</b> with a penalty of <b>−{amount}</b>. If this is a mistake, contact an admin.")
    for d, items in sorted(by_date.items()):
        names = ", ".join(x["name"] for x in items[:25]) + (f" … (+{len(items) - 25} more)" if len(items) > 25 else "")
        for aid in sorted(admin_ids):
            await _send_once(conn, bot, f"autored-admin:{sid}:{d}:{aid}", None, aid,
                             f"🟥 <b>Automatic RED — {d.strftime('%d %b')}</b>\n{len(items)} participant(s) missed the report deadline "
                             f"(−{amount} each): {names}\nWrong? Use /admin to correct it; every correction is audited.")
    if db.get_setting(conn, "rem_deadline_enabled", "1") == "1" and due(now, db.get_setting(conn, "rem_deadline_time", "09:30")):
        d, targets = deadlines.reminder_targets(conn, session, now)
        text = DEADLINE_REMINDER.format(deadline=reports.report_deadline_time(conn).strftime("%H:%M"), amount=amount)
        for m in targets:
            if await _send_once(conn, bot, f"deadline-rem:{d}:{sid}:{m['id']}", m["id"], m["telegram_user_id"], text) == "sent":
                result["reminded"] += 1
    return result


def _achievement_fingerprint(conn, session, now):
    """Changes whenever something that can alter streaks, hours or milestones changes (so the job is a cheap no-op otherwise)."""
    q = lambda sql: conn.execute(sql).fetchone()[0]
    yesterday = now.date() - timedelta(days=1)
    return "|".join(str(x) for x in (
        now.date(), q("SELECT COALESCE(MAX(id),0) FROM audit_log"), q("SELECT COALESCE(MAX(updated_at),'') FROM daily_reports"),
        q("SELECT COALESCE(MAX(set_at),'') FROM day_status"), db.get_setting(conn, "milestones_enabled", "1"),
        db.get_setting(conn, "freeze_every", "7"), int(now < reports.report_deadline(conn, yesterday))))


def _milestone_text(awards):
    lines = []
    for a in awards:
        if a["scope"] == "session":
            lines.append(f"🏆 <b>{a['title']}</b> — +{a['points']} point{'s' if a['points'] != 1 else ''}")
        else:
            lines.append(f"🏅 <b>{a['title']}</b> — lifetime badge")
    head = "<b>Milestone unlocked!</b>" if len(awards) == 1 else f"<b>{len(awards)} milestones unlocked!</b>"
    return head + "\n" + "\n".join(lines) + "\n\nSee all of them with /achievements"


async def run_achievement_jobs(conn, bot, admin_ids, now=None):
    """
    Milestones, Streak-Freeze events and session finalisation. Restart-safe: every step is idempotent and progress is persistent.
    Returns {"milestones": n_awards_announced, "freezes": n_events_announced, "finalized": n_sessions} (used by tests).
    """
    now = now or config.now()
    out = {"milestones": 0, "freezes": 0, "finalized": 0}
    session = db.get_active_session(conn)
    if session is not None:
        start, end = reports.session_range(session)
        sid = session["id"]
        if start <= now.date():
            fp_key, fp = f"ach_fp:{sid}", _achievement_fingerprint(conn, session, now)
            if db.get_setting(conn, fp_key, "") != fp:
                summaries = reports.build_summaries(conn, session, now.date())
                achievements.evaluate_session(conn, session, now.date(), summaries)
                achievements.sync_freeze_ledger(conn, session, summaries)
                db.set_setting(conn, fp_key, fp)
        # announcements (one grouped message per participant; each is claimed once, so a restart never repeats it)
        pending, by_pid = achievements.unnotified_awards(conn), {}
        for a in pending:
            by_pid.setdefault(a["participant_id"], []).append(a)
        for pid, awards in by_pid.items():
            chat = awards[0]["telegram_user_id"]
            if chat and await _send_once(conn, bot, f"milestones:{pid}:{awards[0]['id']}-{awards[-1]['id']}", pid, chat, _milestone_text(awards)) == "sent":
                out["milestones"] += len(awards)
            for a in awards:
                achievements.mark_award_notified(conn, a["id"])
        for ev in (achievements.unnotified_freeze_events(conn, session["id"]) if session is not None else []):
            if ev["telegram_user_id"]:
                d = date.fromisoformat(ev["event_date"])
                text = (f"❄️ <b>Streak Freeze earned</b>\nYou completed {db.get_setting(conn, 'freeze_every', '7')} eligible days in a row. If you miss a day, "
                        "a freeze protects your streak automatically (it never protects your penalty or two days in a row)."
                        if ev["event"] == "earned" else
                        f"❄️ <b>Streak Freeze used</b> for {d.strftime('%d %b')}\nYour streak is safe. Complete the next eligible day to keep it going. "
                        "The missed day still counts as missed: its status and penalty are unchanged.")
                if await _send_once(conn, bot, f"freeze:{ev['id']}", ev["participant_id"], ev["telegram_user_id"], text) == "sent":
                    out["freezes"] += 1
            achievements.mark_freeze_notified(conn, ev["id"])
    for s in achievements.due_for_finalization(conn, now):  # every finished session, not just the active one
        totals = achievements.finalize_session(conn, s, now)
        if totals is None:
            continue
        out["finalized"] += 1
        rows = achievements.session_results(conn, s["id"])[:10]
        board = "\n".join(f"{r['final_rank']}. {esc(r['display_name'])} — {r['net_points']} pts" for r in rows)
        for aid in sorted(admin_ids):
            await _send_once(conn, bot, f"finalized-admin:{s['id']}:{aid}", None, aid,
                             f"🏁 <b>{esc(reports.session_title(s))} finalised</b>\n{totals['participants']} participants · {totals['reports']} approved reports · "
                             f"{totals['badges']} badges awarded\n\n{board}\n\nResults and badges are stored permanently (website → Sessions).")
        for b in conn.execute("SELECT b.*, p.telegram_user_id FROM badges b JOIN participants p ON p.id=b.participant_id WHERE b.session_id=?", (s["id"],)):
            if b["telegram_user_id"]:
                await _send_once(conn, bot, f"badge:{b['id']}", b["participant_id"], b["telegram_user_id"],
                                 f"🎖 <b>{esc(b['title'])}</b>\n{esc(b['detail'] or '')}\nThis badge is permanent: it stays beside your name in every future session.")
    return out


async def run_integrity_job(conn, bot, cfg, now=None) -> dict:
    """Run all health checks, store the result, and tell admins ONLY when the set of problems changes (never the same alert twice)."""
    now = now or config.now()
    checks, new_counts = integrity.run_checks(conn, cfg, now=now)
    status = integrity.overall(checks)
    # a data-loss warning must not silently become the new normal: the baseline only moves when nothing was lost
    integrity.record_run(conn, checks, new_counts if all(c["status"] == "ok" for c in checks if c["key"] == "data_loss") else None, now)
    sig = integrity.problem_signature(checks)
    alerted = False
    if sig and sig != db.get_setting(conn, "integrity_alerted", ""):
        lines = "\n".join(f"{'🔴' if c['status'] == 'fail' else '🟡'} <b>{esc(c['label'])}</b>: {esc(c['detail'])}" for c in checks if c["status"] != "ok")
        for aid in sorted(cfg.admin_ids):
            await _send_once(conn, bot, f"integrity:{hashlib.sha256(sig.encode()).hexdigest()[:10]}:{now:%Y%m%d}:{aid}", None, aid, f"🩺 <b>Health check: {status.upper()}</b>\n{lines}\n\nDetails: /health")
        alerted = True
    if sig != db.get_setting(conn, "integrity_alerted", ""):
        with db.transaction(conn):
            db.set_setting(conn, "integrity_alerted", sig)    # also clears the memory when everything is healthy again
    return {"status": status, "alerted": alerted}


async def integrity_job(context):
    try:
        await run_integrity_job(tg.conn_of(context), context.bot, tg.cfg_of(context))
    except Exception:  # noqa: BLE001
        log.exception("Integrity job failed (it will retry)")


async def run_announcement_jobs(conn, bot, admin_ids, now=None):
    """Phase 3: plan what is due (idempotent) and deliver it (persistent, retried). Returns {"planned", "sent", "retry", "failed"} (used by tests)."""
    now = now or config.now()
    planned = announcements.plan(conn, now)
    sent = await announcements.deliver_due(conn, bot, admin_ids, now)
    return {"planned": planned["planned"], **sent}


async def tick(context):
    """JobQueue callback. Never raises: a failing reminder must not stop the bot."""
    conn, cfg = tg.conn_of(context), tg.cfg_of(context)
    try:
        await run_due(conn, context.bot, cfg.admin_ids)
    except Exception:  # noqa: BLE001
        log.exception("Reminder tick failed")
    try:
        await run_deadline_jobs(conn, context.bot, cfg.admin_ids)
    except Exception:  # noqa: BLE001
        log.exception("Deadline job failed (it will retry on the next tick)")
    try:
        await run_achievement_jobs(conn, context.bot, cfg.admin_ids)
    except Exception:  # noqa: BLE001
        log.exception("Achievement job failed (it will retry on the next tick)")
    try:
        await notices.run(conn, context.bot)                   # rank-up and title messages; reads only, never blocks the rest
    except Exception:  # noqa: BLE001
        log.exception("Notice job failed (it will retry on the next tick)")
    try:
        integrity.beat(conn)                                   # proof of life for the health monitor (one tiny write every few minutes)
    except Exception:  # noqa: BLE001
        log.exception("Heartbeat failed")
    try:
        await run_announcement_jobs(conn, context.bot, cfg.admin_ids)
    except Exception:  # noqa: BLE001
        log.exception("Announcement job failed (it will retry on the next tick)")


async def housekeeping(context):
    try:
        db.purge_old_pending_actions(tg.conn_of(context))
        webauth.purge(tg.conn_of(context))
    except Exception:  # noqa: BLE001
        log.exception("Housekeeping failed")


def prune_backups(backup_dir, keep=14, pattern="arc-daily-*.db") -> int:
    """Keep only the newest `keep` automatic backups matching `pattern` (manual / pre-migration ones are never deleted)."""
    files = sorted(Path(backup_dir).glob(pattern), key=lambda p: p.name)
    old = files[:-keep] if keep > 0 else files
    for f in old:
        f.unlink(missing_ok=True)
    return len(old)


OFFSITE_OK, OFFSITE_ERR, OFFSITE_TRY = "offsite_backup_last_ok", "offsite_backup_last_error", "offsite_backup_last_try"
RETRY_MINUTES = 30   # after a failed attempt, wait this long before trying again (a wrong group ID must not cause a flood)


def _ts(text):
    return datetime.fromisoformat(text) if text else None


async def _send_file(bot, chat_id, path, caption) -> str:
    """'sent', 'blocked' (bot not in that chat / never started) or 'error'."""
    for _ in range(2):
        try:
            with open(path, "rb") as fh:
                await bot.send_document(chat_id, document=fh, filename=Path(path).name, caption=caption)
            return "sent"
        except Forbidden:
            return "blocked"
        except RetryAfter as e:
            await asyncio.sleep(min(float(e.retry_after) + 1, 30))
        except BadRequest as e:
            log.warning("backup send failed (%s): %s", chat_id, e)
            return "blocked" if "chat not found" in str(e).lower() else "error"
        except TelegramError as e:
            log.warning("backup send failed (%s): %s", chat_id, e)
            return "error"
    return "error"


def _counts(conn) -> dict:
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("participants", "daily_reports", "daily_targets", "target_lists", "penalties", "point_adjustments")}


async def run_offsite_backup(conn, bot, cfg, now=None, force=False) -> dict:
    """
    Send a compressed, consistent snapshot of the database to the private backup group (BACKUP_CHAT_ID) - or to the admins' chats if
    no group is set. Works for the local file and for Turso. Rules:
      * due when the last successful backup is older than BACKUP_EVERY_HOURS - so after a sleep it simply catches up on wake-up
      * a failed attempt is retried after 30 minutes; the last success time only moves when at least one chat really received the file
      * an empty database (nothing registered yet / freshly erased free-plan disk) is never sent
      * the newest BACKUP_KEEP_DAYS compressed copies are kept locally; the Telegram group keeps every copy until you delete it
    """
    now = now or config.now()
    if not force:
        last_ok, last_try = _ts(db.get_setting(conn, OFFSITE_OK)), _ts(db.get_setting(conn, OFFSITE_TRY))
        if last_ok and now - last_ok < timedelta(hours=cfg.backup_every_hours):
            return {"status": "not-due"}
        if last_try and now - last_try < timedelta(minutes=RETRY_MINUTES):
            return {"status": "waiting-retry"}
    counts = _counts(conn)
    if not counts["participants"] and not counts["daily_reports"]:
        return {"status": "empty-skipped"}
    targets = [cfg.backup_chat_id] if cfg.backup_chat_id else sorted(cfg.admin_ids)
    stamp = now.isoformat(timespec="seconds")
    with db.transaction(conn):
        db.set_setting(conn, OFFSITE_TRY, stamp)
    if not targets:
        with db.transaction(conn):
            db.set_setting(conn, OFFSITE_ERR, f"{stamp}: no BACKUP_CHAT_ID and no admins to send to")
        return {"status": "failed", "results": {}}
    raw = db.backup_database(conn, cfg.backup_dir, "offsite")
    gz = dbconn.gzip_file(raw, dbconn.unique_path(Path(cfg.backup_dir) / f"winter-arc-backup-{now:%Y%m%d-%H%M}-IST.db.gz"))
    raw.unlink(missing_ok=True)
    sha = hashlib.sha256(gz.read_bytes()).hexdigest()[:16]
    caption = (f"WINTER ARC backup · {now:%Y-%m-%d %H:%M} IST\n{counts['participants']} participants · {counts['daily_reports']} reports · "
               f"{counts['daily_targets'] + counts['target_lists']} targets · {counts['point_adjustments']} adjustments · {counts['penalties']} penalties\nsha256 {sha}… · restore: BACKUP-RESTORE.md")
    results = {}
    for chat in targets:
        results[chat] = await _send_file(bot, chat, gz, caption)
        await asyncio.sleep(0.05)
    ok = any(v == "sent" for v in results.values())
    with db.transaction(conn):
        if ok:
            db.set_setting(conn, OFFSITE_OK, stamp)
            db.set_setting(conn, OFFSITE_ERR, "")
            db.audit(conn, 0, "offsite_backup", "database", gz.name, {"counts": counts, "sha256": sha})
        else:
            db.set_setting(conn, OFFSITE_ERR, f"{stamp}: not delivered ({', '.join(f'{c}: {v}' for c, v in results.items())})")
    prune_backups(cfg.backup_dir, keep=cfg.backup_keep, pattern="winter-arc-backup-*.db.gz")
    return {"status": "sent" if ok else "failed", "results": results, "file": gz.name, "counts": counts}


async def offsite_job(context):
    """Runs every 10 minutes; does real work only when a backup is due. Never raises."""
    try:
        res = await run_offsite_backup(tg.conn_of(context), context.bot, tg.cfg_of(context))
        if res["status"] in ("sent", "failed"):
            log.info("Off-site backup: %s", res["status"])
    except Exception:  # noqa: BLE001
        log.exception("Off-site backup job failed")


async def daily_backup(context):
    try:
        cfg = tg.cfg_of(context)
        db.backup_database(tg.conn_of(context), cfg.backup_dir, "daily")
        prune_backups(cfg.backup_dir, keep=cfg.backup_keep)
    except Exception:  # noqa: BLE001
        log.exception("Daily backup failed")


def schedule(application):
    jq = application.job_queue
    if jq is None:
        log.error('JobQueue unavailable: install with pip install "python-telegram-bot[job-queue]". Reminders are DISABLED.')
        return
    jq.run_repeating(tick, interval=60, first=20, name="reminders")
    jq.run_repeating(housekeeping, interval=3600, first=120, name="housekeeping")
    jq.run_repeating(offsite_job, interval=600, first=90, name="offsite-backup")
    jq.run_repeating(integrity_job, interval=6 * 3600, first=180, name="integrity")
    if not application.bot_data["cfg"].uses_turso:   # with Turso the data already lives off the server; the off-site job above covers backups
        jq.run_daily(daily_backup, time=dtime(3, 0, tzinfo=config.TZ), name="daily-backup")
    log.info("Reminder scheduler started (checks every 60 s, Asia/Kolkata).")
