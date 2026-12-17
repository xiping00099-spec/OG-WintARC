"""Phase 4 (4): integrity and backup monitoring."""
import asyncio
import gzip
import json
import os
from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest

import config
import database as db
import dbconn
import integrity
import participants as ppl
import rankhistory
import scheduler
from conftest import ADMIN, FAKE_NOW, approved_report
from test_phase3_web import _fresh, call, form, site  # noqa: F401
from test_phase3_bot import _fresh_limiter  # noqa: F401
from test_e2e_handlers import USER, harness, run as hrun  # noqa: F401

NOW = datetime(2026, 11, 10, 12, 0, tzinfo=config.TZ)


@pytest.fixture
def env(conn, session, tmp_path):
    config.now_func = lambda: NOW
    for i, name in enumerate(["Aki", "Yuki", "Ren"]):
        p = ppl.register(conn, name, "dummy", session["id"], telegram_user_id=900 + i)
        for d in range(1, 6):
            approved_report(conn, p, session, date(2026, 11, d))
    cfg = config.Config(bot_token="", admin_ids=frozenset({ADMIN}), db_path=tmp_path / "t.db", backup_dir=tmp_path / "bk", log_level="INFO", font_path="",
                        run_mode="all", port=0, web_admin_password="", web_secret="")
    cfg.backup_dir.mkdir()
    return type("E", (), {"conn": conn, "cfg": cfg, "session": session})


def make_backup(env, name="winter-arc-backup-x.db.gz"):
    raw = db.backup_database(env.conn, env.cfg.backup_dir, "manual")
    gz = env.cfg.backup_dir / name
    with open(raw, "rb") as s, gzip.open(gz, "wb") as d:
        d.write(s.read())
    return gz


def healthy(env):
    make_backup(env)
    integrity.beat(env.conn, NOW)
    db.set_setting(env.conn, "offsite_backup_last_ok", (NOW - timedelta(hours=3)).isoformat(timespec="seconds"))
    integrity.record_run(env.conn, [], integrity.counts(env.conn), NOW)       # baseline of record counts


def by_key(checks):
    return {c["key"]: c for c in checks}


def test_everything_healthy(env):
    healthy(env)
    checks, counts = integrity.run_checks(env.conn, env.cfg, now=NOW)
    assert [c["status"] for c in checks if c["status"] != "ok"] == [], [c for c in checks if c["status"] != "ok"]
    assert integrity.overall(checks) == "ok" and counts["participants"] == 3 and by_key(checks)["scoring"]["detail"].endswith("all 3 participants.")


def test_fresh_install_warns_about_missing_backup_and_heartbeat(env):
    k = by_key(integrity.run_checks(env.conn, env.cfg, now=NOW)[0])
    assert k["offsite"]["status"] == "warn" and k["backup_verify"]["status"] == "warn" and k["heartbeat"]["status"] == "warn"
    assert k["db_integrity"]["status"] == "ok" and k["schema"]["status"] == "ok" and k["foreign_keys"]["status"] == "ok"


def test_scoring_mismatch_is_a_failure(env, monkeypatch):
    real = rankhistory.build

    def skewed(*a, **kw):
        h = real(*a, **kw)
        pid = next(iter(h.cum))
        h.cum[pid][-1] += 1
        return h
    monkeypatch.setattr(rankhistory, "build", skewed)
    c = by_key(integrity.run_checks(env.conn, env.cfg, now=NOW)[0])["scoring"]
    assert c["status"] == "fail" and "differ from the leaderboard" in c["detail"]


def test_orphans_are_reported(env):
    env.conn.execute("PRAGMA foreign_keys=OFF")
    env.conn.execute("INSERT INTO penalties(participant_id, session_id, penalty_date, kind, amount, reason, admin_id, created_at) VALUES(9999, ?, '2026-11-02', 'wasted', 5, 'x', 1, '2026-11-02T10:00:00+05:30')", (env.session["id"],))
    env.conn.execute("PRAGMA foreign_keys=ON")
    k = by_key(integrity.run_checks(env.conn, env.cfg, now=NOW)[0])
    assert k["orphans"]["status"] == "warn" and "1 penalties without a participant" in k["orphans"]["detail"]
    assert k["foreign_keys"]["status"] == "fail"


