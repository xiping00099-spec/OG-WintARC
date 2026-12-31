"""
notices.py - private Telegram notices for rank upgrades and the study-hour / streak titles (the website notices are unchanged).

* Separate job: it only READS attendance, points and achievements. Its failures cannot affect them.
* At most once: every notice is claimed in `reminders_sent` (no new table) BEFORE it is sent, so restarts and repeated ticks
  never repeat it. A blocked chat or a failed delivery is recorded and not retried.
* No flood on upgrade: the first run records what is already true without sending anything. The same happens for ranks
  after an admin changes a threshold, so /setrank never sends a burst and never hides a later, real rank-up.
The bonus-point milestones keep their own existing notice (scheduler.run_achievement_jobs).
"""
import asyncio
import logging
from datetime import timedelta

import achievements
import config
import database as db
import reports
import streak_badges
import study_hours
import tg
from utils import esc

log = logging.getLogger("winter_arc")

TITLES_BASELINE = "notices_titles_baseline"


def _claim(conn, key, pid, status="claimed") -> bool:
    cur = conn.execute("INSERT OR IGNORE INTO reminders_sent(key, participant_id, status, created_at) VALUES(?,?,?,?)",
                       (key, pid, status, config.now_iso()))
    return cur.rowcount == 1


def _fingerprint(conn, now):
    """Changes whenever something that can change points, hours or streaks changes, so idle ticks cost a few reads."""
    one = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    yesterday = now.date() - timedelta(days=1)
    return "|".join(str(x) for x in (
        now.date(), one("SELECT COALESCE(MAX(id),0) FROM audit_log"), one("SELECT COALESCE(MAX(updated_at),'') FROM daily_reports"),
        one("SELECT COALESCE(MAX(set_at),'') FROM day_status"), one("SELECT COALESCE(MAX(id),0) FROM milestone_awards"),
        int(now < reports.report_deadline(conn, yesterday))))


def collect(conn, now=None) -> dict:
    """
    Claim everything newly true and return {participant_id: {"chat", "lines", "keys"}} to send. The first call for the
    titles (and the first call in each session for ranks) claims silently.
    """
    now = now or config.now()
    today = now.date()
    session = db.get_active_session(conn)
    if session is not None and reports.session_range(session)[0] > today:
        session = None
    people = {r["id"]: r for r in conn.execute("SELECT id, telegram_user_id, is_active FROM participants")}
    out = {}

    def handle(pid, keys, line, silent):
        p = people.get(pid)
        chat = p["telegram_user_id"] if p is not None and p["is_active"] else None
        status = "baseline" if silent else "claimed" if chat else "no-chat"
        fresh = [k for k in keys if _claim(conn, k, pid, status)]
        if keys[-1] in fresh and status == "claimed":  # the last key is the thing being announced
            item = out.setdefault(pid, {"chat": chat, "lines": [], "keys": []})
            item["lines"].append(line)
            item["keys"] += fresh

    summaries = reports.build_summaries(conn, session, today, only_active=False) if session is not None else []
    hours = study_hours.for_all(conn)
    life = reports.lifetime_streaks(conn, today, {session["id"]: summaries} if session is not None else None)

    with db.transaction(conn):
        # ---- study-hour and streak titles (lifetime)
        silent = db.get_setting(conn, TITLES_BASELINE, None) is None
        for pid, data in hours.items():
            for m in data["items"]:
                if m["unlocked_on"]:
                    handle(pid, [f"title-h:{pid}:{m['hours']}"],
                           f"⏱ Study-hour milestone: <b>{esc(m['title'])}</b> · {m['hours']:,} verified hours", silent)
        for pid, lt in life.items():
            for days, title in streak_badges.LADDER:
                if days in lt.reached:
                    handle(pid, [f"title-s:{pid}:{days}"],
                           f"🔥 Streak milestone: <b>{esc(title)}</b> · {days} days in a row", silent)
        if silent:
            db.set_setting(conn, TITLES_BASELINE, config.now_iso())
        # ---- rank upgrades (current session)
        if session is not None:
            sid = session["id"]
            flag = f"notices_rank_baseline:{sid}"
            ranks = achievements.list_ranks(conn)
            keys_of = [r["key"] for r in ranks]
            ladder = ",".join(f"{r['key']}:{r['min_points']}" for r in ranks)
            silent = db.get_setting(conn, flag, None) != ladder
            if silent:  # first run, or an admin changed thresholds: re-record quietly. Ranks really announced stay recorded.
                conn.execute("DELETE FROM reminders_sent WHERE key LIKE ? AND status IN ('baseline','no-chat')", (f"rank:{sid}:%",))
            for s in summaries:
                if not s.active:
                    continue
                cur = achievements.rank_for(ranks, s.net_points)
                i = keys_of.index(cur["key"])
                if i == 0:
                    continue
                # a rank at or below one already recorded is not an upgrade (e.g. lost to a penalty and regained)
                seen = {r[0] for r in conn.execute("SELECT key FROM reminders_sent WHERE participant_id=? AND key LIKE ?",
                                                   (s.participant_id, f"rank:{sid}:{s.participant_id}:%"))}
                if any(k.rsplit(":", 1)[1] in keys_of[i:] for k in seen):
                    continue
                handle(s.participant_id, [f"rank:{sid}:{s.participant_id}:{k}" for k in keys_of[1:i + 1]],
                       f"🏆 Rank up: you are now <b>{esc(cur['name'])}</b> · {s.net_points} session points", silent)
            if silent:
                db.set_setting(conn, flag, ladder)
    return out


async def run(conn, bot, now=None) -> int:
    """Send the pending notices, one grouped message per person. Returns the number of messages delivered."""
    now = now or config.now()
    fp = _fingerprint(conn, now)
    if db.get_setting(conn, "notices_fp", "") == fp:
        return 0
    pending = collect(conn, now)
    db.set_setting(conn, "notices_fp", fp)
    sent = 0
    for pid, item in pending.items():
        try:
            text = "\n".join(item["lines"]) + "\n\nSee all of them with /achievements"
            status = await tg.safe_send(bot, item["chat"], text)
        except Exception:  # noqa: BLE001 - one bad delivery must not stop the others
            log.exception("Notice delivery failed for participant %s", pid)
            status = "error"
        if status == "sent":
            sent += 1
        # 'refused' rather than 'blocked': /start deletes 'blocked' rows, which would send the same notice again
        for key in item["keys"]:
            conn.execute("UPDATE reminders_sent SET status=? WHERE key=?", ("refused" if status == "blocked" else status, key))
        await asyncio.sleep(0.05)
    return sent
