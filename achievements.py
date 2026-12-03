"""
achievements.py - ranks, milestones, Streak-Freeze ledger, badges and session finalisation (database logic, no Telegram).

Design rules (same spirit as the rest of the project):
* Points stay DERIVED. Session-milestone bonus points are the one stored fact: an award row records the points it granted at
  the moment it was unlocked, so later changes to the reward table never rewrite history.
* Every write is idempotent (UNIQUE keys + INSERT OR IGNORE) and transactional, so restarts, repeated scheduler ticks and
  redeploys cannot duplicate an award, a badge or a result.
* Definitions (milestones, rank thresholds) live in database tables and are edited by admins; the code holds no thresholds.
"""
import json
import logging
from datetime import date, datetime, timedelta

import config
import database as db
import leaderboard
import reports
import scoring
from utils import ValidationError

log = logging.getLogger("winter_arc")


# ======================================================================= ranks
def list_ranks(conn):
    return conn.execute("SELECT * FROM rank_defs ORDER BY min_points, sort_order").fetchall()


def rank_for(ranks, points):
    """The named rank for a number of CURRENT-SESSION points (never lifetime points)."""
    cur = ranks[0]
    for r in ranks:
        if points >= r["min_points"]:
            cur = r
    return cur


def rank_progress(ranks, points):
    cur = rank_for(ranks, points)
    higher = [r for r in ranks if r["min_points"] > cur["min_points"]]
    nxt = higher[0] if higher else None
    return {"current": cur, "next": nxt, "needed": (nxt["min_points"] - points) if nxt else 0,
            "index": [r["key"] for r in ranks].index(cur["key"]) + 1, "total": len(ranks)}


def validate_rank_points(conn, key, min_points):
    """Raises ValidationError unless `min_points` keeps the ladder strictly increasing. Used when an admin PROPOSES a change."""
    ranks = list_ranks(conn)
    keys = [r["key"] for r in ranks]
    if key not in keys:
        raise ValidationError("Unknown rank. Known ranks: " + ", ".join(keys))
    i = keys.index(key)
    if i == 0:
        raise ValidationError(f"{ranks[0]['name']} is the starting rank: it always begins at 0 points.")
    if not isinstance(min_points, int) or min_points <= ranks[i - 1]["min_points"]:
        raise ValidationError(f"{ranks[i]['name']} must need more points than {ranks[i - 1]['name']} ({ranks[i - 1]['min_points']}).")
    if i + 1 < len(ranks) and min_points >= ranks[i + 1]["min_points"]:
        raise ValidationError(f"{ranks[i]['name']} must need fewer points than {ranks[i + 1]['name']} ({ranks[i + 1]['min_points']}).")
    return ranks, i


def set_rank_points(conn, key, min_points, admin_id):
    ranks, i = validate_rank_points(conn, key, min_points)
    with db.transaction(conn):
        conn.execute("UPDATE rank_defs SET min_points=? WHERE key=?", (min_points, key))
        db.audit(conn, admin_id, "rank_set", "rank", key, {"from": ranks[i]["min_points"], "to": min_points})


# ======================================================================= milestone definitions
def milestones_enabled(conn) -> bool:
    return db.get_setting(conn, "milestones_enabled", "1") == "1"


def list_defs(conn, scope=None, only_active=False):
    sql, args = "SELECT * FROM milestone_defs WHERE 1=1", []
    if scope:
        sql += " AND scope=?"
        args.append(scope)
    if only_active:
        sql += " AND active=1"
    return conn.execute(sql + " ORDER BY scope DESC, kind, threshold", args).fetchall()


