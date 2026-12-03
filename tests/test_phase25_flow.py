"""Phase 2.5: the Telegram target-checklist conversation, end to end through the real dispatcher (photo uploads faked)."""
import asyncio
import io
from datetime import datetime

import pytest
from PIL import Image

import config
import database as db
import participants as P
import reports
import scheduler
import targets
import tg
import utils
from test_e2e_handlers import ADMIN, USER, harness, run  # noqa: F401  (fixture + helper)

OTHER = 777


def png(color=(30, 60, 160), size=(640, 480)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture
def me(harness, conn):
    tg.limiter = utils.RateLimiter()
    session = db.get_active_session(conn)
    return P.register(conn, "Aarav Sharma", "dummy", session["id"], telegram_user_id=USER)


def last(h, uid=USER):
    return h.sent_to(uid)[-1]


def start_for(h, day="2026-11-11"):
    run(h, h.text(USER, "/target"))
    run(h, h.press(USER, f"tg:d:{day}"))


def test_build_preview_confirm_with_options_and_an_image(harness, conn, me):
    h = harness
    run(h, h.text(USER, "/target"))
    assert "Which day" in last(h) and any("tomorrow" not in b and "Nov" in b for b in h.buttons())
    run(h, h.press(USER, "tg:d:2026-11-11"))
    assert "first task" in last(h) and "picture" in last(h)
    assert not any(w in " ".join(h.sent_to(USER)) for w in ("Planned study", "Physics questions", "Planned"))  # the old questions are gone
    run(h, h.text(USER, "Solve 20 optics problems"))
    assert "1. Solve 20 optics problems" in last(h) and h.buttons()[:2] == ["➕ Add another", "✅ Finish"] and "✖ Cancel" in h.buttons()
    run(h, h.press(USER, "tg:add"))
    assert "next task" in last(h)
    run(h, h.text(USER, "Revise cell biology notes"))
    run(h, h.text(USER, "solve 20 OPTICS problems"))  # the same task again is ignored
    assert last(h).count("Solve 20 optics problems") == 1 and "2. Revise cell biology notes" in last(h) and "3." not in last(h)
    run(h, h.photo(USER, "f1", png()))
    assert "Picture received" in last(h) and "Target image attached" in last(h) and "🗑 Remove image" in h.buttons()
    assert conn.execute("SELECT COUNT(*) FROM target_lists").fetchone()[0] == 0  # nothing is saved before the confirmation
    run(h, h.press(USER, "tg:fin"))
    assert "Preview" in last(h) and "Save these targets?" in last(h) and "✅ Confirm" in h.buttons()
    assert any(e == "sendPhoto" for e, _ in h.calls)  # the picture itself is shown in the preview
    assert conn.execute("SELECT COUNT(*) FROM target_lists").fetchone()[0] == 0
    run(h, h.press(USER, "tg:ok"))
    assert "Targets saved" in last(h) and "0%" in last(h)
    v = targets.get_view(conn, me["id"], db.get_active_session(conn)["id"], datetime(2026, 11, 11).date())
    assert [i["text"] for i in v["items"]] == ["Solve 20 optics problems", "Revise cell biology notes"] and v["media"] is not None and not v["late"]


def test_image_only_is_allowed_and_bad_uploads_are_refused_without_losing_the_draft(harness, conn, me):
    h = harness
    start_for(h)
    run(h, h.press(USER, "tg:fin"))
    assert "at least one task or a target image" in last(h)  # nothing to save yet
    run(h, h.document(USER, "bad1", b"<html><script>alert(1)</script></html>", mime="image/png", name="x.png"))
    assert "couldn't read" in last(h)
    run(h, h.document(USER, "bad2", b"hello", mime="application/pdf", name="x.pdf"))  # not an image document: the handler never fires
    run(h, h.text(USER, "Task before the bad upload"))
    run(h, h.document(USER, "bad3", b"\x89PNG\r\n\x1a\n" + b"0" * 50, mime="image/png", name="y.png"))
    assert "⚠️" in last(h)
    run(h, h.press(USER, "tg:add"))
    assert "1. Task before the bad upload" in last(h)  # the draft survived
    run(h, h.press(USER, "tg:undo"))
    run(h, h.document(USER, "ok1", png(), mime="image/png", name="plan.png"))  # an uncompressed picture sent as a file is fine
    run(h, h.press(USER, "tg:fin"))
    run(h, h.press(USER, "tg:ok"))
    v = targets.get_view(conn, me["id"], db.get_active_session(conn)["id"], datetime(2026, 11, 11).date())
    assert v["total"] == 0 and v["media"] is not None  # an image instead of a checklist


def test_cancel_and_keep_editing_and_remove_options(harness, conn, me):
    h = harness
    start_for(h)
    run(h, h.text(USER, "Task A"))
    run(h, h.text(USER, "Task B"))
    run(h, h.press(USER, "tg:undo"))
    assert "Task B" not in last(h) and "Task A" in last(h)
    run(h, h.press(USER, "tg:fin"))
    run(h, h.press(USER, "tg:more"))  # keep editing from the preview
    assert "Send the next task" in last(h)
    run(h, h.press(USER, "tg:cancel"))
    assert "Cancelled" in last(h) and conn.execute("SELECT COUNT(*) FROM target_lists").fetchone()[0] == 0
    run(h, h.text(USER, "an orphan message after cancelling"))  # the conversation is over: it is simply ignored
    assert conn.execute("SELECT COUNT(*) FROM target_lists").fetchone()[0] == 0


def test_editing_before_the_deadline_keeps_ticks_and_locks_afterwards(harness, conn, me):
    h = harness
    session = db.get_active_session(conn)
    start_for(h)
    run(h, h.text(USER, "Alpha"))
    run(h, h.text(USER, "Beta"))
    run(h, h.press(USER, "tg:fin"))
    run(h, h.press(USER, "tg:ok"))
    # tomorrow's list exists; the 11th's deadline (09:00 on the 11th) is still ahead: edit it
    run(h, h.text(USER, "/target"))
    run(h, h.press(USER, "tg:d:2026-11-11"))
    assert "What would you like to do" in last(h) and "Alpha" in last(h) and "✏️ Edit this list" in h.buttons()
    run(h, h.press(USER, "tg:edit"))
    assert "1. Alpha" in last(h) and "2. Beta" in last(h)
    run(h, h.text(USER, "Gamma"))
    run(h, h.press(USER, "tg:fin"))
    run(h, h.press(USER, "tg:ok"))
    v = targets.get_view(conn, me["id"], session["id"], datetime(2026, 11, 11).date())
    assert [i["text"] for i in v["items"]] == ["Alpha", "Beta", "Gamma"] and v["list"]["version"] == 2
    assert conn.execute("SELECT COUNT(*) FROM target_list_history").fetchone()[0] == 1
    # a list for TODAY created after today's deadline is marked late and can then no longer be edited
    run(h, h.text(USER, "/target"))
    run(h, h.press(USER, "tg:d:2026-11-10"))
    run(h, h.text(USER, "Late bird task"))
    run(h, h.press(USER, "tg:fin"))
    run(h, h.press(USER, "tg:ok"))
    assert "Set after the target deadline" in last(h)
    run(h, h.text(USER, "/target"))
    run(h, h.press(USER, "tg:d:2026-11-10"))
    assert "can no longer be edited" in last(h) and "Late bird task" in last(h)


def test_my_targets_ticking_and_completion_percentage(harness, conn, me):
    h = harness
    session = db.get_active_session(conn)
    run(h, h.text(USER, "/mytargets"))
    assert "haven't set any targets" in last(h)
    config.now_func = lambda: datetime(2026, 11, 10, 7, 0, tzinfo=config.TZ)  # before the 09:00 deadline: a normal on-time list
    v = targets.save_list(conn, me, session, datetime(2026, 11, 10).date(), ["One", "Two", "Three", "Four"])
    tomorrow = targets.save_list(conn, me, session, datetime(2026, 11, 11).date(), ["Plan ahead"])
    config.now_func = lambda: datetime(2026, 11, 10, 8, 0, tzinfo=config.TZ)
    run(h, h.text(USER, "/mytargets"))
    shown = last(h)
    assert "Today" in shown and "☐ 1. One" in shown and "0%" in shown and "Tomorrow" in shown and "doesn't change points or streaks" in shown
    assert sum(1 for b in h.buttons() if b.startswith("☐")) == 4  # tomorrow's tasks have no tick buttons yet
    run(h, h.press(USER, f"tt:{v['items'][0]['id']}"))
    run(h, h.press(USER, f"tt:{v['items'][1]['id']}"))
    assert "☑ 1. One" in last(h) and "50%" in last(h) and "2/4 done" in last(h)
    run(h, h.press(USER, f"tt:{v['items'][1]['id']}"))  # untick
    assert "25%" in last(h)
    run(h, h.press(USER, f"tt:{tomorrow['items'][0]['id']}"))  # tomorrow's task cannot be ticked today
    assert any("from the day" in a.get("text", "") for a in h.alerts())
    run(h, h.press(OTHER, f"tt:{v['items'][2]['id']}"))  # somebody else's task
    assert targets.get_view(conn, me["id"], session["id"], datetime(2026, 11, 10).date())["done"] == 1
    run(h, h.text(USER, "/targethistory"))
    assert "Tue 10 Nov" in last(h) and "1/4 done (25%)" in last(h)


def test_group_chats_unregistered_users_and_menu(harness, conn, me):
    h = harness
    run(h, h.text(USER, "/target", chat_type="group"))
    assert "private chat" in last(h)
    run(h, h.text(OTHER, "/target"))
    assert "not registered" in last(h, OTHER)
    run(h, h.text(USER, "/menu"))
    assert "🎯 Set daily targets" in h.buttons() and "📋 My targets" in h.buttons() and "📝 Submit daily report" in h.buttons()
    run(h, h.press(USER, "u:target"))  # the menu button starts the same flow
    assert "Which day" in last(h)


def test_morning_reminder_respects_checklists(harness, conn, me):
    session = db.get_active_session(conn)

    class Fake:
        def __init__(self):
            self.sent = []

        async def send_message(self, chat_id, text, **kw):
            self.sent.append((chat_id, text))

    config.now_func = lambda: datetime(2026, 11, 10, 8, 5, tzinfo=config.TZ)
    fake = Fake()
    asyncio.run(scheduler.run_due(conn, fake, set(), datetime(2026, 11, 10, 8, 5, tzinfo=config.TZ)))
    assert len(fake.sent) == 1 and "/target" in fake.sent[0][1]  # nothing set yet: reminded
    conn.execute("DELETE FROM reminders_sent")
    config.now_func = lambda: datetime(2026, 11, 10, 7, 0, tzinfo=config.TZ)
    targets.save_list(conn, me, session, datetime(2026, 11, 10).date(), [], image=__import__("media").process_image(png()))  # a picture counts as a target
    fake2 = Fake()
    asyncio.run(scheduler.run_due(conn, fake2, set(), datetime(2026, 11, 10, 8, 5, tzinfo=config.TZ)))
    assert fake2.sent == []


def test_admin_can_hide_and_restore_targets_with_confirmation(harness, conn, me):
    h = harness
    session = db.get_active_session(conn)
    config.now_func = lambda: datetime(2026, 11, 10, 7, 0, tzinfo=config.TZ)
    v = targets.save_list(conn, me, session, datetime(2026, 11, 10).date(), ["something not appropriate"])
    config.now_func = lambda: datetime(2026, 11, 10, 20, 0, tzinfo=config.TZ)
    confirm = lambda: run(h, h.press(ADMIN, "cf:y:" + conn.execute("SELECT token FROM pending_actions ORDER BY rowid DESC").fetchone()["token"]))
    run(h, h.text(ADMIN, "/hidetarget Aarav 2026-11-10"))
    assert "reason is required" in last(h, ADMIN)
    run(h, h.text(ADMIN, "/hidetarget Aarav 2026-11-10 off topic"))
    assert "something not appropriate" in last(h, ADMIN) and "kept for the record" in last(h, ADMIN)
    assert targets.get_view(conn, me["id"], session["id"], datetime(2026, 11, 10).date()) is not None  # not hidden before the confirmation
    confirm()
    assert targets.get_view(conn, me["id"], session["id"], datetime(2026, 11, 10).date()) is None
    assert "hid your targets" in last(h, USER) and "off topic" in last(h, USER)
    run(h, h.text(ADMIN, "/hidetarget Aarav 2026-11-10 again"))
    assert "no visible targets" in last(h, ADMIN)
    run(h, h.text(ADMIN, "/unhidetarget Aarav 2026-11-10"))
    confirm()
    assert targets.get_view(conn, me["id"], session["id"], datetime(2026, 11, 10).date()) is not None
    before = conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
    run(h, h.text(USER, "/hidetarget Aarav 2026-11-10 mine"))  # participants cannot
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == before


def test_excel_export_has_checklist_adjustment_and_date_change_sheets(conn, session, alice):
    import adjustments
    import export
    from openpyxl import load_workbook
    config.now_func = lambda: datetime(2026, 11, 10, 7, 0, tzinfo=config.TZ)
    v = targets.save_list(conn, alice, session, datetime(2026, 11, 10).date(), ["export task one", "export task two"])
    targets.toggle_item(conn, alice["id"], v["items"][0]["id"])
    adjustments.add_adjustment(conn, session, alice["id"], 9, "export test bonus", ADMIN)
    wb = load_workbook(io.BytesIO(export.build_workbook(conn, session, datetime(2026, 11, 10, 20, tzinfo=config.TZ), datetime(2026, 11, 10).date())))
    assert {"Target Checklists", "Point Adjustments", "Report Date Changes", "Summary", "Daily Targets"} <= set(wb.sheetnames)
    rows = list(wb["Target Checklists"].iter_rows(min_row=2, values_only=True))
    assert [(r[1], r[3], r[4]) for r in rows] == [("Alice", "export task one", "yes"), ("Alice", "export task two", "no")]
    adj = list(wb["Point Adjustments"].iter_rows(min_row=2, values_only=True))
    assert adj[0][1:5] == ("Alice", 9, "export test bonus", ADMIN)
    summary = {r[1]: r for r in wb["Summary"].iter_rows(min_row=2, values_only=True) if r[0]}
    assert summary["Alice"][7] == 9 and summary["Alice"][8] == 9  # admin adjustments column and the net total include it
