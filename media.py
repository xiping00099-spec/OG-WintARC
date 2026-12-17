"""
media.py - validate, shrink and persistently store participant-uploaded images (target images; profile photos later).

Security stance: an upload is untrusted bytes, never a trusted file.
* the format is decided by decoding the content with Pillow (never by the file name or the Telegram-reported type);
* only JPEG, PNG and WebP are accepted (no SVG/GIF/HTML), size and pixel limits are checked BEFORE the image is decoded
  (a tiny file can describe a gigantic image: decompression bomb);
* the image is re-encoded as a fresh baseline JPEG, which drops all metadata (EXIF/GPS), animation and any embedded payload;
* the result is capped in bytes and stored in the database as base64 TEXT, so it survives Render's ephemeral disk and behaves the
  same on SQLite and Turso. It is served only through a random, unguessable token.
"""
import base64
import hashlib
import io
import secrets
from dataclasses import dataclass

from PIL import Image, ImageOps, UnidentifiedImageError

import config
from utils import ValidationError

MAX_UPLOAD_BYTES = 5 * 1024 * 1024        # what we are willing to download and look at
MAX_PIXELS = 36_000_000                   # e.g. 6000 x 6000; larger images are refused before decoding
MAX_SIDE = 1280                           # stored size (longest side)
MAX_STORED_BYTES = 150 * 1024             # hard cap per stored image (base64 makes it ~200 KB of text)
MIN_SIDE = 320
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}
_BG = (9, 6, 15)                          # transparent areas are flattened onto the site's dark background


@dataclass
class Processed:
    data: bytes
    width: int
    height: int
    mime: str = "image/jpeg"


def process_image(raw: bytes) -> Processed:
    """Validate and normalise an upload. Raises ValidationError with a message that is safe to show to the participant."""
    if not raw:
        raise ValidationError("That file is empty.")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ValidationError(f"That image is too large ({len(raw) // 1024 // 1024} MB). Please send one under {MAX_UPLOAD_BYTES // 1024 // 1024} MB.")
    try:
        probe = Image.open(io.BytesIO(raw))
        fmt = probe.format
        width, height = probe.size  # read from the header: nothing is decoded yet
    except Image.DecompressionBombError:  # Pillow's own guard fires inside open() for absurd sizes
        raise ValidationError("That image has too many pixels. Please send a smaller picture.") from None
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        raise ValidationError("I couldn't read that as an image. Please send a JPEG, PNG or WebP picture.") from None
    if fmt not in ALLOWED_FORMATS:
        raise ValidationError(f"{fmt or 'That'} images are not accepted. Please send a JPEG, PNG or WebP picture.")
    if width < 1 or height < 1 or width * height > MAX_PIXELS:
        raise ValidationError("That image has too many pixels. Please send a smaller picture.")
    if getattr(probe, "is_animated", False) and getattr(probe, "n_frames", 1) > 1:
        raise ValidationError("Animated images are not accepted. Please send a still picture.")
    try:
        probe.verify()  # structural check (cheap); the real decode happens on a fresh handle below
        img = Image.open(io.BytesIO(raw))
        img.load()
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise ValidationError("That image looks damaged or incomplete. Please try another one.") from None
    img = ImageOps.exif_transpose(img)  # honour the camera orientation, then forget all metadata
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        flat = Image.new("RGB", rgba.size, _BG)
        flat.paste(rgba, mask=rgba.split()[-1])
        img = flat
    else:
        img = img.convert("RGB")
    scale = min(1.0, MAX_SIDE / max(img.size))
    if scale < 1.0:
        img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.LANCZOS)
    quality = 82
    while True:
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=quality, optimize=True, progressive=False)  # a fresh JPEG: no EXIF, no animation, no extras
        if buf.tell() <= MAX_STORED_BYTES:
            break
        if quality > 48:
            quality -= 8
        elif max(img.size) > MIN_SIDE:
            img = img.resize((max(1, round(img.width * 0.85)), max(1, round(img.height * 0.85))), Image.LANCZOS)
            quality = 70
        else:
            raise ValidationError("I couldn't make that image small enough. Please send a simpler picture.")
    return Processed(buf.getvalue(), img.width, img.height)


def store_image(conn, processed: Processed, owner_participant_id=None, kind="target"):
    """Persist a processed image; the same picture from the same person is stored once. Returns the media row."""
    sha = hashlib.sha256(processed.data).hexdigest()
    row = conn.execute("SELECT * FROM media WHERE sha256=? AND owner_participant_id IS ? AND kind=?", (sha, owner_participant_id, kind)).fetchone()
    if row is not None:
        return row
    token = secrets.token_hex(12)
    cur = conn.execute(
        "INSERT INTO media(token, kind, mime, width, height, bytes, sha256, data, owner_participant_id, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (token, kind, processed.mime, processed.width, processed.height, len(processed.data), sha,
         base64.b64encode(processed.data).decode("ascii"), owner_participant_id, config.now_iso()))
    return conn.execute("SELECT * FROM media WHERE id=?", (cur.lastrowid,)).fetchone()


def get_by_token(conn, token):
    if not isinstance(token, str) or not token.isalnum() or len(token) != 24:
        return None
    return conn.execute("SELECT * FROM media WHERE token=?", (token,)).fetchone()


def get_by_id(conn, media_id):
    return conn.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone() if media_id else None


def decode(row) -> bytes:
    return base64.b64decode(row["data"])


AVATAR_SIDE = 480                         # profile photos are square, stored at this size
MAX_AVATAR_BYTES = 70 * 1024


def process_avatar(raw: bytes) -> Processed:
    """
    A profile photo: validated exactly like any upload (process_image), then centre-cropped to a square and shrunk, so it
    looks right in circles on the website and in announcement images and stays small in the database.
    """
    base = process_image(raw)  # every security rule of process_image applies; the result is a clean JPEG
    img = Image.open(io.BytesIO(base.data))
    img.load()
    side = min(img.size)
    left, top = (img.width - side) // 2, (img.height - side) // 3  # a little above centre keeps faces in frame
    img = img.crop((left, max(0, top), left + side, max(0, top) + side))
    img = img.resize((min(AVATAR_SIDE, side), min(AVATAR_SIDE, side)), Image.LANCZOS)
    quality = 84
    while True:
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=quality, optimize=True, progressive=False)
        if buf.tell() <= MAX_AVATAR_BYTES or quality <= 50:
            break
        quality -= 8
    if buf.tell() > MAX_AVATAR_BYTES:
        img = img.resize((320, 320), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=70, optimize=True, progressive=False)
    return Processed(buf.getvalue(), img.width, img.height)