def test_database_check_fails_when_sqlite_reports_damage():
    class Bad:
        def execute(self, sql):
            return type("R", (), {"fetchall": lambda s: [("row 7 missing from index x",)]})()
    c = integrity.check_database(Bad())
    assert c["status"] == "fail" and "row 7 missing" in c["detail"]

    class Unsupported:
        def execute(self, sql):
            raise RuntimeError("no such pragma")
    assert integrity.check_database(Unsupported())["status"] == "warn"


def test_data_loss_watch_and_ack(env):
    healthy(env)
    env.conn.execute("PRAGMA foreign_keys=OFF")                                 # a wiped disk does not respect constraints
    env.conn.execute("DELETE FROM daily_reports WHERE report_date='2026-11-05'")
    checks, new = integrity.run_checks(env.conn, env.cfg, now=NOW)
    loss = by_key(checks)["data_loss"]
    assert loss["status"] == "warn" and "daily_reports: 15 → 12" in loss["detail"] and new is None      # baseline must NOT move on a loss
    integrity.record_run(env.conn, checks, new, NOW)
    assert by_key(integrity.run_checks(env.conn, env.cfg, now=NOW)[0])["data_loss"]["status"] == "warn"  # still flagged next time
    integrity.ack(env.conn, ADMIN)
    assert by_key(integrity.run_checks(env.conn, env.cfg, now=NOW)[0])["data_loss"]["status"] == "ok"
    assert env.conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='integrity_ack'").fetchone()[0] == 1


def test_wiped_database_is_a_failure_with_instructions(env):
    healthy(env)
    env.conn.execute("PRAGMA foreign_keys=OFF")
    for t in ("participants", "daily_reports", "session_members", "penalties", "point_adjustments", "milestone_awards"):
        env.conn.execute(f"DELETE FROM {t}")
    loss = by_key(integrity.run_checks(env.conn, env.cfg, now=NOW)[0])["data_loss"]
    assert loss["status"] == "fail" and "EMPTY" in loss["detail"] and "BACKUP-RESTORE.md" in loss["detail"]


def test_offsite_freshness_levels(env):
    def level(age_h, err=""):
        db.set_setting(env.conn, "offsite_backup_last_ok", (NOW - timedelta(hours=age_h)).isoformat(timespec="seconds"))
        db.set_setting(env.conn, "offsite_backup_last_error", err)
        return integrity.check_offsite(env.conn, env.cfg, NOW)
    assert level(5)["status"] == "ok"
    assert level(5, "2026-11-10T01:00: not delivered (chat: blocked)")["status"] == "warn"
    assert level(40)["status"] == "warn"                                        # 24 h schedule: late but not yet alarming
    assert level(100)["status"] == "fail"


def test_backup_verification(env):
    gz = make_backup(env)
    c = integrity.check_backup_restorable(env.conn, env.cfg, NOW)
    assert c["status"] == "ok" and "3 participants" in c["detail"]
    gz.write_bytes(b"this is not a database" * 50)
    bad = integrity.check_backup_restorable(env.conn, env.cfg, NOW)
    assert bad["status"] == "fail" and "would NOT restore" in bad["detail"]
    for f in env.cfg.backup_dir.iterdir():                                      # also the raw copy db.backup_database leaves beside the .gz
        f.unlink()
    assert integrity.check_backup_restorable(env.conn, env.cfg, NOW)["status"] == "warn"      # no backup file at all
    # a healthy but EMPTY backup while the live database has data
    import sqlite3
    empty = env.cfg.backup_dir / "arc-empty.db"
    c2 = sqlite3.connect(empty)
    c2.executescript("CREATE TABLE participants(id); CREATE TABLE daily_reports(id);")
    c2.commit()
    c2.close()
    os.utime(empty, (NOW.timestamp(), NOW.timestamp()))
    w = integrity.check_backup_restorable(env.conn, env.cfg, NOW)
    assert w["status"] == "warn" and "EMPTY" in w["detail"]


