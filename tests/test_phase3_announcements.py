"""Phase 3: daily/weekly Top 5, session report and achievement announcements (planning, content, persistent delivery)."""
import asyncio
import io
import json
from datetime import date, datetime, timedelta

import pytest
from PIL import Image

import achievements as ach
import adjustments
import announce_images
import announcements as ann
import config
import database as db
import leaderboard
import participants as ppl
import photos
import reports
import scheduler
from conftest import ADMIN, approved_report

CHAT = -1001234567890


def at(d, hh=10, mm=20):
    return datetime(2026, 11, d, hh, mm, tzinfo=config.TZ)


class FakeBot:
    def __init__(self, fail=0, exc=None):
        self.photos, self.messages, self.fail, self.exc = [], [], fail, exc

    async def send_photo(self, chat_id, photo, caption=None, **kw):
        if self.fail > 0:
            self.fail -= 1
            raise (self.exc or RuntimeError("telegram is down"))
        data = photo.getvalue()
        self.photos.append((chat_id, data, caption))
        return type("M", (), {"message_id": 700 + len(self.photos)})()

    async def send_message(self, chat_id, text, **kw):
        self.messages.append((chat_id, text))


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def league(conn, session):
    """Six participants, reports for 1-9 Nov. Alice > Bob > Cara > Dan > Eve > Finn (a 'steady' ordering)."""
    people = {}
    for i, (name, mins) in enumerate([("Alice", 480), ("Bob", 420), ("Cara", 360), ("Dan", 300), ("Eve", 240), ("Finn", 120)], 1):
        people[name] = ppl.register(conn, name, "dummy", session["id"], telegram_user_id=100 + i)
    config.now_func = lambda: at(10)
    for name, mins in [("Alice", 480), ("Bob", 420), ("Cara", 360), ("Dan", 300), ("Eve", 240), ("Finn", 120)]:
        for d in range(1, 10):
            approved_report(conn, people[name], session, date(2026, 11, d), indep=mins)
    db.set_setting(conn, "announce_from", "2026-11-01")
    db.set_setting(conn, "announce_chat_id", str(CHAT))
    db.set_setting(conn, "announce_enabled", "1")
    return people


def png(data):
    img = Image.open(io.BytesIO(data))
    img.load()
    return img


def rows(conn, **where):
    sql, args = "SELECT * FROM announcements", []
    if where:
        sql += " WHERE " + " AND ".join(f"{k}=?" for k in where)
        args = list(where.values())
    return conn.execute(sql + " ORDER BY id", args).fetchall()


# ---------------------------------------------------------------- planning
def test_nothing_happens_while_switched_off_or_without_a_chat(conn, session, league):
    db.set_setting(conn, "announce_enabled", "0")
    assert ann.plan(conn, at(10)) == {"planned": 0, "skipped": 0} and not rows(conn)
    db.set_setting(conn, "announce_enabled", "1")
    db.set_setting(conn, "announce_chat_id", "")
    assert ann.plan(conn, at(10))["planned"] == 0 and not rows(conn)


def test_daily_is_not_planned_before_deadline_and_announcement_time(conn, session, league):
    ann.plan(conn, at(9, 11, 0))                                    # the bot was running yesterday: day 8 is handled
    before = len(rows(conn))
    assert ann.plan(conn, at(10, 9, 59))["planned"] == 0          # day 9: before the 10:00 report deadline
    assert ann.plan(conn, at(10, 10, 5))["planned"] == 0          # deadline passed, announcement time 10:15 not yet
    assert len(rows(conn)) == before and not [r for r in rows(conn) if r["period_key"] == "2026-11-09"]
    assert ann.plan(conn, at(10, 10, 15))["planned"] >= 1          # 10:15 exactly
    assert [r["status"] for r in rows(conn, kind="daily_top5", period_key="2026-11-09")] == ["pending"]


