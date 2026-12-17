"""Phase 3: profile photos (shared by Telegram, website and announcements) and their persistence."""
import io
import sqlite3

import pytest
from PIL import Image

import database as db
import dbconn
import media
import photos
import participants as ppl
from utils import ValidationError


def jpeg(w=800, h=600, color=(200, 30, 30), fmt="JPEG"):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, fmt)
    return buf.getvalue()


def test_avatar_is_square_small_and_metadata_free(conn, alice):
    row = photos.set_photo(conn, alice, jpeg(1600, 900), "telegram")
    assert row["kind"] == "avatar" and row["width"] == row["height"] <= media.AVATAR_SIDE
    assert row["bytes"] <= media.MAX_AVATAR_BYTES
    img = Image.open(io.BytesIO(media.decode(row)))
    assert img.format == "JPEG" and img.width == img.height and not img.getexif()
    assert photos.photo_token(conn, alice["id"]) == row["token"]


def test_bad_uploads_are_refused_with_safe_messages(conn, alice):
    for raw in (b"", b"<html>not an image</html>", b"GIF89a" + b"\0" * 50):
        with pytest.raises(ValidationError):
            photos.set_photo(conn, alice, raw, "website")
    assert photos.current(conn, alice["id"]) is None


def test_replace_erases_old_bytes_and_keeps_history(conn, alice):
    first = photos.set_photo(conn, alice, jpeg(color=(10, 200, 10)), "telegram")
    second = photos.set_photo(conn, alice, jpeg(color=(10, 10, 200)), "website")
    assert photos.photo_token(conn, alice["id"]) == second["token"] != first["token"]
    assert conn.execute("SELECT data FROM media WHERE id=?", (first["id"],)).fetchone()[0] == ""   # old picture is gone
    assert not photos.is_public_avatar(conn, conn.execute("SELECT * FROM media WHERE id=?", (first["id"],)).fetchone())
    hist = photos.history(conn, alice["id"])
    assert [(h["action"], h["source"]) for h in hist] == [("set", "website"), ("set", "telegram")]
    # the very same picture coming back is restored, not left blank
    again = photos.set_photo(conn, alice, jpeg(color=(10, 200, 10)), "telegram")
    assert again["data"] != "" and photos.current(conn, alice["id"])["token"] == again["token"]


def test_remove_and_sync_between_people(conn, alice, bob):
    photos.set_photo(conn, alice, jpeg(), "telegram")
    photos.set_photo(conn, bob, jpeg(color=(1, 2, 3)), "website")
    assert set(photos.tokens_for(conn)) == {alice["id"], bob["id"]}
    assert photos.remove_photo(conn, alice, "website") is True and photos.remove_photo(conn, alice, "website") is False
    assert set(photos.tokens_for(conn)) == {bob["id"]} and photos.current(conn, alice["id"]) is None
    assert any(r["action"] == "removed" for r in photos.history(conn, alice["id"]))
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action IN ('photo_set','photo_removed')").fetchone()[0] == 3


def test_circle_image_and_missing_photo(conn, alice, bob):
    photos.set_photo(conn, alice, jpeg(), "telegram")
    c = photos.circle_image(conn, alice["id"], 96)
    assert c.size == (96, 96) and c.mode == "RGBA" and c.getpixel((0, 0))[3] == 0 and c.getpixel((48, 48))[3] == 255
    assert photos.circle_image(conn, bob["id"], 96) is None


def test_backups_keep_avatar_bytes_but_not_target_pictures(conn, alice, tmp_path):
    photos.set_photo(conn, alice, jpeg(), "telegram")
    media.store_image(conn, media.process_image(jpeg(color=(9, 9, 9))), alice["id"], "target")
    target = tmp_path / "snap.db"
    dbconn.dump_to_sqlite(conn, target)
    snap = sqlite3.connect(target)
    kinds = dict(snap.execute("SELECT kind, length(data) FROM media").fetchall())
    assert kinds["avatar"] > 0 and kinds["target"] == 0
    assert snap.execute("SELECT COUNT(*) FROM profile_photos").fetchone()[0] == 1
