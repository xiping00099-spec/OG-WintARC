"""Phase 2.5: image validation, shrinking and persistent storage (untrusted uploads)."""
import base64
import io
import os
import random

import pytest
from PIL import Image

import media
from utils import ValidationError


def encode(img, fmt="JPEG", **kw):
    buf = io.BytesIO()
    img.save(buf, fmt, **kw)
    return buf.getvalue()


def noisy(w, h, seed=1):
    rnd = random.Random(seed)
    img = Image.new("RGB", (w, h))
    img.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)) for _ in range(w * h)])
    return img


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_valid_formats_become_a_small_clean_jpeg(fmt):
    out = media.process_image(encode(Image.new("RGB", (800, 600), (30, 90, 200)), fmt))
    assert out.mime == "image/jpeg" and out.data[:3] == b"\xff\xd8\xff" and (out.width, out.height) == (800, 600)
    assert Image.open(io.BytesIO(out.data)).format == "JPEG"


def test_big_noisy_photo_is_shrunk_under_the_byte_cap():
    raw = encode(noisy(1600, 1200), "JPEG", quality=85)
    assert 500_000 < len(raw) < media.MAX_UPLOAD_BYTES  # a realistic big photo
    out = media.process_image(raw)
    assert len(out.data) <= media.MAX_STORED_BYTES and max(out.width, out.height) <= media.MAX_SIDE
    assert out.width / out.height == pytest.approx(4 / 3, rel=0.02)  # same shape
    assert max(out.width, out.height) < 1600  # and it really was reduced


def test_metadata_gps_and_exif_are_stripped_and_orientation_is_applied():
    img = Image.new("RGB", (400, 200), (200, 50, 50))
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 degrees when displayed
    exif[0x010F] = "SecretCameraMaker"
    exif[0x8825] = {1: "N", 2: (12.0, 30.0, 0.0)}  # GPS block
    raw = encode(img, "JPEG", exif=exif)
    assert b"SecretCameraMaker" in raw
    out = media.process_image(raw)
    assert b"SecretCameraMaker" not in out.data and b"Exif" not in out.data and not Image.open(io.BytesIO(out.data)).getexif()
    assert (out.width, out.height) == (200, 400)  # orientation honoured, then forgotten


def test_transparent_png_is_flattened_not_rejected():
    rgba = Image.new("RGBA", (300, 300), (255, 0, 0, 0))
    out = media.process_image(encode(rgba, "PNG"))
    assert Image.open(io.BytesIO(out.data)).mode == "RGB"