def test_daily_top5_content_matches_the_leaderboard(conn, session, league):
    out = ann.plan(conn, at(10))
    daily = rows(conn, kind="daily_top5", period_key="2026-11-09")
    assert len(daily) == 1 and daily[0]["status"] == "pending" and out["planned"] >= 1
    payload = json.loads(daily[0]["payload"])
    board = leaderboard.rank(reports.build_summaries(conn, session, config.today()), "net")
    assert [r["name"] for r in payload["rows"]] == [s.name for _, s in board[:5]] == ["Alice", "Bob", "Cara", "Dan", "Eve"]
    assert [r["rank"] for r in payload["rows"]] == [r for r, _ in board[:5]]
    assert payload["rows"][0]["value"] == board[0][1].net_points
    assert payload["heading"] == "Mon 9 Nov" and "Finn" not in daily[0]["caption"]
    assert all(r["move"] == 0 for r in payload["rows"])             # a steady league: nobody moved


def test_planning_is_idempotent_even_across_restarts(conn, session, league):
    ann.plan(conn, at(10))
    before = [(r["kind"], r["period_key"]) for r in rows(conn)]
    for minute in (21, 22, 40):
        assert ann.plan(conn, at(10, 10, minute))["planned"] == 0
    assert [(r["kind"], r["period_key"]) for r in rows(conn)] == before


def test_weekly_ranks_points_earned_in_the_week(conn, session, league):
    ann.plan(conn, at(10))
    weekly = rows(conn, kind="weekly_top5")
    assert [r["period_key"] for r in weekly] == ["2026-11-08"]       # the Mon 2 - Sun 8 Nov week
    payload = json.loads(weekly[0]["payload"])
    assert payload["heading"] == "2 Nov – 8 Nov" and [r["name"] for r in payload["rows"]][:2] == ["Alice", "Bob"]
    one_week = payload["rows"][0]["value"]
    total = reports.get_summary(conn, session, league["Alice"]["id"], config.today()).net_points
    assert 0 < one_week < total                                       # a week's points, not the running total


def test_weekly_not_due_on_a_sunday_or_before_its_time(conn, session, league):
    assert not [r for r in rows(conn, kind="weekly_top5")]
    ann.plan(conn, at(9, 10, 20))                                     # Monday 10:20 - weekly time is 10:30
    assert not rows(conn, kind="weekly_top5")
    ann.plan(conn, at(9, 10, 31))
    assert [r["period_key"] for r in rows(conn, kind="weekly_top5")] == ["2026-11-08"]


def test_never_retroactive(conn, session, league):
    db.set_setting(conn, "announce_from", "2026-11-10")
    assert ann.plan(conn, at(10))["planned"] == 0 and not rows(conn)  # day 9 (and everything older) is before the cut-off
    assert ann.plan(conn, at(11))["planned"] >= 1                     # day 10 is the first announceable day
    assert [r["period_key"] for r in rows(conn, kind="daily_top5")] == ["2026-11-10"]
    assert not rows(conn, kind="weekly_top5")                         # the week ending 8 Nov is entirely before the cut-off


def test_after_downtime_only_the_latest_day_is_announced(conn, session, league):
    config.now_func = lambda: at(14, 11, 0)
    out = ann.plan(conn, at(14, 11, 0))
    daily = rows(conn, kind="daily_top5")
    pending = [r for r in daily if r["status"] == "pending"]
    assert [r["period_key"] for r in pending] == ["2026-11-13"] and out["skipped"] >= 5
    assert all(r["last_error"] == "Missed while the bot was offline" or "nothing to rank" in r["last_error"] for r in daily if r["status"] == "skipped")


def test_session_report_after_finalisation(conn, session, league):
    assert not rows(conn, kind="session_report")
    end = at(30, 12, 0) + timedelta(days=1)
    config.now_func = lambda: end
    for name in ("Alice", "Bob"):
        for d in range(10, 31):
            approved_report(conn, league[name], session, date(2026, 11, d), indep=480)
    assert ach.finalize_session(conn, session, end) is not None
    out = ann.plan(conn, end)
    rep = rows(conn, kind="session_report")
    assert len(rep) == 1 and rep[0]["period_key"] == str(session["id"]) and out["planned"] >= 1
    p = json.loads(rep[0]["payload"])
    assert p["rows"][0]["name"] == "Alice" and p["stats"]["participants"] == 6 and p["highlights"]
    assert ann.plan(conn, end)["planned"] == 0                        # once only


