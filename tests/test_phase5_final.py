"""Final Phase 5 fixes: title visibility, lifetime streaks, Telegram notices, rank boundaries, migration and restore."""
import asyncio
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from telegram.error import Forbidden, NetworkError

import achievements as ach
import config
import database as db
import dbconn
import gallery
import notices
import participant
import participants as ppl
import reports
import scheduler
import scoring
import streak_badges
import study_hours
import web
from conftest import ADMIN, approved_report
from test_e2e_handlers import USER, harness, run  # noqa: F401  (harness is a fixture)
from test_web import get

D = date
SPEC = [0, 120, 210, 320, 450, 500, 650, 850, 1100, 1400, 1750, 2150]


def at(d, hour=20):
    config.now_func = lambda: datetime(d.year, d.month, d.day, hour, 0, tzinfo=config.TZ)


def days(first, n):
    return [first + timedelta(days=i) for i in range(n)]


def attend(conn, person, session, dates, **kw):
    for d in dates:
        approved_report(conn, person, session, d, **kw)


def new_session(conn, person, start, end, number=3, base=None):
    sid = db.create_session(conn, f"S{number}", number, "G", start, end, copy_rules_from=(base or db.get_active_session(conn))["id"], make_active=True)
    ppl.enroll(conn, sid, person["id"])
    return db.get_session(conn, sid)


def life(conn, person, today):
    return reports.lifetime_streaks(conn, today)[person["id"]]


class FakeBot:
    def __init__(self, error=None):
        self.error, self.sent = error, []

    async def send_message(self, chat_id, text, **kw):
        if self.error:
            raise self.error
        self.sent.append((chat_id, text))


def notify(conn, bot):
    conn.execute("DELETE FROM bot_settings WHERE key='notices_fp'")  # these tests write rows directly, so force a re-check
    return asyncio.run(notices.run(conn, bot))


# ------------------------------------------------------------------ lifetime streak
def test_lifetime_streak_crosses_contiguous_sessions_and_session_streak_is_unchanged(conn, session, alice):
    at(D(2026, 12, 15))
    attend(conn, alice, session, days(D(2026, 11, 1), 30))
    s3 = new_session(conn, alice, "2026-12-01", "2026-12-31")
    attend(conn, alice, s3, days(D(2026, 12, 1), 15))
    lt = life(conn, alice, D(2026, 12, 15))
    assert (lt.current, lt.longest, lt.uncovered_days) == (45, 45, 0) and lt.reached[45] == D(2026, 12, 15)
    assert reports.get_summary(conn, session, alice["id"], D(2026, 12, 15)).longest_streak == 30
    assert reports.get_summary(conn, s3, alice["id"], D(2026, 12, 15)).current_streak == 15
    data = streak_badges.for_participant(conn, s3, reports.get_summary(conn, s3, alice["id"], D(2026, 12, 15)), D(2026, 12, 15))
    assert data["items"][5]["title"] == "Relentless" and data["items"][5]["unlocked_on"] == D(2026, 12, 15)
    assert data["session_current"] == 15 and data["current"] == 45


def test_a_gap_between_sessions_is_never_bridged(conn, session, alice):
    at(D(2026, 12, 12))
    attend(conn, alice, session, days(D(2026, 11, 21), 10))
    s3 = new_session(conn, alice, "2026-12-03", "2026-12-31")  # 1 and 2 December belong to no session
    attend(conn, alice, s3, days(D(2026, 12, 3), 10))
    lt = life(conn, alice, D(2026, 12, 12))
    assert (lt.current, lt.longest, lt.uncovered_days) == (10, 10, 2)
    assert "no record" in participant._titles_text(conn, s3, reports.get_summary(conn, s3, alice["id"], D(2026, 12, 12)))


def test_a_session_the_person_did_not_join_breaks_the_chain(conn, session, alice):
    at(D(2027, 1, 5))
    attend(conn, alice, session, days(D(2026, 11, 21), 10))
    db.create_session(conn, "Skipped", 3, "G", "2026-12-01", "2026-12-31", copy_rules_from=session["id"])
    s4 = new_session(conn, alice, "2027-01-01", "2027-01-31", number=4, base=session)
    attend(conn, alice, s4, days(D(2027, 1, 1), 5))
    assert life(conn, alice, D(2027, 1, 5)).longest == 10


