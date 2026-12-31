from datetime import date, timedelta

import database as db
import reports
import streak_badges as sb
import web_streaks
from conftest import approved_report

SPEC = [(3, "First Spark"), (7, "Consistency"), (14, "Unbreakable"), (21, "Iron Discipline"), (30, "Monthly Warrior"),
        (45, "Relentless"), (60, "Unstoppable"), (90, "Immortal Streak"), (120, "Eternal Discipline"), (365, "Year of Discipline")]


def _reached(n, start=date(2026, 11, 1)):
    return {i: start + timedelta(days=i - 1) for i in range(1, n + 1)}


def _data(conn, session, person, today=date(2026, 11, 10)):
    return sb.for_participant(conn, session, reports.get_summary(conn, session, person["id"], today), today)


def test_ladder_matches_the_specification_and_every_badge_is_distinct():
    assert list(sb.LADDER) == SPEC
    for part in (0, 2, 3):  # colour, outline, emblem
        assert len({b[part] for b in web_streaks.BADGES}) == 10


def _life(current, reached, runs):
    return reports.Lifetime(current=current, longest=max(reached, default=0), reached=reached, runs=runs)


def test_unlocks_on_the_exact_day_and_shows_progress():
    assert sb.evaluate(_life(2, _reached(2), []), 1, 2)["count"] == 0
    d = sb.evaluate(_life(3, _reached(3), [(1, 1, _reached(3))]), 1, 3)
    assert d["count"] == 1 and d["items"][0]["unlocked_on"] == date(2026, 11, 3)
    assert d["next"]["title"] == "Consistency" and d["next"]["pct"] == 42 and d["next"]["have"] == 3


def test_a_new_session_keeps_lifetime_unlocks_and_history_without_repeating_them():
    runs = [(1, 1, _reached(7)), (2, 2, _reached(3, date(2026, 12, 1)))]
    d = sb.evaluate(_life(3, _reached(7), runs), 2, 3)
    assert d["count"] == 2  # each achievement once, however many sessions reached it
    spark, week = d["items"][0], d["items"][1]
    assert spark["unlocked_on"] == date(2026, 11, 3) and [h["number"] for h in spark["history"]] == [1, 2]
    assert week["here_on"] is None and week["pct"] == 100


def test_titles_longer_than_one_session_are_reachable_across_sessions():
    d = sb.evaluate(_life(45, _reached(45), [(1, 1, _reached(30))]), 1, 14)
    assert d["count"] == 6 and d["items"][5]["unlocked_on"] and d["items"][5]["history"] == []
    html = web_streaks.section(d, 1)
    assert "Reached across sessions" in html and "cannot be reached" not in html


def test_uses_existing_streaks_and_survives_a_new_session(conn, session, alice):
    for day in range(1, 8):
        approved_report(conn, alice, session, date(2026, 11, day))
    before = conn.execute("SELECT COUNT(*) FROM milestone_awards").fetchone()[0]
    assert _data(conn, session, alice)["count"] == 2
    sid = db.create_session(conn, "WINTER ARC", 9, "G", "2026-12-01", "2026-12-31", copy_rules_from=session["id"], make_active=True)
    conn.execute("INSERT INTO session_members(session_id, participant_id, enrolled_at, is_active) VALUES(?,?,?,1)",
                 (sid, alice["id"], "2026-12-01T08:00:00+05:30"))
    d = _data(conn, db.get_session(conn, sid), alice, date(2026, 12, 1))
    assert d["count"] == 2 and d["current"] == 0 and d["items"][1]["history"][0]["number"] == session["session_number"]
    assert conn.execute("SELECT COUNT(*) FROM milestone_awards").fetchone()[0] == before
    assert db.schema_version(conn) == 6