@pytest.mark.parametrize("name,raw", [
    ("empty", b""), ("text", b"hello, this is not an image"), ("html", b"<html><script>alert(1)</script></html>"),
    ("svg", b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'), ("random", os.urandom(5000)),
    ("php-in-jpeg-name", b"<?php system($_GET['x']); ?>"), ("truncated-header", b"\xff\xd8\xff\xe0\x00\x10JFIF"),
])
def test_non_images_are_refused_with_a_friendly_message(name, raw):
    with pytest.raises(ValidationError):
        media.process_image(raw)


def test_valid_header_with_corrupt_body_is_refused():
    raw = encode(noisy(300, 300), "PNG")
    with pytest.raises(ValidationError, match="damaged|couldn't read"):
        media.process_image(raw[: len(raw) // 2])


def test_decompression_bomb_is_refused_before_decoding():
    bomb = encode(Image.new("1", (30000, 30000)), "PNG")  # a few KB on disk, 900 million pixels when decoded
    assert len(bomb) < 200_000  # ~100 KB on disk
    with pytest.raises(ValidationError, match="too many pixels"):
        media.process_image(bomb)


def test_oversized_upload_is_refused():
    with pytest.raises(ValidationError, match="too large"):
        media.process_image(b"\xff\xd8\xff" + b"0" * (media.MAX_UPLOAD_BYTES + 1))


def test_animated_images_and_gifs_are_refused():
    frames = [Image.new("RGB", (50, 50), c) for c in ((255, 0, 0), (0, 255, 0), (0, 0, 255))]
    gif = io.BytesIO()
    frames[0].save(gif, "GIF", save_all=True, append_images=frames[1:], duration=100, loop=0)
    with pytest.raises(ValidationError, match="not accepted"):
        media.process_image(gif.getvalue())
    webp = io.BytesIO()
    frames[0].save(webp, "WEBP", save_all=True, append_images=frames[1:], duration=100)
    with pytest.raises(ValidationError, match="Animated"):
        media.process_image(webp.getvalue())


def test_storage_roundtrip_dedup_and_unguessable_tokens(conn):
    out = media.process_image(encode(noisy(500, 400), "JPEG"))
    row = media.store_image(conn, out, owner_participant_id=7)
    assert len(row["token"]) == 24 and row["bytes"] == len(out.data) and row["sha256"]
    assert media.decode(media.get_by_token(conn, row["token"])) == out.data  # byte-for-byte, via base64 TEXT
    assert base64.b64decode(row["data"]) == out.data
    again = media.store_image(conn, out, owner_participant_id=7)
    assert again["id"] == row["id"]  # the same picture from the same person is stored once
    other = media.store_image(conn, out, owner_participant_id=8)
    assert other["id"] != row["id"] and other["token"] != row["token"]
    for bad in ("../etc/passwd", "1", "g" * 24, "a" * 23, "A" * 25, None, 123, "x" * 24):
        assert media.get_by_token(conn, bad) is None


# ------------------------------------------------------------------ backups never balloon with pictures, and a restore never loses live ones
def _db_with_picture(conn):
    import io as _io
    raw = _io.BytesIO()
    noisy(900, 700, seed=3).save(raw, "JPEG", quality=90)
    return media.store_image(conn, media.process_image(raw.getvalue()), owner_participant_id=1)


def test_backups_keep_picture_rows_but_not_the_bytes_unless_asked(conn, tmp_path):
    import sqlite3
    import dbconn
    row = _db_with_picture(conn)
    dbconn.dump_to_sqlite(conn, tmp_path / "lean.db")
    lean = sqlite3.connect(tmp_path / "lean.db")
    token, data, nbytes = lean.execute("SELECT token, data, bytes FROM media").fetchone()
    assert (token, data, nbytes) == (row["token"], "", row["bytes"])  # the row, token and size are kept; only the payload is left out
    assert (tmp_path / "lean.db").stat().st_size < 0.5 * len(row["data"]) + 300_000  # the file is far smaller than the picture text
    conn.execute("UPDATE bot_settings SET value='1' WHERE key='backup_include_media'")
    dbconn.dump_to_sqlite(conn, tmp_path / "full.db")
    assert sqlite3.connect(tmp_path / "full.db").execute("SELECT data FROM media").fetchone()[0] == row["data"]


def test_restoring_a_lean_backup_never_wipes_pictures_the_database_still_has(conn, tmp_path):
    import dbconn
    row = _db_with_picture(conn)
    dbconn.dump_to_sqlite(conn, tmp_path / "lean.db")
    dbconn.restore_from_sqlite(conn, tmp_path / "lean.db", force=True, snapshot_dir=tmp_path / "snap")
    assert media.get_by_token(conn, row["token"])["data"] == row["data"]  # the live picture was put back, not replaced by ''
    # a disaster restore into an EMPTY database keeps the row (so references stay valid) with no bytes: the site then shows no picture, not a broken one
    import database as db2
    fresh = db2.open_database(tmp_path / "fresh.db", tmp_path / "bk")
    dbconn.restore_from_sqlite(fresh, tmp_path / "lean.db")
    restored = media.get_by_token(fresh, row["token"])
    assert restored is not None and restored["data"] == "" and restored["sha256"] == row["sha256"]