def test_missed_health_pending_and_today(conn, session, alice):
    attend(conn, alice, session, days(D(2026, 11, 1), 3))
    at(D(2026, 11, 4))
    assert life(conn, alice, D(2026, 11, 4)).current == 3  # today is still undecided
    at(D(2026, 11, 5), hour=8)
    assert life(conn, alice, D(2026, 11, 5)).current == 3  # yesterday is open until the deadline
    at(D(2026, 11, 5), hour=12)
    assert life(conn, alice, D(2026, 11, 5)).current == 0  # missed
    conn.execute("INSERT INTO day_status VALUES(?,?,?,?,?,?,?)", (alice["id"], session["id"], "2026-11-04", scoring.HEALTH, ADMIN, "ill", "x"))
    assert life(conn, alice, D(2026, 11, 5)).current == 3  # a health excuse neither counts nor breaks
    conn.execute("UPDATE day_status SET status='GREEN'")
    assert life(conn, alice, D(2026, 11, 5)).current == 4  # an admin override counts
    reports.submit_report(conn, alice, session, D(2026, 11, 5),
                          dict(independent_minutes=480, exercise_count=0, physics_q=0, chemistry_q=0, biology_q=0), 1001)
    assert life(conn, alice, D(2026, 11, 5)).current == 4  # pending adds nothing and breaks nothing


def test_session_freeze_protects_the_lifetime_chain_but_not_two_misses(conn, session, alice):
    attend(conn, alice, session, days(D(2026, 11, 1), 7) + [D(2026, 11, 9)])
    conn.execute("INSERT OR REPLACE INTO bot_settings VALUES('freeze_from', '2026-11-01')")
    at(D(2026, 11, 9))
    summary = reports.get_summary(conn, session, alice["id"], D(2026, 11, 9))
    assert summary.freezes_used == (D(2026, 11, 8),)
    lt = life(conn, alice, D(2026, 11, 9))
    assert lt.current == summary.current_streak == 8
    at(D(2026, 11, 13))
    assert life(conn, alice, D(2026, 11, 13)).current == 0


def test_lifetime_milestone_crossing_sessions_is_awarded_exactly_once(conn, session, alice):
    at(D(2026, 12, 30))
    attend(conn, alice, session, days(D(2026, 11, 1), 30), indep=60)
    s3 = new_session(conn, alice, "2026-12-01", "2026-12-31")
    attend(conn, alice, s3, days(D(2026, 12, 1), 30), indep=60)
    new = ach.evaluate_session(conn, s3, D(2026, 12, 30))
    assert [a["unlocked_on"] for a in new if a["key"] == "l_streak_60"] == [D(2026, 12, 30)]
    assert not [a for a in ach.evaluate_session(conn, s3, D(2026, 12, 30)) if a["scope"] == "lifetime"]
    assert "s_streak_50" not in {a["key"] for a in new}  # session milestones still restart
    assert conn.execute("SELECT COUNT(*) FROM milestone_awards WHERE milestone_key='l_streak_60'").fetchone()[0] == 1


# ------------------------------------------------------------------ visibility
def test_gallery_lists_every_title_with_state_progress_and_viewer(conn, session, alice, bob):
    attend(conn, alice, session, days(D(2026, 11, 1), 5), indep=150)  # 12h 30m, streak 5
    before = conn.execute("SELECT COUNT(*) FROM milestone_awards").fetchone()[0]
    t = gallery.titles(conn, D(2026, 11, 5), bob["id"])
    assert [i["title"] for i in t["hours"]] == [n for _, n in study_hours.LADDER]
    assert [i["title"] for i in t["streaks"]] == [n for _, n in streak_badges.LADDER]
    assert all(i["description"] for i in t["hours"] + t["streaks"])
    first, second = t["hours"][0], t["hours"][1]
    assert first["state"] == "got" and first["holders"] == 1 and first["you"].startswith("You: 0h")
    assert second["state"] == "locked" and second["pct"] == 50 and "Alice" in second["status"]
    assert t["streaks"][1]["state"] == "locked" and "5 of 7 days" in t["streaks"][1]["status"]
    assert conn.execute("SELECT COUNT(*) FROM milestone_awards").fetchone()[0] == before  # viewing awards nothing


def test_web_gallery_page_shows_all_titles_and_keeps_scopes_apart(tmp_path, monkeypatch):
    path, backups = tmp_path / "w.db", tmp_path / "bk"
    c = db.open_database(path, backups)
    monkeypatch.setattr(web, "CACHE_SECONDS", 0)
    cfg = config.Config(bot_token="", admin_ids=frozenset({ADMIN}), db_path=path, backup_dir=backups, log_level="INFO",
                        font_path="", run_mode="web", port=0, web_admin_password="pw", web_secret="s")
    server = web.WebServer(("127.0.0.1", 0), cfg)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        status, html = get(f"http://127.0.0.1:{server.server_address[1]}/gallery")[:2]
    finally:
        server.shutdown()
        server.server_close()
        c.close()
    html = html.decode() if isinstance(html, bytes) else html
    assert status == 200
    for _, title in study_hours.LADDER + streak_badges.LADDER:
        assert title in html
    assert html.count('class="hr-card locked"') == 10 and html.count('class="sa-card locked"') == 10
    assert "This session (bonus points)" in html and "Lifetime (permanent badges)" in html
    assert "data-hours" not in html and "data-streaks" not in html  # no personal unlock toasts on a community page


