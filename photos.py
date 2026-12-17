"""
photos.py - participant profile photos. ONE service used by the Telegram bot, the website and the announcement images, so a
photo set anywhere appears everywhere (profile synchronisation).

* The photo is stored in the database (media table, kind='avatar'), so it survives Render restarts and works the same on Turso.
* One current photo per participant. A replaced photo keeps only its history row (who/when/source): its picture bytes are
  erased, so the database does not grow with every change.
* Every change is recorded in profile_photo_history and the audit log.
* Public by design: a photo appears on the public website and in group announcements ONLY because the participant uploaded it
  themselves (or an admin set it at their request). The participant can remove it at any time (Telegram /photo, website).
"""
import io

from PIL import Image, ImageDraw

import config
import database as db
import media
from utils import ValidationError


def current(conn, participant_id):
    """The media row of the participant's current photo, or None."""
    return conn.execute("SELECT m.* FROM profile_photos p JOIN media m ON m.id=p.media_id WHERE p.participant_id=? AND m.data<>''",
                        (participant_id,)).fetchone()


def photo_token(conn, participant_id):
    row = current(conn, participant_id)
    return row["token"] if row else None


def tokens_for(conn, participant_ids=None):
    """{participant_id: media token} for everybody who has a photo (one query; used by list pages)."""
    rows = conn.execute("SELECT p.participant_id, m.token FROM profile_photos p JOIN media m ON m.id=p.media_id WHERE m.data<>''").fetchall()
    out = {r["participant_id"]: r["token"] for r in rows}
    if participant_ids is not None:
        keep = set(participant_ids)
        out = {k: v for k, v in out.items() if k in keep}
    return out


def set_photo(conn, participant, raw: bytes, source: str, actor_id=None):
    """Validate, store and activate a photo. Raises ValidationError (safe to show) for a bad upload. Returns the media row."""
    if source not in ("telegram", "website", "admin"):
        raise ValueError("unknown photo source")
    processed = media.process_avatar(raw)
    pid = participant["id"]
    with db.transaction(conn):
        row = media.store_image(conn, processed, owner_participant_id=pid, kind="avatar")
        old = conn.execute("SELECT media_id FROM profile_photos WHERE participant_id=?", (pid,)).fetchone()
        now = config.now_iso()
        conn.execute("INSERT INTO profile_photos(participant_id, media_id, source, updated_at) VALUES(?,?,?,?) "
                     "ON CONFLICT(participant_id) DO UPDATE SET media_id=excluded.media_id, source=excluded.source, updated_at=excluded.updated_at",
                     (pid, row["id"], source, now))
        if row["data"] == "":   # the same picture came back after having been erased: restore its bytes
            import base64
            conn.execute("UPDATE media SET data=? WHERE id=?", (base64.b64encode(processed.data).decode("ascii"), row["id"]))
        if old is not None and old["media_id"] != row["id"]:
            conn.execute("UPDATE media SET data='' WHERE id=? AND kind='avatar'", (old["media_id"],))
        conn.execute("INSERT INTO profile_photo_history(participant_id, media_id, action, source, actor_id, created_at) VALUES(?,?,?,?,?,?)",
                     (pid, row["id"], "set", source, actor_id, now))
        db.audit(conn, actor_id if actor_id is not None else 0, "photo_set", "participant", pid, {"source": source, "bytes": row["bytes"]})
    return conn.execute("SELECT * FROM media WHERE id=?", (row["id"],)).fetchone()


def remove_photo(conn, participant, source: str, actor_id=None) -> bool:
    """Remove the photo (bytes are erased). Returns False when there was none."""
    pid = participant["id"]
    with db.transaction(conn):
        old = conn.execute("SELECT media_id FROM profile_photos WHERE participant_id=?", (pid,)).fetchone()
        if old is None:
            return False
        conn.execute("DELETE FROM profile_photos WHERE participant_id=?", (pid,))
        conn.execute("UPDATE media SET data='' WHERE id=? AND kind='avatar'", (old["media_id"],))
        conn.execute("INSERT INTO profile_photo_history(participant_id, media_id, action, source, actor_id, created_at) VALUES(?,?,?,?,?,?)",
                     (pid, old["media_id"], "removed", source, actor_id, config.now_iso()))
        db.audit(conn, actor_id if actor_id is not None else 0, "photo_removed", "participant", pid, {"source": source})
    return True


def history(conn, participant_id, limit=10):
    return conn.execute("SELECT * FROM profile_photo_history WHERE participant_id=? ORDER BY id DESC LIMIT ?", (participant_id, limit)).fetchall()


def is_public_avatar(conn, media_row) -> bool:
    """True only for a participant's CURRENT photo (a replaced or removed one is never served)."""
    return bool(media_row is not None and media_row["kind"] == "avatar" and media_row["data"]
                and conn.execute("SELECT 1 FROM profile_photos WHERE media_id=?", (media_row["id"],)).fetchone())


def circle_image(conn, participant_id, size: int):
    """The participant's photo as a round RGBA image of `size` px for the announcement images, or None when they have no photo."""
    row = current(conn, participant_id)
    if row is None:
        return None
    try:
        img = Image.open(io.BytesIO(media.decode(row))).convert("RGBA").resize((size, size), Image.LANCZOS)
    except Exception:  # noqa: BLE001 - a damaged stored picture must never stop an announcement
        return None
    mask = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, size * 4 - 1, size * 4 - 1], fill=255)
    img.putalpha(mask.resize((size, size), Image.LANCZOS))
    return img