def set_milestone(conn, key, admin_id, bonus=None, threshold=None, active=None):
    d = conn.execute("SELECT * FROM milestone_defs WHERE key=?", (key,)).fetchone()
    if d is None:
        raise ValidationError("Unknown milestone key. Use /milestones to list them.")
    if bonus is not None and (bonus < 0 or bonus > 1000):
        raise ValidationError("Bonus points must be between 0 and 1000.")
    if bonus is not None and d["scope"] == "lifetime" and bonus != 0:
        raise ValidationError("Lifetime milestones are permanent badges and carry no points.")
    if threshold is not None and not 1 <= threshold <= 100000:
        raise ValidationError("Invalid threshold.")
    new = {"bonus_points": d["bonus_points"] if bonus is None else bonus, "threshold": d["threshold"] if threshold is None else threshold,
           "active": d["active"] if active is None else int(active)}
    unit = "hours" if d["kind"] == "hours" else "days"
    title = (f"{new['threshold']} study hours" if d["scope"] == "session" and d["kind"] == "hours" else
             f"{new['threshold']}-day streak" if d["scope"] == "session" else
             f"{new['threshold']} lifetime hours" if d["kind"] == "hours" else f"{new['threshold']}-day lifetime streak")
    with db.transaction(conn):
        conn.execute("UPDATE milestone_defs SET bonus_points=?, threshold=?, active=?, title=? WHERE key=?",
                     (new["bonus_points"], new["threshold"], new["active"], title, key))
        db.audit(conn, admin_id, "milestone_set", "milestone", key,
                 {"before": {"bonus": d["bonus_points"], "threshold": d["threshold"], "active": d["active"]}, "after": new, "unit": unit})
    return new


# ======================================================================= milestone evaluation
def _hours_unlock_date(summary, minutes_needed, fallback: date):
    total = 0
    for d in sorted(summary.days):
        rec = summary.days[d]
        if rec.future or rec.report_status != "approved":
            continue
        total += rec.minutes
        if total >= minutes_needed:
            return d
    return fallback


def _lifetime_stats(conn, session, summaries, today):
    """{participant_id: dict(minutes_by_date list, best_streak, reached{len->date})} across ALL sessions (verified records only)."""
    stats = {s.participant_id: {"rows": [], "best": s.longest_streak, "reached": dict(s.streak_reached)} for s in summaries}
    for r in conn.execute("SELECT participant_id, report_date, independent_minutes, school_minutes FROM daily_reports "
                          "WHERE status='approved' ORDER BY report_date"):
        if r["participant_id"] in stats:
            stats[r["participant_id"]]["rows"].append((r["report_date"], r["independent_minutes"] + r["school_minutes"]))
    pids = set(stats)
    for other in conn.execute("SELECT * FROM sessions WHERE id<>? ORDER BY start_date", (session["id"],)).fetchall():
        for s in reports.build_summaries(conn, other, today, only_active=False):  # historical sessions keep counting
            if s.participant_id in pids:
                st = stats[s.participant_id]
                st["best"] = max(st["best"], s.longest_streak)
                for ln, d in s.streak_reached.items():
                    if ln not in st["reached"] or d < st["reached"][ln]:
                        st["reached"][ln] = d
    return stats


