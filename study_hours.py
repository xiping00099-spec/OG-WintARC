"""
study_hours.py - the lifetime study-hour achievements (Phase 5, part 5). Read-only and DERIVED from approved reports.

No points, no table, no migration: unlocking is a pure function of verified minutes across all sessions, so a corrected
report corrects the ladder too. The bonus-point milestones in `milestone_defs` are a separate, unchanged system.
"""
from datetime import date

LADDER = (  # (hours, title)
    (10, "First Steps"), (25, "Getting Serious"), (50, "Consistent"), (100, "Dedicated"), (200, "Scholar"),
    (350, "Expert"), (500, "Master"), (750, "Grandmaster"), (1000, "Academic Titan"), (1500, "Legendary Scholar"),
)


def evaluate(rows):
    """`rows` = [(iso_date, verified_minutes)] oldest first. Returns totals, one item per milestone and the next target."""
    total, items, i = 0, [], 0
    unlocked = {}
    for day, minutes in rows:
        total += minutes
        while i < len(LADDER) and total >= LADDER[i][0] * 60:
            unlocked[LADDER[i][0]] = date.fromisoformat(day)
            i += 1
    for hours, title in LADDER:
        need = hours * 60
        items.append({"hours": hours, "title": title, "unlocked_on": unlocked.get(hours),
                      "remaining": max(0, need - total), "pct": min(100, total * 100 // need)})
    nxt = items[i] if i < len(items) else None
    return {"total": total, "items": items, "count": i, "next": nxt}


def describe(hours):
    return f"Study {hours:,} verified hours in total, across every session."


def for_all(conn):
    """{participant_id: evaluate(...)} for everyone with at least one approved report (one query)."""
    rows = {}
    for r in conn.execute("SELECT participant_id, report_date, independent_minutes, school_minutes FROM daily_reports "
                          "WHERE status='approved' ORDER BY report_date"):
        rows.setdefault(r["participant_id"], []).append((r["report_date"], r["independent_minutes"] + r["school_minutes"]))
    return {pid: evaluate(v) for pid, v in rows.items()}


def for_participant(conn, participant_id):
    rows = conn.execute("SELECT report_date, independent_minutes, school_minutes FROM daily_reports "
                        "WHERE participant_id=? AND status='approved' ORDER BY report_date", (participant_id,)).fetchall()
    return evaluate([(r["report_date"], r["independent_minutes"] + r["school_minutes"]) for r in rows])
