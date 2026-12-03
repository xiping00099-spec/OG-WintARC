"""
End-to-end test through the REAL python-telegram-bot dispatcher. Only the network call (Bot._post) is
replaced by a recorder, so handlers, conversation states, callbacks and the database all run for real.
"""
import asyncio
import itertools

import pytest
from telegram import Bot, Update

import bot
import config
import database as db
import reports
from conftest import ADMIN

USER, USER2 = 2001, 2002
_ids = itertools.count(1)


class Harness:
    def __init__(self, app):
        self.app, self.calls, self.files = app, [], {}  # files: file_id -> bytes the fake Telegram can "download"

    async def fake_post(self, endpoint, data=None, **kw):
        self.calls.append((endpoint, dict(data or {})))
        if endpoint == "getFile":
            return {"file_id": data["file_id"], "file_unique_id": "u" + data["file_id"], "file_size": len(self.files.get(data["file_id"], b"")), "file_path": "files/" + data["file_id"]}
        if endpoint == "getMe":
            return {"id": 999, "is_bot": True, "first_name": "WA", "username": "wa_bot"}
        if endpoint in ("sendMessage", "editMessageText", "sendDocument", "sendPhoto"):
            return {"message_id": next(_ids), "date": 1, "chat": {"id": int((data or {}).get("chat_id", 1)), "type": "private"},
                    "text": (data or {}).get("text", "")}
        return True

    async def send(self, update_dict):
        update_dict["update_id"] = next(_ids)
        await self.app.process_update(Update.de_json(update_dict, self.app.bot))

    def text(self, uid, text, chat_type="private"):
        ent = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}] if text.startswith("/") else None
        msg = {"message_id": next(_ids), "date": 1, "chat": {"id": uid, "type": chat_type}, "from": {"id": uid, "is_bot": False, "first_name": f"U{uid}"}, "text": text}
        if ent:
            msg["entities"] = ent
        return self.send({"message": msg})

    def _from(self, uid):
        return {"id": uid, "is_bot": False, "first_name": f"U{uid}"}

    def photo(self, uid, file_id, raw):
        """The user sends a picture (Telegram's compressed 'photo' kind). `raw` is what a download would return."""
        self.files[file_id] = raw
        sizes = [{"file_id": file_id + "s", "file_unique_id": "s", "width": 90, "height": 60, "file_size": 100},
                 {"file_id": file_id, "file_unique_id": "b", "width": 1280, "height": 853, "file_size": len(raw)}]
        return self.send({"message": {"message_id": next(_ids), "date": 1, "chat": {"id": uid, "type": "private"}, "from": self._from(uid), "photo": sizes}})

    def document(self, uid, file_id, raw, mime="image/png", name="plan.png"):
        self.files[file_id] = raw
        doc = {"file_id": file_id, "file_unique_id": "d", "file_name": name, "mime_type": mime, "file_size": len(raw)}
        return self.send({"message": {"message_id": next(_ids), "date": 1, "chat": {"id": uid, "type": "private"}, "from": self._from(uid), "document": doc}})

    def buttons(self):
        """Button labels of the most recent message that carried an inline keyboard."""
        import json
        for e, d in reversed(self.calls):
            if e in ("sendMessage", "editMessageText") and d.get("reply_markup"):
                kb = d["reply_markup"]
                if hasattr(kb, "inline_keyboard"):  # the fake transport receives the Telegram object itself
                    return [b.text for row in kb.inline_keyboard for b in row]
                kb = kb if isinstance(kb, dict) else json.loads(kb)
                return [b["text"] for row in kb["inline_keyboard"] for b in row]
        return []

    def press(self, uid, data):
        return self.send({"callback_query": {"id": str(next(_ids)), "chat_instance": "c", "data": data, "from": {"id": uid, "is_bot": False, "first_name": f"U{uid}"},
                                             "message": {"message_id": next(_ids), "date": 1, "chat": {"id": uid, "type": "private"}, "text": "x"}}})

    def sent_to(self, uid):
        return [d.get("text", "") for e, d in self.calls if e in ("sendMessage", "editMessageText") and int(d.get("chat_id", 0)) == uid]

    def alerts(self):
        return [d for e, d in self.calls if e == "answerCallbackQuery" and d.get("show_alert")]


