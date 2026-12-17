"""gallery.py - data for the public Achievement Gallery: badge holders, milestone rarity and the most recent unlocks. Read-only."""
import achievements as ach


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
