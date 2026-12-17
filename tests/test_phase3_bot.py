"""Phase 3 through the REAL Telegram dispatcher: /photo, /removephoto and the admin /announce command."""
import io
import time

import pytest
from PIL import Image

import announcements as ann
import database as db
import photos
import phase3_bot
import tg
from conftest import ADMIN
from test_e2e_handlers import USER, harness, run  # noqa: F401  (pytest fixture import)


@pytest.fixture(autouse=True)
def _fresh_limiter():
    tg.limiter._last.clear()   # the bot's per-user flood limiter is process-wide; keep tests independent


def jpeg(color=(10, 120, 200), size=(900, 600)):
    b = io.BytesIO()
    Image.new("RGB", size, color).save(b, "JPEG")
    return b.getvalue()


def register(h, uid=USER):
    run(h, h.text(uid, "/start"))
    run(h, h.press(uid, "reg:start"))
    run(h, h.press(uid, "reg:dummy"))


def me(conn, uid=USER):
    return conn.execute("SELECT * FROM participants WHERE telegram_user_id=?", (uid,)).fetchone()


def test_photo_only_counts_right_after_the_photo_command(harness, conn):
    h = harness
    register(h)
    run(h, h.photo(USER, "stray", jpeg()))                       # not asked for: ignored
    assert photos.current(conn, me(conn)["id"]) is None
    run(h, h.text(USER, "/photo"))
    assert any("Send me ONE picture" in t for t in h.sent_to(USER))
    run(h, h.photo(USER, "avatar1", jpeg()))
    row = photos.current(conn, me(conn)["id"])
    assert row is not None and row["kind"] == "avatar" and row["width"] == row["height"]
    assert any("Profile photo updated" in t for t in h.sent_to(USER))
    run(h, h.photo(USER, "avatar2", jpeg((200, 0, 0))))           # the window is closed again after one photo
    assert photos.current(conn, me(conn)["id"])["token"] == row["token"]
    assert conn.execute("SELECT source FROM profile_photo_history").fetchone()[0] == "telegram"


def test_document_upload_bad_file_and_expired_window(harness, conn):
    h = harness
    register(h)
    run(h, h.text(USER, "/photo"))
    run(h, h.document(USER, "bad", b"<html>nope</html>", mime="image/png"))
    assert any("read that as an image" in t for t in h.sent_to(USER)) and photos.current(conn, me(conn)["id"]) is None
    run(h, h.document(USER, "good", jpeg(), mime="image/jpeg", name="me.jpg"))   # still inside the window after a refusal
    assert photos.current(conn, me(conn)["id"]) is not None
    run(h, h.text(USER, "/photo"))
    run(h, h.press(USER, "u:menu"))
    ud = h.app.user_data[USER]
    ud[phase3_bot.KEY] = time.time() - 1
    run(h, h.photo(USER, "late", jpeg((1, 2, 3))))
    assert any("took too long" in t for t in h.sent_to(USER))


def test_unregistered_user_cannot_set_a_photo_and_removal(harness, conn):
    h = harness
    run(h, h.text(USER, "/photo"))
    assert any("not registered" in t for t in h.sent_to(USER))
    register(h)
    run(h, h.text(USER, "/photo"))
    run(h, h.photo(USER, "a1", jpeg()))
    run(h, h.text(USER, "/removephoto"))
    assert photos.current(conn, me(conn)["id"]) is None and any("Photo removed" in t for t in h.sent_to(USER))
    run(h, h.text(USER, "/removephoto"))
    assert any("no profile photo" in t for t in h.sent_to(USER))


def test_only_admins_can_remove_someone_elses_photo(harness, conn):
    h = harness
    register(h)
    run(h, h.text(USER, "/photo"))
    run(h, h.photo(USER, "a1", jpeg()))
    pid = me(conn)["id"]
    register(h, 2002)
    run(h, h.text(2002, f"/removephoto {pid}"))                  # a normal participant: the argument is ignored (removes own, none)
    assert photos.current(conn, pid) is not None
    run(h, h.text(ADMIN, f"/removephoto {pid}"))
    assert photos.current(conn, pid) is None
    assert conn.execute("SELECT source FROM profile_photo_history WHERE action='removed'").fetchone()[0] == "admin"


