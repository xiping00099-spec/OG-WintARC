"""
streak_badges.py - the ten streak achievements (Phase 5, part 6). Read-only and DERIVED.

* Unlocking and progress use the LIFETIME consecutive-day streak (reports.lifetime_streaks): it carries across sessions that
  follow each other without an uncovered day. A new session never removes an unlock.
* Session history: every session whose OWN streak reached that length, with the date. Session streaks are unchanged.
Nothing here defines streak rules: they are all in scoring.py. The bonus-point milestones in `milestone_defs` are separate.
"""
import reports

LADDER = (  # (days, title)
    (3, "First Spark"), (7, "Consistency"), (14, "Unbreakable"), (21, "Iron Discipline"), (30, "Monthly Warrior"),
    (45, "Relentless"), (60, "Unstoppable"), (90, "Immortal Streak"), (120, "Eternal Discipline"), (365, "Year of Discipline"),
)


def describe(days):
    return f"Keep a streak of {days} consecutive days, counted across sessions."


def evaluate(life, this_session, session_current):
    """`life` = reports.Lifetime for one participant; `session_current` = the current streak inside `this_session`."""
    items = []
    for days, title in LADDER:
        history = [{"session_id": sid, "number": number, "date": reached[days]}
                   for sid, number, reached in life.runs if days in reached]
        first = life.reached.get(days)
        here = next((h["date"] for h in history if h["session_id"] == this_session), None)
        have = min(life.current, days)
        items.append({"days": days, "title": title, "unlocked_on": first, "here_on": here, "history": history,
                      "have": have, "pct": 100 if first else have * 100 // days})
    return {"items": items, "count": sum(1 for i in items if i["unlocked_on"]), "current": life.current,
            "longest": life.longest, "session_current": session_current, "uncovered_days": life.uncovered_days,
            "next": next((i for i in items if not i["unlocked_on"]), None)}


def for_participant(conn, session, summary, today):
    """`summary` is this participant's already-built summary for `session`; other sessions are built from the database."""
    pid = summary.participant_id
    life = reports.lifetime_streaks(conn, today, {session["id"]: [summary]}, {pid}).get(pid) or reports.Lifetime()
    return evaluate(life, session["id"], summary.current_streak)