def test_achievement_card_announces_new_awards_only_once(conn, session, league):
    db.set_setting(conn, "milestones_enabled", "1")
    db.set_setting(conn, "freeze_from", "2026-11-01")
    ach.evaluate_session(conn, session, config.today(), reports.build_summaries(conn, session, config.today()))
    ann.plan(conn, at(10))
    cards = rows(conn, kind="achievements")
    assert len(cards) == 1
    items = json.loads(cards[0]["payload"])["items"]
    assert items and all({"pid", "name", "title"} <= set(i) for i in items)
    assert ann.plan(conn, at(11))["planned"] >= 0 and len(rows(conn, kind="achievements")) == 1


# ---------------------------------------------------------------- images
def test_every_card_renders_a_valid_png_with_and_without_photos(conn, session, league):
    ann.plan(conn, at(10))
    buf = io.BytesIO()
    Image.new("RGB", (900, 700), (30, 160, 90)).save(buf, "JPEG")
    photos.set_photo(conn, league["Alice"], buf.getvalue(), "telegram")
    db.set_setting(conn, "milestones_enabled", "1")
    ach.evaluate_session(conn, session, config.today(), reports.build_summaries(conn, session, config.today()))
    ann.plan(conn, at(11))
    for r in rows(conn):
        if r["status"] != "pending":
            continue
        img = png(announce_images.render(conn, r["kind"], json.loads(r["payload"])))
        assert img.width == 1080 and img.height >= 1000, r["kind"]
    empty = {"kind": "daily_top5", "heading": "x", "subheading": "y", "session_line": "SESSION 02", "rows": []}
    assert png(announce_images.render(conn, "daily_top5", empty)).width == 1080
    long_name = {"pid": 1, "name": "Aleksandrina-Maximilliana " * 4, "rank": 1, "value": 99999, "sub": "+9999 on the day", "move": 12, "rank_name": "Arcane", "streak": 120}
    p = {"kind": "daily_top5", "heading": "x", "subheading": "y", "session_line": "S", "rows": [long_name] * 5}
    assert png(announce_images.render(conn, "daily_top5", p)).height > 1000


# ---------------------------------------------------------------- delivery
def test_delivery_sends_each_announcement_exactly_once(conn, session, league):
    bot = FakeBot()
    first = run(scheduler.run_announcement_jobs(conn, bot, {ADMIN}, at(10)))
    assert first["sent"] == len(bot.photos) >= 2 and first["failed"] == 0
    chats = {c for c, _, _ in bot.photos}
    assert chats == {CHAT} and all(png(d).format == "PNG" for _, d, _ in bot.photos)
    assert "Daily Top 5" in bot.photos[0][2]
    again = run(scheduler.run_announcement_jobs(conn, bot, {ADMIN}, at(10, 10, 25)))
    assert again["sent"] == 0 and len(bot.photos) == first["sent"]
    sent = [r for r in rows(conn) if r["status"] != "skipped"]
    assert sent and all(r["status"] == "sent" and r["message_id"] and r["sent_at"] for r in sent)


