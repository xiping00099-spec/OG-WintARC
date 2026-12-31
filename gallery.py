"""gallery.py - data for the public Achievement Gallery: badge holders, milestone rarity and the most recent unlocks. Read-only."""
import achievements as ach
import reports
import streak_badges
import study_hours
from utils import fmt_minutes


def overview(conn, session, today, recent_limit=20):
    members = conn.execute("SELECT p.id, p.display_name FROM session_members m JOIN participants p ON p.id=m.participant_id "
                           "WHERE m.session_id=? AND m.is_active=1 AND p.is_active=1", (session["id"],)).fetchall()
    names = {m["id"]: m["display_name"] for m in members}
    n = len(names)
    # ---- badge hall: every badge ever awarded, grouped by kind, most prestigious first
    order = {k: i for i, k in enumerate(ach.BADGE_PRESTIGE)}
    groups = {}
    for b in conn.execute("SELECT b.*, s.session_number, p.display_name FROM badges b JOIN sessions s ON s.id=b.session_id "
                          "JOIN participants p ON p.id=b.participant_id ORDER BY s.session_number DESC, b.id"):
        groups.setdefault(b["badge_key"], []).append({"pid": b["participant_id"], "name": b["display_name"], "session": b["session_number"], "detail": b["detail"] or ""})
    hall = [{"key": k, "label": ach.BADGE_NAMES.get(k, k), "holders": groups[k]} for k in sorted(groups, key=lambda k: order.get(k, 99))]
    # ---- rarity of every active milestone
    rarity = []
    for d in ach.list_defs(conn, only_active=True):
        if d["scope"] == "session":
            held = conn.execute("SELECT COUNT(DISTINCT participant_id) FROM milestone_awards WHERE milestone_key=? AND session_id=?", (d["key"], session["id"])).fetchone()[0]
        else:
            held = conn.execute("SELECT COUNT(DISTINCT participant_id) FROM milestone_awards WHERE milestone_key=?", (d["key"],)).fetchone()[0]
        rarity.append({"key": d["key"], "title": d["title"], "scope": d["scope"], "held": held, "of": max(n, held), "points": d["bonus_points"] if d["scope"] == "session" else 0,
                       "pct": round(100 * held / max(n, held, 1))})
    # ---- latest unlocks (all scopes), newest first
    recent = conn.execute("SELECT a.participant_id AS pid, p.display_name AS name, d.title, a.points, a.scope, a.unlocked_on FROM milestone_awards a "
                          "JOIN milestone_defs d ON d.key=a.milestone_key JOIN participants p ON p.id=a.participant_id "
                          "WHERE p.is_active=1 ORDER BY a.unlocked_on DESC, a.id DESC LIMIT ?", (recent_limit,)).fetchall()
    total_badges = sum(len(g["holders"]) for g in hall)
    total_ms = conn.execute("SELECT COUNT(*) FROM milestone_awards").fetchone()[0]
    achievers = conn.execute("SELECT COUNT(DISTINCT participant_id) FROM (SELECT participant_id FROM milestone_awards UNION SELECT participant_id FROM badges)").fetchone()[0]
    return {"hall": hall, "rarity": rarity, "recent": [dict(r) for r in recent], "totals": {"badges": total_badges, "milestones": total_ms, "achievers": achievers, "members": n}}


def titles(conn, today, viewer_id=None, known=None):
    """
    Every study-hour and streak title with its community state, for the Gallery. Lifetime titles only, derived on each view
    (no award rows, so nothing can be awarded twice). Locked titles show the closest participant's progress; a logged-in
    viewer also sees their own.
    """
    names = {r["id"]: r["display_name"] for r in conn.execute("SELECT id, display_name FROM participants WHERE is_active=1")}
    hours = study_hours.for_all(conn)
    life = reports.lifetime_streaks(conn, today, known)

    def build(ladder, describe, got, value, shown):
        out = []
        for i, (need, title) in enumerate(ladder):
            holders = [pid for pid in names if got(pid, i, need)]
            best = max(names, key=lambda pid: (value(pid), -pid), default=None)
            top = min(value(best), need) if best is not None else 0
            if holders:
                status, pct, state = f"Unlocked by {len(holders)} of {len(names)}", 100, "got"
            else:
                status = f"Locked · closest: {names[best]}, {shown(top, need)}" if top else "Locked · no progress yet"
                pct, state = top * 100 // need, "locked"
            you = ""
            if viewer_id in names:
                you = "You: unlocked" if viewer_id in holders else f"You: {shown(min(value(viewer_id), need), need)}"
            out.append({"title": title, "need": need, "description": describe(need), "holders": len(holders),
                        "status": status, "pct": pct, "state": state, "you": you})
        return out

    return {
        "hours": build([(h * 60, t) for h, t in study_hours.LADDER], lambda m: study_hours.describe(m // 60),
                       lambda pid, i, need: pid in hours and hours[pid]["items"][i]["unlocked_on"] is not None,
                       lambda pid: hours[pid]["total"] if pid in hours else 0,
                       lambda have, need: f"{fmt_minutes(have)} of {need // 60:,}h"),
        "streaks": build(streak_badges.LADDER, streak_badges.describe,
                         lambda pid, i, need: pid in life and need in life[pid].reached,
                         lambda pid: life[pid].current if pid in life else 0,
                         lambda have, need: f"{have} of {need} days in a row"),
    }