def test_announce_requires_admin_and_group_setup(harness, conn):
    h = harness
    run(h, h.text(USER, "/announce status"))
    assert any("admins only" in t for t in h.sent_to(USER)) and not ann.enabled(conn)
    run(h, h.text(ADMIN, "/announce on"))
    assert any("Choose the group first" in t for t in h.sent_to(ADMIN)) and not ann.enabled(conn)
    run(h, h.text(ADMIN, "/announce here"))                       # in a private chat: explains instead of setting
    assert ann.chat_id(conn) is None
    run(h, h.text(ADMIN, "/announce here", chat_type="supergroup"))
    assert ann.chat_id(conn) == ADMIN                              # (the harness uses the user id as chat id)
    run(h, h.text(ADMIN, "/announce on"))
    assert ann.enabled(conn) and any("Announcements are now <b>ON" in t for t in h.sent_to(ADMIN))
    run(h, h.text(ADMIN, "/announce status"))
    assert any("Announcements are ON" in t for t in h.sent_to(ADMIN))
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action IN ('announce_chat','announce_on')").fetchone()[0] == 2


def test_announce_settings_time_rules_and_non_admin_in_group_is_silent(harness, conn):
    h = harness
    run(h, h.text(ADMIN, "/announce time daily 09:00"))          # before the 10:00 report deadline
    assert any("must not be earlier" in t for t in h.sent_to(ADMIN)) and db.get_setting(conn, "announce_daily_time") == "10:15"
    run(h, h.text(ADMIN, "/announce time daily 11:30"))
    assert db.get_setting(conn, "announce_daily_time") == "11:30"
    run(h, h.text(ADMIN, "/announce set weekly off"))
    assert db.get_setting(conn, "announce_weekly_enabled") == "0"
    before = len(h.calls)
    run(h, h.text(USER, "/announce here", chat_type="supergroup"))
    assert len(h.calls) == before and ann.chat_id(conn) is None


def test_announce_preview_sends_a_picture_to_the_admin_only(harness, conn):
    h = harness
    register(h)
    run(h, h.text(ADMIN, "/announce preview daily"))
    sent = [d for e, d in h.calls if e == "sendPhoto"]
    assert len(sent) == 1 and int(sent[0]["chat_id"]) == ADMIN and "Preview only" in sent[0]["caption"]
    assert conn.execute("SELECT COUNT(*) FROM announcements").fetchone()[0] == 0      # a preview never queues anything
    run(h, h.text(ADMIN, "/announce preview daily not-a-date"))
    assert any("2026-11-09" in t for t in h.sent_to(ADMIN))


def test_weblogin_sends_a_one_time_link_in_private_only(harness, conn):
    import dataclasses
    import webauth
    h = harness
    h.app.bot_data["cfg"] = dataclasses.replace(h.app.bot_data["cfg"], public_url="https://arc.example.com/")
    run(h, h.text(USER, "/weblogin"))
    assert any("not registered" in t for t in h.sent_to(USER))
    register(h)
    run(h, h.text(USER, "/weblogin", chat_type="supergroup"))
    assert conn.execute("SELECT COUNT(*) FROM web_login_tokens").fetchone()[0] == 0          # never created for a group chat
    run(h, h.text(USER, "/weblogin"))
    msg = [t for t in h.sent_to(USER) if "login link" in t][-1]
    assert "https://arc.example.com/login?t=" in msg and "works <b>once</b>" in msg
    token = msg.split("?t=")[1].split()[0].split("\n")[0]
    assert webauth.token_state(conn, token) == "ok" and webauth.redeem(conn, token) is not None


def test_weblogin_without_public_url_and_rate_limit(harness, conn):
    import dataclasses
    h = harness
    register(h)
    h.app.bot_data["cfg"] = dataclasses.replace(h.app.bot_data["cfg"], public_url="")
    run(h, h.text(USER, "/weblogin"))
    assert any("not configured" in t for t in h.sent_to(USER)) and conn.execute("SELECT COUNT(*) FROM web_login_tokens").fetchone()[0] == 0
    h.app.bot_data["cfg"] = dataclasses.replace(h.app.bot_data["cfg"], public_url="https://x.example")
    for _ in range(7):
        tg.limiter._last.clear()
        run(h, h.text(USER, "/weblogin"))
    assert any("several login links" in t for t in h.sent_to(USER))