def pending_awards(conn, session, today=None, summaries=None):
    """The milestones that WOULD be awarded now (not yet held). Writes nothing, so admins can preview before enabling the feature."""
    today = today or config.today()
    sid = session["id"]
    summaries = [s for s in (summaries if summaries is not None else reports.build_summaries(conn, session, today)) if s.active]
    defs = list_defs(conn, only_active=True)
    if not summaries or not defs:
        return []
    have = {(r["participant_id"], r["milestone_key"], r["session_id"]) for r in conn.execute(
        "SELECT participant_id, milestone_key, session_id FROM milestone_awards WHERE session_id IN (?, 0)", (sid,))}
    life = _lifetime_stats(conn, session, summaries, today) if any(d["scope"] == "lifetime" for d in defs) else {}
    out = []
    for s in summaries:
        for d in defs:
            scope_sid = sid if d["scope"] == "session" else 0
            if (s.participant_id, d["key"], scope_sid) in have:
                continue
            if d["scope"] == "session":
                if d["kind"] == "hours":
                    ok = s.verified_minutes >= d["threshold"] * 60
                    when = _hours_unlock_date(s, d["threshold"] * 60, today) if ok else None
                else:
                    ok = s.longest_streak >= d["threshold"]
                    when = s.streak_reached.get(d["threshold"], today) if ok else None
            else:
                st = life[s.participant_id]
                if d["kind"] == "hours":
                    ok = sum(m for _, m in st["rows"]) >= d["threshold"] * 60
                    when = None
                    if ok:
                        run = 0
                        for day, m in st["rows"]:
                            run += m
                            if run >= d["threshold"] * 60:
                                when = date.fromisoformat(day)
                                break
                else:
                    ok = st["best"] >= d["threshold"]
                    when = st["reached"].get(d["threshold"], today) if ok else None
            if ok:
                out.append({"participant_id": s.participant_id, "name": s.name, "key": d["key"], "title": d["title"], "scope": d["scope"],
                            "scope_sid": scope_sid, "points": d["bonus_points"] if d["scope"] == "session" else 0, "unlocked_on": when or today})
    return out


def evaluate_session(conn, session, today=None, summaries=None):
    """
    Award every milestone a participant has reached and not yet been given (several can be crossed at once).
    Session milestones grant bonus points and reset with each session; lifetime milestones are permanent badges.
    Returns the NEW awards [{participant_id, name, key, title, scope, points, unlocked_on}].
    """
    if not milestones_enabled(conn):
        return []
    todo = pending_awards(conn, session, today, summaries)
    new, ts = [], config.now_iso()
    with db.transaction(conn):
        for a in todo:
            cur = conn.execute(
                "INSERT OR IGNORE INTO milestone_awards(participant_id, milestone_key, scope, session_id, points, unlocked_on, awarded_at) "
                "VALUES(?,?,?,?,?,?,?)", (a["participant_id"], a["key"], a["scope"], a["scope_sid"], a["points"], a["unlocked_on"].isoformat(), ts))
            if cur.rowcount:
                new.append({k: a[k] for k in ("participant_id", "name", "key", "title", "scope", "points", "unlocked_on")})
                db.audit(conn, 0, "milestone_awarded", "participant", a["participant_id"],
                         {"milestone": a["key"], "points": a["points"], "session": a["scope_sid"], "unlocked_on": a["unlocked_on"].isoformat()})
    if new:
        log.info("Milestones awarded: %d", len(new))
    return new


def set_milestones_enabled(conn, on: bool, admin_id):
    with db.transaction(conn):
        db.set_setting(conn, "milestones_enabled", "1" if on else "0")
        db.audit(conn, admin_id, "milestones_on" if on else "milestones_off", "settings", "milestones_enabled", {})


def lifetime_overview(conn, session, summary, today=None):
    """(lifetime verified minutes, best streak across all sessions) for one participant."""
    st = _lifetime_stats(conn, session, [summary], today or config.today())[summary.participant_id]
    return sum(m for _, m in st["rows"]), st["best"]


def awards_for(conn, participant_id, session_id):
    """Session awards of this session plus all lifetime awards, newest first, with the definition's title."""
    return conn.execute(
        "SELECT a.*, d.title, d.kind, d.threshold FROM milestone_awards a JOIN milestone_defs d ON d.key=a.milestone_key "
        "WHERE a.participant_id=? AND a.session_id IN (?, 0) ORDER BY a.unlocked_on DESC, a.id DESC", (participant_id, session_id)).fetchall()


def unnotified_awards(conn):
    return conn.execute("SELECT a.*, d.title, p.display_name, p.telegram_user_id FROM milestone_awards a "
                        "JOIN milestone_defs d ON d.key=a.milestone_key JOIN participants p ON p.id=a.participant_id "
                        "WHERE a.notified_at IS NULL ORDER BY a.id").fetchall()