@pytest.fixture
def harness(conn, monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123456:TESTTOKEN")
    monkeypatch.setenv("ADMIN_IDS", str(ADMIN))
    app = bot.build_application(config.load_config(), conn)
    h = Harness(app)
    monkeypatch.setattr(Bot, "_post", lambda self, endpoint, data=None, **kw: h.fake_post(endpoint, data, **kw))

    async def boot():
        await app.initialize()

    async def fake_download(self, *a, **k):  # File.download_as_bytearray: serve the bytes the test registered
        return bytearray(h.files[self.file_id])

    monkeypatch.setattr("telegram.File.download_as_bytearray", fake_download)
    h.loop = asyncio.new_event_loop()
    h.loop.run_until_complete(boot())
    yield h
    h.loop.run_until_complete(app.shutdown())
    h.loop.close()


def run(h, coro):
    return h.loop.run_until_complete(coro)


def test_full_participant_and_admin_journey(harness, conn):
    h = harness
    run(h, h.text(USER, "/start"))
    assert any("not registered" in t for t in h.sent_to(USER))
    run(h, h.press(USER, "reg:start"))
    run(h, h.press(USER, "reg:dummy"))
    assert db.get_setting(conn, "chart_page_size") == "22"
    me = conn.execute("SELECT * FROM participants WHERE telegram_user_id=?", (USER,)).fetchone()
    assert me and me["school_type"] == "dummy"

    # invalid input is explained and the same question is asked again
    run(h, h.text(USER, "/report"))
    run(h, h.press(USER, f"fd:{config.today().isoformat()}"))
    run(h, h.text(USER, "8"))  # ambiguous: no unit
    assert any("couldn't read" in t.lower() for t in h.sent_to(USER))
    for answer in ["8h", "2", "pushups", "15", "15", "15", "-"]:
        run(h, h.text(USER, answer))
    run(h, h.press(USER, "flow:ok"))
    rep = conn.execute("SELECT * FROM daily_reports").fetchone()
    assert rep["status"] == "pending" and rep["independent_minutes"] == 480
    assert any("provisional" in t for t in h.sent_to(USER))
    session = db.get_active_session(conn)
    assert reports.get_summary(conn, session, me["id"], config.today()).gross_points == 0  # pending = no official points

    # pressing the stale confirm button again does nothing harmful
    run(h, h.press(USER, "flow:ok"))
    assert conn.execute("SELECT COUNT(*) FROM daily_reports").fetchone()[0] == 1

    # a normal user cannot reach admin features
    run(h, h.press(USER, f"a:rv:{rep['id']}:ok"))
    run(h, h.text(USER, "/admin"))
    assert h.alerts() and any("admins only" in t.lower() for t in h.sent_to(USER))
    assert conn.execute("SELECT status FROM daily_reports").fetchone()["status"] == "pending"

    # admin approves; participant is notified with the verified breakdown
    run(h, h.text(ADMIN, "/admin"))
    run(h, h.press(ADMIN, "a:pend:0"))
    run(h, h.press(ADMIN, f"a:rv:{rep['id']}:ok"))
    run(h, h.press(ADMIN, f"a:rv:{rep['id']}:ok"))  # repeated press is safe
    assert conn.execute("SELECT status FROM daily_reports").fetchone()["status"] == "approved"
    assert any("Report approved" in t and "Gross points: 13" in t for t in h.sent_to(USER))
    assert reports.get_summary(conn, session, me["id"], config.today()).gross_points == 13

    # penalty needs a confirmation; the token works once
    day = config.today().isoformat()
    run(h, h.press(ADMIN, f"a:pc:{me['id']}:wasted:{day}"))
    assert conn.execute("SELECT COUNT(*) FROM penalties").fetchone()[0] == 0
    token = conn.execute("SELECT token FROM pending_actions").fetchone()["token"]
    run(h, h.press(ADMIN, f"cf:y:{token}"))
    run(h, h.press(ADMIN, f"cf:y:{token}"))
    assert conn.execute("SELECT COUNT(*) FROM penalties WHERE status='active'").fetchone()[0] == 1
    assert reports.get_summary(conn, session, me["id"], config.today()).net_points == 13 - 5

    # admin rejection asks for a typed reason
    other = reports.submit_report(conn, __import__("participants").get(conn, me["id"]), session, config.today() - __import__("datetime").timedelta(days=1),
                                  dict(independent_minutes=100), USER,
                                  now=__import__("datetime").datetime(2026, 11, 10, 9, 0, tzinfo=config.TZ))  # before the 10:00 deadline
    run(h, h.press(ADMIN, f"a:rv:{other['id']}:no"))
    run(h, h.text(ADMIN, "numbers look wrong"))
    assert conn.execute("SELECT status, review_note FROM daily_reports WHERE id=?", (other["id"],)).fetchone()[:] == ("rejected", "numbers look wrong")
    assert any("rejected" in t and "numbers look wrong" in t for t in h.sent_to(USER))

    # public views work for everybody, export is admin only and produces a file
    run(h, h.text(USER, "/leaderboard"))
    assert any("WINTER ARC" in t and "pts" in t for t in h.sent_to(USER))
    run(h, h.text(ADMIN, "/export"))
    assert any(e == "sendDocument" for e, _ in h.calls)
    run(h, h.text(USER, "/chart"))
    assert any(e == "sendPhoto" for e, _ in h.calls)


def test_user_cannot_start_forms_in_group_chat(harness):
    h = harness
    run(h, h.text(USER2, "/report", chat_type="group"))
    assert any("private chat" in t for t in h.sent_to(USER2))


def test_bot_and_website_run_together_on_one_database(harness, conn):
    """RUN_MODE=all in miniature: the real Telegram handlers write, the real website (own connection) reads the same file."""
    import threading
    import urllib.request

    import web
    import pathlib
    cfg = config.Config(bot_token="", admin_ids=frozenset({ADMIN}), db_path=pathlib.Path(conn.execute("PRAGMA database_list").fetchone()["file"]),
                        backup_dir=pathlib.Path("/tmp/unused-bk"), log_level="INFO", font_path="", run_mode="all", port=0)
    server = web.WebServer(("127.0.0.1", 0), cfg)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        web.CACHE_SECONDS = 0
        assert "U4242" not in urllib.request.urlopen(base + "/participants").read().decode()
        run(harness, harness.send({"message": {"message_id": 1, "date": 1, "chat": {"id": 4242, "type": "private"},
                                               "from": {"id": 4242, "is_bot": False, "first_name": "Aki Tester"}, "text": "/start",
                                               "entities": [{"type": "bot_command", "offset": 0, "length": 6}]}}))
        run(harness, harness.press(4242, "reg:dummy"))
        assert conn.execute("SELECT COUNT(*) FROM participants WHERE telegram_user_id=4242").fetchone()[0] == 1
        page = urllib.request.urlopen(base + "/participants").read().decode()
        assert "U4242" in page                                         # the bot wrote the participant, the website (separate connection) shows it
        assert urllib.request.urlopen(base + "/healthz").read() == b"ok"
    finally:
        server.shutdown()
        server.server_close()


def test_admin_target_and_deadline_settings_flow_with_confirmation(harness, conn):
    """Phase 1: effective-dated target change and report-deadline setting, through the real handlers, with review + confirm."""
    h = harness
    session = db.get_active_session(conn)
    run(h, h.text(ADMIN, "/admin"))
    run(h, h.press(ADMIN, "a:set"))
    screen = "\n".join(h.sent_to(ADMIN))
    assert "Daily study target today" in screen and "Report deadline" in screen and "following day" in screen

    # button -> typed value -> review screen (old -> new, effective date) -> nothing changed until Confirm
    run(h, h.press(ADMIN, "a:se:threshold"))
    run(h, h.text(ADMIN, "4h 2026-11-12"))
    review = h.sent_to(ADMIN)[-1]
    assert "8h 00m" in review and "4h 00m" in review and "12 Nov 2026" in review and "never recalculated" in review.replace("nothing is recalculated", "never recalculated")
    assert conn.execute("SELECT COUNT(*) FROM target_schedule WHERE effective_date='2026-11-12'").fetchone()[0] == 0
    token = conn.execute("SELECT token FROM pending_actions ORDER BY rowid DESC").fetchone()["token"]
    run(h, h.press(ADMIN, f"cf:y:{token}"))
    run(h, h.press(ADMIN, f"cf:y:{token}"))  # a second press does nothing
    rows = conn.execute("SELECT effective_date, full_green_minutes, set_by FROM target_schedule ORDER BY effective_date").fetchall()
    assert [tuple(r) for r in rows] == [("2026-11-01", 480, 0), ("2026-11-12", 240, ADMIN)]
    assert reports.target_on(conn, session, config.today()) == 480  # today still 8h; the change starts on the 12th

    # refusals are explained, not silently ignored
    run(h, h.text(ADMIN, "/settarget 4h 2026-11-01"))
    assert "earlier days keep the target" in h.sent_to(ADMIN)[-1]
    run(h, h.text(ADMIN, "/settarget 4h 2026-11-12"))
    assert "already" in h.sent_to(ADMIN)[-1]
    run(h, h.text(USER, "/settarget 2h"))  # a participant cannot
    assert conn.execute("SELECT COUNT(*) FROM target_schedule").fetchone()[0] == 2

    # report deadline setting
    run(h, h.press(ADMIN, "a:se:report_deadline"))
    run(h, h.text(ADMIN, "11:00"))
    token = conn.execute("SELECT token FROM pending_actions ORDER BY rowid DESC").fetchone()["token"]
    run(h, h.press(ADMIN, f"cf:y:{token}"))
    assert db.get_setting(conn, "report_deadline_time") == "11:00"
    assert str(reports.report_deadline(conn, config.today()).time()) == "11:00:00"


def test_phase2_participant_and_admin_commands(harness, conn):
    """/achievements, /ranks and the admin milestone / rank / finalise commands, through the real dispatcher."""
    import achievements
    import tg
    import utils
    tg.limiter = utils.RateLimiter()  # the flood limiter is process-wide; earlier tests used the same fake user id heavily
    h = harness
    session = db.get_active_session(conn)
    run(h, h.text(USER, "/start"))
    run(h, h.press(USER, "reg:start"))
    run(h, h.press(USER, "reg:dummy"))
    me = conn.execute("SELECT * FROM participants WHERE telegram_user_id=?", (USER,)).fetchone()
    assert me is not None
    for n in range(1, 6):  # five full days, entered by an admin for past days
        reports.submit_report(conn, __import__("participants").get(conn, me["id"]), session, __import__("datetime").date(2026, 11, n),
                              dict(independent_minutes=480, exercise_count=2, physics_q=15, chemistry_q=15, biology_q=15), ADMIN, by_admin=True)

    # participant views
    run(h, h.text(USER, "/ranks"))
    ladder = h.sent_to(USER)[-1]
    for name in ("Initiate", "Disciplined", "Warrior", "Elite", "Legend", "Arcane"):
        assert name in ladder
    assert "restart every session" in ladder
    run(h, h.text(USER, "/achievements"))
    ach_text = h.sent_to(USER)[-1]
    assert "Rank:" in ach_text and "Streak Freezes" in ach_text and "Next milestones" in ach_text and "Lifetime:" in ach_text
    run(h, h.text(USER, "/profile"))
    assert "milestones 0" in h.sent_to(USER)[-1] and "freezes" in h.sent_to(USER)[-1]

    # admin: nothing happens until an admin reviews and confirms
    run(h, h.text(ADMIN, "/milestones"))
    assert "Session milestones" in h.sent_to(ADMIN)[-1] and "s_hours_25" in h.sent_to(ADMIN)[-1]
    db.set_setting(conn, "milestones_enabled", "0")
    run(h, h.text(ADMIN, "/milestones on"))
    review = h.sent_to(ADMIN)[-1]
    assert "would award" in review and "bonus points" in review
    assert conn.execute("SELECT COUNT(*) FROM milestone_awards").fetchone()[0] == 0  # the preview wrote nothing
    token = conn.execute("SELECT token FROM pending_actions ORDER BY rowid DESC").fetchone()["token"]
    run(h, h.press(ADMIN, f"cf:y:{token}"))
    assert achievements.milestones_enabled(conn)
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='milestones_on'").fetchone()[0] == 1

    # change a reward and a rank threshold (with confirmation, audited)
    run(h, h.text(ADMIN, "/setmilestone s_hours_25 4"))
    run(h, h.press(ADMIN, "cf:y:" + conn.execute("SELECT token FROM pending_actions ORDER BY rowid DESC").fetchone()["token"]))
    assert conn.execute("SELECT bonus_points FROM milestone_defs WHERE key='s_hours_25'").fetchone()[0] == 4
    run(h, h.text(ADMIN, "/setmilestone l_hours_50 5"))
    assert "permanent badges" in h.sent_to(ADMIN)[-1]
    run(h, h.text(ADMIN, "/setrank elite 150"))
    run(h, h.press(ADMIN, "cf:y:" + conn.execute("SELECT token FROM pending_actions ORDER BY rowid DESC").fetchone()["token"]))
    assert conn.execute("SELECT min_points FROM rank_defs WHERE key='elite'").fetchone()[0] == 150
    run(h, h.text(ADMIN, "/setrank elite 5"))
    assert "must need more points" in h.sent_to(ADMIN)[-1]

    # finalise needs an explicit confirmation and happens once
    run(h, h.text(ADMIN, f"/finalize {session['id']}"))
    assert "cannot be undone" in h.sent_to(ADMIN)[-1] and "NOT ended" in h.sent_to(ADMIN)[-1]  # the test clock is mid-session: warned
    assert not achievements.session_is_finalized(conn, session["id"])
    run(h, h.press(ADMIN, "cf:y:" + conn.execute("SELECT token FROM pending_actions ORDER BY rowid DESC").fetchone()["token"]))
    assert achievements.session_is_finalized(conn, session["id"])
    run(h, h.text(ADMIN, f"/finalize {session['id']}"))
    assert "already finalised" in h.sent_to(ADMIN)[-1]

    # a participant cannot use admin commands
    before = conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
    for cmd in ("/milestones on", "/setrank elite 99", "/finalize 1", "/setmilestone s_hours_25 99"):
        run(h, h.text(USER, cmd))
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == before


def test_freeze_and_comeback_settings_are_configurable_by_admins_only(harness, conn):
    import tg
    import utils
    tg.limiter = utils.RateLimiter()
    h = harness
    run(h, h.press(ADMIN, "a:set"))
    screen = h.sent_to(ADMIN)[-1]
    assert "Streak Freeze: one per" in screen and "milestones" in screen
    run(h, h.press(ADMIN, "a:se:freeze_every"))
    run(h, h.text(ADMIN, "5"))
    run(h, h.press(ADMIN, "cf:y:" + conn.execute("SELECT token FROM pending_actions ORDER BY rowid DESC").fetchone()["token"]))
    assert db.get_setting(conn, "freeze_every") == "5"
    run(h, h.press(ADMIN, "a:se:freeze_every"))
    run(h, h.text(ADMIN, "abc"))
    assert "whole number" in h.sent_to(ADMIN)[-1] and db.get_setting(conn, "freeze_every") == "5"
    run(h, h.press(ADMIN, "a:se:comeback_gap"))
    run(h, h.text(ADMIN, "0"))
    assert "at least 1" in h.sent_to(ADMIN)[-1]
    run(h, h.text(USER, "/rules"))
    assert "Streak Freeze" in h.sent_to(USER)[-1] and "every 5 eligible days" in h.sent_to(USER)[-1]


def test_phase25_admin_adjust_and_move_report_commands(harness, conn):
    """/adjust, /adjustments, /revokeadjust and /movereport through the real dispatcher: review, confirm, audit, participant notice."""
    import adjustments
    import participants as P
    import tg
    import utils
    tg.limiter = utils.RateLimiter()
    h = harness
    session = db.get_active_session(conn)
    p = P.register(conn, "Aarav Sharma", "dummy", session["id"], telegram_user_id=USER)
    last = lambda uid: h.sent_to(uid)[-1]
    confirm = lambda: run(h, h.press(ADMIN, "cf:y:" + conn.execute("SELECT token FROM pending_actions ORDER BY rowid DESC").fetchone()["token"]))

    # ---- custom points: selection (by name), amount, reason, review, confirmation
    run(h, h.text(ADMIN, "/adjust Aarav +5 helped organise the group"))
    review = last(ADMIN)
    assert "Aarav Sharma" in review and "+5" in review and "helped organise the group" in review and "Net points: 0 → <b>5</b>" in review
    assert conn.execute("SELECT COUNT(*) FROM point_adjustments").fetchone()[0] == 0  # nothing happens before the confirmation
    confirm()
    a = adjustments.get(conn, 1)
    assert (a["participant_id"], a["amount"], a["reason"], a["admin_id"]) == (p["id"], 5, "helped organise the group", ADMIN)
    assert "+5" in last(USER) and "helped organise the group" in last(USER)  # the participant is told, with the reason
    assert reports.get_summary(conn, session, p["id"], config.today()).net_points == 5
    for bad, msg in (("/adjust Aarav 0 nothing", "cannot be zero"), ("/adjust Aarav 5", "reason is required"), ("/adjust Aarav 9999 huge", "between"),
                     ("/adjust Aarav five reason here", "whole number"), ("/adjust Nobody 5 some reason", "No participant matches")):
        run(h, h.text(ADMIN, bad))
        assert msg in last(ADMIN), bad
    run(h, h.text(ADMIN, "/adjust"))
    assert "Use: /adjust" in last(ADMIN)
    run(h, h.text(ADMIN, f"/adjust {p['id']} -3 disturbed others"))
    assert "-3" in last(ADMIN) and "Net points: 5 → <b>2</b>" in last(ADMIN)
    confirm()
    run(h, h.text(ADMIN, "/adjustments Aarav"))
    listing = last(ADMIN)
    assert "#1" in listing and "+5" in listing and "#2" in listing and "-3" in listing and "disturbed others" in listing

    # ---- reversal: audited, history kept
    run(h, h.text(ADMIN, "/revokeadjust 2 misread the situation"))
    assert "Reverse adjustment #2" in last(ADMIN) and "stays in the history" in last(ADMIN)
    confirm()
    assert adjustments.get(conn, 2)["status"] == "reversed" and reports.get_summary(conn, session, p["id"], config.today()).net_points == 5
    assert "reversed" in last(USER)
    run(h, h.text(ADMIN, "/revokeadjust 2 again"))
    assert "already reversed" in last(ADMIN)

    # ---- a participant cannot do any of this
    before = conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
    for cmd in (f"/adjust {p['id']} 50 sneaky", "/revokeadjust 1 sneaky", f"/movereport {p['id']} 2026-11-09 2026-11-08 sneaky"):
        run(h, h.text(USER, cmd))
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == before and adjustments.get(conn, 1)["status"] == "active"

    # ---- report date correction: shows old and new dates, requires confirmation
    import datetime as dt
    rep = reports.submit_report(conn, P.get(conn, p["id"]), session, dt.date(2026, 11, 9),
                                dict(independent_minutes=480, exercise_count=2, physics_q=15, chemistry_q=15, biology_q=15), ADMIN, by_admin=True)
    run(h, h.text(ADMIN, f"/movereport {p['id']} 2026-11-09 2026-11-08 typed the wrong day"))
    review = last(ADMIN)
    assert "Mon 09 Nov 2026" in review and "Sun 08 Nov 2026" in review and "typed the wrong day" in review and "Original submission time stays" in review
    assert reports.get_report_by_id(conn, rep["id"])["report_date"] == "2026-11-09"  # unchanged until confirmed
    confirm()
    moved = reports.get_report_by_id(conn, rep["id"])
    assert moved["report_date"] == "2026-11-08" and moved["submitted_at"] == rep["submitted_at"]
    assert "09 Nov" in last(USER) and "08 Nov" in last(USER) and "typed the wrong day" in last(USER)
    row = conn.execute("SELECT * FROM report_date_changes").fetchone()
    assert (row["admin_id"], row["old_date"], row["new_date"], row["reason"]) == (ADMIN, "2026-11-09", "2026-11-08", "typed the wrong day")
    for cmd, msg in ((f"/movereport {p['id']} 2026-11-09 2026-11-08 again", "no report for 2026-11-09"),
                     (f"/movereport {p['id']} 2026-11-08 2026-11-08 same", "same as the current"),
                     (f"/movereport {p['id']} 2026-11-08 2026-11-30 future", "future"), (f"/movereport {p['id']} 2026-11-08 2026-11-07", "reason is required")):
        run(h, h.text(ADMIN, cmd))
        assert msg in last(ADMIN), cmd
    run(h, h.text(ADMIN, "/movereport"))
    assert "Use: /movereport" in last(ADMIN)