def test_failed_sends_are_retried_with_backoff_then_succeed(conn, session, league):
    bot = FakeBot(fail=4)                                              # two announcements x two failed rounds
    r1 = run(scheduler.run_announcement_jobs(conn, bot, {ADMIN}, at(10)))
    assert r1["sent"] == 0 and r1["retry"] >= 2 and not bot.photos
    row = rows(conn, kind="daily_top5", period_key="2026-11-09")[0]
    assert row["status"] == "pending" and row["attempts"] == 1 and "telegram is down" in row["last_error"]
    assert datetime.fromisoformat(row["next_try_at"]) == at(10) + timedelta(minutes=5)             # 1st backoff: 5 min
    assert run(scheduler.run_announcement_jobs(conn, bot, {ADMIN}, at(10, 10, 22)))["sent"] == 0    # too early: still waiting
    r2 = run(scheduler.run_announcement_jobs(conn, bot, {ADMIN}, at(10, 10, 26)))                   # second round fails again
    assert r2["sent"] == 0 and not bot.photos
    row = rows(conn, kind="daily_top5", period_key="2026-11-09")[0]
    assert row["attempts"] == 2 and datetime.fromisoformat(row["next_try_at"]) == at(10, 10, 26) + timedelta(minutes=15)   # 2nd backoff: 15 min
    assert run(scheduler.run_announcement_jobs(conn, bot, {ADMIN}, at(10, 10, 40)))["sent"] == 0
    later = run(scheduler.run_announcement_jobs(conn, bot, {ADMIN}, at(10, 10, 42)))
    assert later["sent"] >= 2 and len(bot.photos) == later["sent"]
    done = rows(conn, kind="daily_top5", period_key="2026-11-09")[0]
    assert done["status"] == "sent" and done["last_error"] is None and done["attempts"] == 3


def test_permanent_failure_alerts_admins_once_and_retry_requeues(conn, session, league):
    bot = FakeBot(fail=999)
    t = at(10)
    for _ in range(13):                                                # hourly through the 5 min / 15 min / 1 h / 3 h / 6 h ladder, same day
        run(scheduler.run_announcement_jobs(conn, bot, {ADMIN}, t))
        t += timedelta(hours=1)
    assert {r["attempts"] for r in rows(conn) if r["status"] == "failed"} == {ann.MAX_ATTEMPTS}
    live = [r for r in rows(conn) if r["status"] != "skipped"]
    assert live and all(r["status"] == "failed" for r in live) and not bot.photos
    alerts = [m for c, m in bot.messages if c == ADMIN]
    assert len(alerts) == len(live)                                    # one alert per announcement, never repeated
    assert "not delivered" in alerts[0] and "/announce retry" in alerts[0]
    bot.fail = 0
    n = ann.retry_failed(conn, ADMIN, t)
    assert n == len(live)
    run(scheduler.run_announcement_jobs(conn, bot, {ADMIN}, t))
    assert all(r["status"] == "sent" for r in rows(conn) if r["status"] != "skipped")


def test_content_is_frozen_when_planned(conn, session, league):
    ann.plan(conn, at(10))
    frozen = rows(conn, kind="daily_top5", period_key="2026-11-09")[0]["payload"]
    adjustments.add_adjustment(conn, session, league["Finn"]["id"], 400, "late bonus", ADMIN, date(2026, 11, 5))   # Finn suddenly overtakes everybody
    bot = FakeBot()
    run(scheduler.run_announcement_jobs(conn, bot, {ADMIN}, at(10, 10, 21)))
    assert rows(conn, kind="daily_top5", period_key="2026-11-09")[0]["payload"] == frozen
    assert all("Finn" not in cap for _, _, cap in bot.photos)


def test_redo_regenerates_with_current_data(conn, session, league):
    ann.plan(conn, at(10))
    run(scheduler.run_announcement_jobs(conn, FakeBot(), {ADMIN}, at(10)))
    adjustments.add_adjustment(conn, session, league["Finn"]["id"], 400, "late bonus", ADMIN, date(2026, 11, 5))
    ann.redo(conn, session, "daily_top5", "2026-11-09", ADMIN, at(10, 11, 0))
    row = rows(conn, kind="daily_top5", period_key="2026-11-09")[0]
    assert row["status"] == "pending" and json.loads(row["payload"])["rows"][0]["name"] == "Finn"
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='announce_redo'").fetchone()[0] == 1


def test_status_summary(conn, session, league):
    bot = FakeBot(fail=1)
    run(scheduler.run_announcement_jobs(conn, bot, {ADMIN}, at(10)))
    st = ann.status(conn)
    assert st["enabled"] and st["chat_id"] == CHAT and st["from"] == "2026-11-01"
    assert st["problems"] and st["problems"][0]["attempts"] == 1       # the one failed attempt is visible to admins
    assert st["counts"].get("pending", 0) >= 1