def mark_award_notified(conn, award_id):
    conn.execute("UPDATE milestone_awards SET notified_at=? WHERE id=? AND notified_at IS NULL", (config.now_iso(), award_id))


# ======================================================================= streak-freeze ledger
def sync_freeze_ledger(conn, session, summaries):
    """
    Persist freeze earnings and use. The simulation in scoring.simulate_streaks is the single authority; this ledger records
    each event once (with when it was first seen) and VOIDS (never deletes) an event that a later correction made untrue.
    The first run for a session records history silently, so an upgrade does not announce past events.
    Returns NEW events [{participant_id, name, event, date}] that should be announced.
    """
    sid, ts = session["id"], config.now_iso()
    started_key = f"freeze_ledger_started:{sid}"
    silent = db.get_setting(conn, started_key, None) is None
    existing = {}
    for r in conn.execute("SELECT * FROM streak_freeze_ledger WHERE session_id=?", (sid,)):
        existing[(r["participant_id"], r["event"], r["event_date"])] = r
    new = []
    with db.transaction(conn):
        for s in summaries:
            want = {("earned", d.isoformat()) for d in s.freezes_earned} | {("used", d.isoformat()) for d in s.freezes_used}
            for ev, d in want:
                row = existing.get((s.participant_id, ev, d))
                if row is None:
                    conn.execute("INSERT INTO streak_freeze_ledger(participant_id, session_id, event, event_date, created_at, notified_at) VALUES(?,?,?,?,?,?)",
                                 (s.participant_id, sid, ev, d, ts, ts if silent else None))
                    if not silent:
                        new.append({"participant_id": s.participant_id, "name": s.name, "event": ev, "date": date.fromisoformat(d)})
                elif row["status"] == "void":
                    conn.execute("UPDATE streak_freeze_ledger SET status='active', void_reason=NULL WHERE id=?", (row["id"],))
            for (pid, ev, d), row in existing.items():
                if pid == s.participant_id and (ev, d) not in want and row["status"] == "active":
                    conn.execute("UPDATE streak_freeze_ledger SET status='void', void_reason=? WHERE id=?",
                                 ("recalculated after a correction", row["id"]))
        if silent:
            db.set_setting(conn, started_key, ts)
    return new


def unnotified_freeze_events(conn, session_id):
    return conn.execute("SELECT l.*, p.display_name, p.telegram_user_id FROM streak_freeze_ledger l JOIN participants p ON p.id=l.participant_id "
                        "WHERE l.session_id=? AND l.notified_at IS NULL AND l.status='active' ORDER BY l.id", (session_id,)).fetchall()


def mark_freeze_notified(conn, ledger_id):
    conn.execute("UPDATE streak_freeze_ledger SET notified_at=? WHERE id=? AND notified_at IS NULL", (config.now_iso(), ledger_id))


def freeze_history(conn, participant_id, session_id):
    return conn.execute("SELECT * FROM streak_freeze_ledger WHERE participant_id=? AND session_id=? ORDER BY event_date, event", (participant_id, session_id)).fetchall()


# ======================================================================= badges + session finalisation
BADGE_NAMES = {
    "champion": "OG ACHIEVER", "top3": "TOP 3 FINISHER", "top5": "TOP 5 FINISHER", "top10": "TOP 10 FINISHER",
    "streak_champion": "STREAK CHAMPION", "most_consistent": "MOST CONSISTENT", "hours_champion": "STUDY HOURS CHAMPION",
    "milestone_collector": "MILESTONE COLLECTOR", "comeback": "COMEBACK",
}
BADGE_PRESTIGE = ["champion", "top3", "streak_champion", "hours_champion", "most_consistent", "top5", "milestone_collector", "comeback", "top10"]
BADGE_ICONS = {"champion": "★", "top3": "◆", "top5": "◇", "top10": "○", "streak_champion": "🔥", "most_consistent": "◎",
               "hours_champion": "⏱", "milestone_collector": "✦", "comeback": "↗"}


