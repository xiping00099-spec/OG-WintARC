from datetime import date

import database as db
import study_hours as sh
import web_hours
from conftest import approved_report

SPEC = [(10, "First Steps"), (25, "Getting Serious"), (50, "Consistent"), (100, "Dedicated"), (200, "Scholar"),
        (350, "Expert"), (500, "Master"), (750, "Grandmaster"), (1000, "Academic Titan"), (1500, "Legendary Scholar")]


def test_ladder_matches_the_specification_and_every_badge_is_distinct():
    assert list(sh.LADDER) == SPEC
    assert len(web_hours._GLYPHS) == len(set(web_hours._GLYPHS)) == 10


def test_unlocks_at_the_exact_minute():
    assert sh.evaluate([("2026-11-01", 599)])["count"] == 0
    got = sh.evaluate([("2026-11-01", 599), ("2026-11-02", 1)])
    assert got["count"] == 1 and got["items"][0]["unlocked_on"] == date(2026, 11, 2)
    assert got["next"]["title"] == "Getting Serious" and got["next"]["remaining"] == 15 * 60 and got["next"]["pct"] == 40


def test_one_day_can_cross_several_and_the_ladder_completes():
    assert sh.evaluate([("2026-11-01", 50 * 60)])["count"] == 3
    done = sh.evaluate([("2026-11-01", 1600 * 60)])
    assert done["count"] == 10 and done["next"] is None
    assert "Every study-hour achievement is yours" in web_hours.section(done, 1)


def test_empty_state_shows_hours_remaining():
    html = web_hours.section(sh.evaluate([]), 7)
    assert "10h 00m</b> to go" in html and html.count('class="hr-card ') == 10 and "Replay" not in html


def test_counts_only_approved_reports_and_writes_nothing(conn, session, alice):
    approved_report(conn, alice, session, date(2026, 11, 8), indep=11 * 60)
    before = conn.execute("SELECT COUNT(*) FROM milestone_awards").fetchone()[0]
    assert sh.for_participant(conn, alice["id"])["count"] == 1
    conn.execute("UPDATE daily_reports SET status='rejected'")
    assert sh.for_participant(conn, alice["id"])["count"] == 0
    assert conn.execute("SELECT COUNT(*) FROM milestone_awards").fetchone()[0] == before
    assert db.schema_version(conn) == 6