def test_achievements_command_lists_every_title(harness, conn, session):  # noqa: F811
    h = harness
    person = ppl.register(conn, "Cmd", "dummy", session["id"], telegram_user_id=USER)
    attend(conn, person, session, days(D(2026, 11, 1), 3), indep=240)
    run(h, h.text(USER, "/achievements"))
    text = "\n".join(h.sent_to(USER))
    for _, title in study_hours.LADDER + streak_badges.LADDER:
        assert title in text
    assert "✅" in text and "🔒" in text and all(len(m) <= 4096 for m in h.sent_to(USER))


# ------------------------------------------------------------------ Telegram notices
def test_first_run_is_silent_then_each_notice_is_sent_once(conn, session, alice):
    attend(conn, alice, session, days(D(2026, 11, 1), 3))
    bot = FakeBot()
    assert notify(conn, bot) == 0 and bot.sent == []  # history is not announced
    attend(conn, alice, session, days(D(2026, 11, 4), 7))  # ten days in all
    assert notify(conn, bot) == 1
    chat, text = bot.sent[0]
    assert chat == 1001 and "Rank up" in text and "Getting Serious" in text and "Consistency" in text and "First Spark" not in text
    assert notify(conn, bot) == 0 and len(bot.sent) == 1


def test_rank_lost_and_regained_is_not_repeated(conn, session, alice):
    bot = FakeBot()
    notify(conn, bot)
    attend(conn, alice, session, days(D(2026, 11, 1), 10))
    notify(conn, bot)
    conn.execute("UPDATE rank_defs SET min_points=100000 WHERE sort_order>0 AND min_points<100000 AND key='transcendent'")
    for amount in (-100, 100):
        conn.execute("INSERT INTO point_adjustments(participant_id, session_id, amount, reason, admin_id, effective_date, created_at) "
                     "VALUES(?,?,?,?,?,?,?)", (alice["id"], session["id"], amount, "t", ADMIN, "2026-11-10", "x"))
        notify(conn, bot)
    assert sum("Rank up" in t for _, t in bot.sent) == 1


@pytest.mark.parametrize("error,status", [(Forbidden("blocked"), "refused"), (NetworkError("down"), "error"), (RuntimeError("boom"), "error")])
def test_delivery_failures_are_contained_and_not_repeated(conn, session, alice, error, status):
    notify(conn, FakeBot())
    attend(conn, alice, session, days(D(2026, 11, 1), 3))
    points = reports.get_summary(conn, session, alice["id"]).net_points
    assert notify(conn, FakeBot(error)) == 0
    assert {r[0] for r in conn.execute("SELECT status FROM reminders_sent WHERE key LIKE 'title-%'")} == {status}
    conn.execute("DELETE FROM reminders_sent WHERE status='blocked'")  # what /start does
    ok = FakeBot()
    assert notify(conn, ok) == 0 and ok.sent == []
    assert reports.get_summary(conn, session, alice["id"]).net_points == points