def badge_title(key, session_number):
    return f"{BADGE_NAMES[key]} — SESSION {int(session_number)}"


def _int_setting(conn, key, default):
    try:
        return int(db.get_setting(conn, key, str(default)))
    except ValueError:
        return default


def has_comeback(summary, gap, run_needed, last_day: date):
    """Transparent rule: at least `gap` consecutive missed/RED days, later followed by at least `run_needed` consecutive eligible days."""
    bad = good = 0
    seen_gap = False
    for d in sorted(summary.days):
        if d > last_day:
            break
        st = summary.days[d].status
        if st in scoring.STREAK_OK:
            good += 1
            bad = 0
            if seen_gap and good >= run_needed:
                return True
        elif st in (scoring.RED, scoring.EMPTY):
            bad += 1
            good = 0
            if bad >= gap:
                seen_gap = True
        else:  # HEALTH / PENDING: neutral, resets both counters
            bad = good = 0
    return False


def session_is_finalized(conn, session_id) -> bool:
    return conn.execute("SELECT 1 FROM session_finalized WHERE session_id=?", (session_id,)).fetchone() is not None


def finalize_session(conn, session, now=None, force=False, admin_id=0):
    """
    Freeze a finished session: final ranking, per-participant results and permanent badges. Idempotent (a second call does nothing).
    Normally waits until the last day's report deadline has passed, so results are final; `force` is for an admin request.
    Returns a summary dict, or None when it is not (yet) time or the session is already finalised.
    """
    now = now or config.now()
    sid = session["id"]
    start, end = reports.session_range(session)
    if session_is_finalized(conn, sid):
        return None
    if not force and (now.date() <= end or now < reports.report_deadline(conn, end)):
        return None
    evaluate_session(conn, session, end)  # last chance to award milestones before the numbers are frozen
    summaries = reports.build_summaries(conn, session, end)
    ranked = leaderboard.rank(summaries, "net")
    ranks = list_ranks(conn)
    ts = config.now_iso()
    by_pid = {s.participant_id: (r, s) for r, s in ranked}
    competing = {pid: (r, s) for pid, (r, s) in by_pid.items() if s.approved_reports > 0}  # a badge needs at least one verified report
    n_milestones = {r["participant_id"]: r["n"] for r in conn.execute(
        "SELECT participant_id, COUNT(*) AS n FROM milestone_awards WHERE session_id=? AND scope='session' GROUP BY participant_id", (sid,))}
    min_streak, min_days, min_ms = _int_setting(conn, "badge_min_streak", 3), _int_setting(conn, "badge_min_days", 5), _int_setting(conn, "badge_min_milestones", 3)
    gap, need = _int_setting(conn, "comeback_gap_days", 3), _int_setting(conn, "comeback_run_days", 5)
    badges = []  # (pid, key, detail)

    for pid, (r, s) in competing.items():  # placement badge: the highest tier only
        key = "champion" if r == 1 else "top3" if r <= 3 else "top5" if r <= 5 else "top10" if r <= 10 else None
        if key:
            badges.append((pid, key, f"Rank {r} with {s.net_points} points"))

    def shared(metric, minimum, key, detail):  # ties share the badge (consistent, deterministic policy)
        vals = {pid: metric(s) for pid, (_, s) in competing.items()}
        top = max(vals.values(), default=0)
        if top >= minimum and top > 0:
            for pid, v in vals.items():
                if v == top:
                    badges.append((pid, key, detail(v)))

    shared(lambda s: s.longest_streak, min_streak, "streak_champion", lambda v: f"Longest streak: {v} days")
    shared(lambda s: s.success_days + s.partial_days, min_days, "most_consistent", lambda v: f"{v} eligible (green or half green) days")
    shared(lambda s: s.verified_minutes, 60, "hours_champion", lambda v: f"{v // 60}h {v % 60:02d}m verified study")
    shared(lambda s: n_milestones.get(s.participant_id, 0), min_ms, "milestone_collector", lambda v: f"{v} session milestones")
    for pid, (_, s) in competing.items():
        if has_comeback(s, gap, need, end):
            badges.append((pid, "comeback", f"Back after {gap}+ missed days with {need}+ eligible days in a row"))

    totals = dict(participants=len(summaries), reports=sum(s.approved_reports for s in summaries),
                  minutes=sum(s.verified_minutes for s in summaries), green=sum(s.success_days for s in summaries),
                  half=sum(s.partial_days for s in summaries), red=sum(s.unsuccessful_days for s in summaries),
                  milestones=sum(n_milestones.values()), badges=len(badges))
    with db.transaction(conn):
        if session_is_finalized(conn, sid):
            return None
        for r, s in ranked:
            conn.execute(
                "INSERT OR IGNORE INTO session_results(session_id, participant_id, final_rank, net_points, gross_points, bonus_points, penalty_total, "
                "verified_minutes, longest_streak, green_days, half_days, red_days, approved_reports, questions_total, milestones, rank_key) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (sid, s.participant_id, r, s.net_points, s.gross_points, s.bonus_points, s.penalty_total, s.verified_minutes, s.longest_streak,
                 s.success_days, s.partial_days, s.unsuccessful_days, s.approved_reports, s.physics_total + s.chemistry_total + s.biology_total,
                 n_milestones.get(s.participant_id, 0), rank_for(ranks, s.net_points)["key"]))
        for pid, key, detail in badges:
            conn.execute("INSERT OR IGNORE INTO badges(participant_id, session_id, badge_key, title, detail, awarded_at) VALUES(?,?,?,?,?,?)",
                         (pid, sid, key, badge_title(key, session["session_number"]), detail, ts))
        conn.execute("INSERT INTO session_finalized(session_id, finalized_at, summary) VALUES(?,?,?)", (sid, ts, json.dumps(totals)))
        db.audit(conn, admin_id, "session_finalized", "session", sid, totals)
    log.info("Session %s finalised: %s", session["session_number"], totals)
    return totals