def test_heartbeat(env):
    assert integrity.beat(env.conn, NOW) is True and integrity.beat(env.conn, NOW + timedelta(minutes=2)) is False     # rate-limited writes
    assert integrity.beat(env.conn, NOW + timedelta(minutes=5)) is True
    assert integrity.check_heartbeat(env.conn, env.cfg, NOW + timedelta(minutes=10))["status"] == "ok"
    stalled = integrity.check_heartbeat(env.conn, env.cfg, NOW + timedelta(minutes=45))
    assert stalled["status"] == "fail" and "not happening" in stalled["detail"]
    assert integrity.check_heartbeat(env.conn, replace(env.cfg, run_mode="web"), NOW + timedelta(days=1))["status"] == "ok"


def test_a_crashing_check_never_crashes_the_run(env, monkeypatch):
    monkeypatch.setattr(integrity, "check_orphans", lambda conn: (_ for _ in ()).throw(RuntimeError("boom")))
    checks, _ = integrity.run_checks(env.conn, env.cfg, now=NOW)
    assert any(c["key"] == "internal" and c["status"] == "fail" and "boom" in c["detail"] for c in checks)


class Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text))


def test_admins_are_alerted_once_per_change_of_problems(env):
    bot = Bot()
    r1 = asyncio.run(scheduler.run_integrity_job(env.conn, bot, env.cfg, NOW))
    assert r1["alerted"] and len(bot.sent) == 1 and bot.sent[0][0] == ADMIN and "Health check" in bot.sent[0][1] and "Off-site backup" in bot.sent[0][1]
    r2 = asyncio.run(scheduler.run_integrity_job(env.conn, bot, env.cfg, NOW + timedelta(hours=6)))
    assert not r2["alerted"] and len(bot.sent) == 1                             # same problems: silence
    healthy(env)
    integrity.beat(env.conn, NOW + timedelta(hours=7))                         # a live scheduler keeps beating
    r3 = asyncio.run(scheduler.run_integrity_job(env.conn, bot, env.cfg, NOW + timedelta(hours=7)))
    assert r3["status"] == "ok" and not r3["alerted"] and db.get_setting(env.conn, "integrity_alerted") == ""
    db.set_setting(env.conn, "offsite_backup_last_ok", (NOW - timedelta(hours=200)).isoformat(timespec="seconds"))
    integrity.beat(env.conn, NOW + timedelta(hours=8))
    r4 = asyncio.run(scheduler.run_integrity_job(env.conn, bot, env.cfg, NOW + timedelta(hours=8)))
    assert r4["alerted"] and len(bot.sent) == 2 and "FAIL" in bot.sent[1][1]   # a NEW problem after recovery alerts again
    assert len(integrity.history(env.conn)) == 5 and integrity.last_run(env.conn)["status"] == "fail"


def test_health_command_for_admins_only(harness, conn):
    h = harness
    hrun(h, h.text(USER, "/health"))
    assert any("admins only" in t for t in h.sent_to(USER))
    hrun(h, h.text(ADMIN, "/health"))
    msg = [t for t in h.sent_to(ADMIN) if "Health:" in t][-1]
    assert "Database integrity" in msg and "Scoring consistency" in msg and "/health ack" in msg
    assert integrity.last_run(conn) is not None
    hrun(h, h.text(ADMIN, "/health ack"))
    assert any("baseline" in t for t in h.sent_to(ADMIN))
    before = len(h.calls)
    hrun(h, h.text(USER, "/health", chat_type="supergroup"))
    assert len(h.calls) == before


def test_admin_page_shows_the_health_panel(site, conn):
    data, h = form(password="x" * 12)
    status, _, headers = call(f"{site.base}/admin/login", data, headers=h)
    cookie = headers["Set-Cookie"].split(";")[0]
    html = call(f"{site.base}/admin", cookie=cookie)[1]
    assert 'id="health"' in html and "Health &amp; backups" in html and "Scoring consistency" in html and "Newest backup is restorable" in html
    assert "hl-ok" in html and 'href="#health"' in html