def test_a_crashing_notice_job_does_not_stop_the_scheduler(conn, session, alice, monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(notices, "run", boom)
    attend(conn, alice, session, days(D(2026, 11, 1), 5))

    class App:
        bot_data = {"conn": conn, "cfg": type("C", (), {"admin_ids": frozenset()})()}

    asyncio.run(scheduler.tick(type("Ctx", (), {"application": App, "bot": FakeBot()})()))
    assert conn.execute("SELECT COUNT(*) FROM milestone_awards").fetchone()[0] > 0


def test_achievement_job_works_with_no_active_session(conn, session):
    conn.execute("UPDATE sessions SET is_active=0")
    assert asyncio.run(scheduler.run_achievement_jobs(conn, FakeBot(), []))["freezes"] == 0


# ------------------------------------------------------------------ ranks
@pytest.mark.parametrize("index", range(1, 12))
def test_rank_boundaries(conn, index):
    ranks = ach.list_ranks(conn)
    assert [r["min_points"] for r in ranks] == SPEC
    assert ach.rank_for(ranks, SPEC[index] - 1)["key"] == ranks[index - 1]["key"]
    assert ach.rank_for(ranks, SPEC[index])["key"] == ranks[index]["key"]


def test_documented_setrank_order_moves_an_old_ladder_to_the_specification(conn, session, alice):
    for key, pts in (("disciplined", 40), ("warrior", 100), ("elite", 180), ("legend", 260), ("arcane", 340)):
        conn.execute("UPDATE rank_defs SET min_points=? WHERE key=?", (pts, key))
    attend(conn, alice, session, days(D(2026, 11, 1), 4))
    points = reports.get_summary(conn, session, alice["id"]).net_points
    for key, pts in (("arcane", 500), ("legend", 450), ("elite", 320), ("warrior", 210), ("disciplined", 120)):
        ach.set_rank_points(conn, key, pts, ADMIN)  # each step must pass validation on its own
    assert [r["min_points"] for r in ach.list_ranks(conn)] == SPEC
    assert reports.get_summary(conn, session, alice["id"]).net_points == points


# ------------------------------------------------------------------ migration, backup, restore
def test_v5_backup_migrates_and_can_be_restored_for_rollback(tmp_path):
    path, backups = tmp_path / "old.db", tmp_path / "bk"
    c = db.connect(path)
    db.migrate(c, backups, db.MIGRATIONS[:5])
    s = db.get_active_session(c)
    p = ppl.register(c, "Old", "dummy", s["id"], telegram_user_id=9)
    attend(c, p, s, days(D(2026, 11, 1), 5))

    def rows():
        return {t: sorted(repr(tuple(r)) for r in c.execute(f"SELECT * FROM {t}"))
                for t in ("sessions", "participants", "session_members", "daily_reports", "penalties", "audit_log")}
    before = rows()
    assert db.migrate(c, backups) == 6 and rows() == before
    saved = next(iter(backups.glob("*pre-migration-v5*")))
    attend(c, p, s, [D(2026, 11, 6)])  # made after the upgrade: a restore discards it
    res = dbconn.restore_from_sqlite(c, saved, force=True, snapshot_dir=tmp_path / "snap")
    assert db.schema_version(c) == 5 and rows() == before and Path(res["snapshot"]).exists()
    c.close()


def test_ranks_page_profile_leaderboard_and_bot_use_the_same_thresholds(tmp_path, monkeypatch):
    path = tmp_path / "r.db"
    c = db.open_database(path, tmp_path / "bk")
    s = db.get_active_session(c)
    p = ppl.register(c, "Edge", "dummy", s["id"], telegram_user_id=1)
    c.execute("INSERT INTO point_adjustments(participant_id, session_id, amount, reason, admin_id, effective_date, created_at) "
              "VALUES(?,?,120,'edge',?,?,'x')", (p["id"], s["id"], ADMIN, "2026-11-10"))
    monkeypatch.setattr(web, "CACHE_SECONDS", 0)
    cfg = config.Config(bot_token="", admin_ids=frozenset({ADMIN}), db_path=path, backup_dir=tmp_path / "bk", log_level="INFO",
                        font_path="", run_mode="web", port=0, web_admin_password="pw", web_secret="s")
    server = web.WebServer(("127.0.0.1", 0), cfg)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        pages = {u: str(get(base + u)[1]) for u in ("/ranks", "/leaderboard", f"/participant/{p['id']}")}
    finally:
        server.shutdown()
        server.server_close()
    for points in SPEC[1:]:
        assert f'<div class="num">{points}+ points</div>' in pages["/ranks"]
    assert 'title="Rank: Disciplined"' in pages["/leaderboard"]
    assert 'data-name="Disciplined"' in pages[f"/participant/{p['id']}"]
    assert participant.achievements.rank_for(ach.list_ranks(c), 119)["name"] == "Initiate"
    c.close()


def test_changing_thresholds_sends_nothing_and_does_not_hide_a_later_rank_up(conn, session, alice):
    conn.execute("UPDATE rank_defs SET min_points=40 WHERE key='disciplined'")
    bot = FakeBot()
    attend(conn, alice, session, days(D(2026, 11, 1), 4))  # about 52 points: Disciplined on the old ladder
    notify(conn, bot)
    ach.set_rank_points(conn, "disciplined", 120, ADMIN)
    assert notify(conn, bot) == 0 and bot.sent == []
    attend(conn, alice, session, days(D(2026, 11, 5), 6))
    notify(conn, bot)
    assert "Rank up: you are now <b>Disciplined</b>" in bot.sent[-1][1]