def due_for_finalization(conn, now=None):
    """Sessions that ended after the upgrade (`finalize_from`) and are not finalised yet."""
    now = now or config.now()
    try:
        since = date.fromisoformat(db.get_setting(conn, "finalize_from", "9999-12-31"))
    except ValueError:
        return []
    out = []
    for s in conn.execute("SELECT * FROM sessions ORDER BY end_date").fetchall():
        end = date.fromisoformat(s["end_date"])
        if not (end >= since and now.date() > end and now >= reports.report_deadline(conn, end)) or session_is_finalized(conn, s["id"]):
            continue
        autored = db.get_setting(conn, "autored_from", "")
        done = db.get_setting(conn, f"autored_done:{s['id']}", "")
        if autored and autored <= s["end_date"] and done < s["end_date"]:
            continue  # the deadline job has not processed the last day yet: never freeze results before the final penalties
        out.append(s)
    return out


def badges_by_participant(conn, participant_ids=None):
    """{participant_id: [badge rows ordered by prestige then newest session]} for display beside names."""
    out = {}
    order = {k: i for i, k in enumerate(BADGE_PRESTIGE)}
    for b in conn.execute("SELECT b.*, s.session_number FROM badges b JOIN sessions s ON s.id=b.session_id ORDER BY b.session_id DESC, b.id"):
        if participant_ids is None or b["participant_id"] in participant_ids:
            out.setdefault(b["participant_id"], []).append(b)
    for pid in out:
        out[pid].sort(key=lambda b: (order.get(b["badge_key"], 99), -b["session_number"]))
    return out


def session_results(conn, session_id):
    return conn.execute("SELECT r.*, p.display_name FROM session_results r JOIN participants p ON p.id=r.participant_id "
                        "WHERE r.session_id=? ORDER BY r.final_rank, p.display_name COLLATE NOCASE", (session_id,)).fetchall()
