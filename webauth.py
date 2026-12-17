"""
webauth.py - participant login for the website, WITHOUT passwords.

Flow: the participant sends /weblogin to the bot (proving who they are through Telegram) -> the bot replies with a one-time link ->
the link opens a page with a "Log in" button -> the button (a POST) redeems the token and sets a session cookie.

Security properties (each is covered by tests/test_phase3_webauth.py):
* Tokens and session ids are long random values; ONLY their SHA-256 hashes are stored, so a database backup or a read-only
  database leak never contains a usable link or cookie.
* A login token works once, expires after `web_login_minutes` (default 10) and a newer link cancels older unused ones.
* Redeeming is an atomic compare-and-set (UPDATE ... WHERE used_at IS NULL): two simultaneous clicks cannot both succeed.
* At most 5 links per participant per hour (nobody can be spammed through the bot).
* A session lasts `web_session_days` (default 14), can be ended by the participant (log out / log out everywhere) and every
  participant who is deactivated or removed from the session loses access immediately.
* Each session has its own CSRF token; every state-changing request must present it.
"""
import hashlib
import hmac
import secrets
from datetime import timedelta

import config
import database as db
from utils import ValidationError

LINKS_PER_HOUR = 5


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _int_setting(conn, key, default) -> int:
    try:
        return max(1, int(db.get_setting(conn, key, str(default))))
    except ValueError:
        return default


def create_login_token(conn, participant_id, now=None) -> str:
    """Returns the RAW token (shown once, never stored). Raises ValidationError when the hourly limit is reached."""
    now = now or config.now()
    with db.transaction(conn):
        recent = conn.execute("SELECT COUNT(*) FROM web_login_tokens WHERE participant_id=? AND created_at>=?",
                              (participant_id, (now - timedelta(hours=1)).isoformat(timespec="seconds"))).fetchone()[0]
        if recent >= LINKS_PER_HOUR:
            raise ValidationError("You asked for several login links in the last hour. Please use the latest one, or try again later.")
        conn.execute("UPDATE web_login_tokens SET used_at=? WHERE participant_id=? AND used_at IS NULL",
                     (now.isoformat(timespec="seconds"), participant_id))   # a newer link cancels older unused ones
        raw = secrets.token_urlsafe(32)
        minutes = _int_setting(conn, "web_login_minutes", 10)
        conn.execute("INSERT INTO web_login_tokens(token_hash, participant_id, created_at, expires_at) VALUES(?,?,?,?)",
                     (_hash(raw), participant_id, now.isoformat(timespec="seconds"), (now + timedelta(minutes=minutes)).isoformat(timespec="seconds")))
    return raw


def token_state(conn, raw, now=None) -> str:
    """'ok' | 'used' | 'expired' | 'unknown' - read-only, used to decide what the login page shows (never consumes anything)."""
    now = now or config.now()
    if not isinstance(raw, str) or not 20 <= len(raw) <= 100:
        return "unknown"
    row = conn.execute("SELECT used_at, expires_at FROM web_login_tokens WHERE token_hash=?", (_hash(raw),)).fetchone()
    if row is None:
        return "unknown"
    if row["used_at"]:
        return "used"
    return "expired" if row["expires_at"] < now.isoformat(timespec="seconds") else "ok"


def redeem(conn, raw, now=None):
    """Consume a login token and start a session. Returns (raw_session_id, csrf, participant_id) or None."""
    now = now or config.now()
    if token_state(conn, raw, now) != "ok":
        return None
    th = _hash(raw)
    with db.transaction(conn):
        cur = conn.execute("UPDATE web_login_tokens SET used_at=? WHERE token_hash=? AND used_at IS NULL AND expires_at>=?",
                           (now.isoformat(timespec="seconds"), th, now.isoformat(timespec="seconds")))
        if cur.rowcount != 1:     # somebody else (or a double click) got there first
            return None
        pid = conn.execute("SELECT participant_id FROM web_login_tokens WHERE token_hash=?", (th,)).fetchone()[0]
        p = conn.execute("SELECT is_active FROM participants WHERE id=?", (pid,)).fetchone()
        if p is None or not p["is_active"]:
            return None
        sid, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        days = _int_setting(conn, "web_session_days", 14)
        conn.execute("INSERT INTO web_sessions(sid_hash, participant_id, csrf, created_at, expires_at, last_seen) VALUES(?,?,?,?,?,?)",
                     (_hash(sid), pid, csrf, now.isoformat(timespec="seconds"), (now + timedelta(days=days)).isoformat(timespec="seconds"),
                      now.isoformat(timespec="seconds")))
        db.audit(conn, 0, "web_login", "participant", pid)
    return sid, csrf, pid


def lookup(conn, raw_sid, now=None):
    """READ-ONLY: the (session row + participant) for a cookie value, or None. Safe to call on the website's read-only connection."""
    now = now or config.now()
    if not isinstance(raw_sid, str) or not 20 <= len(raw_sid) <= 100:
        return None
    return conn.execute(
        "SELECT s.csrf, s.expires_at, p.* FROM web_sessions s JOIN participants p ON p.id=s.participant_id "
        "WHERE s.sid_hash=? AND s.revoked=0 AND s.expires_at>=? AND p.is_active=1",
        (_hash(raw_sid), now.isoformat(timespec="seconds"))).fetchone()


def csrf_ok(expected: str, given: str) -> bool:
    return bool(expected) and isinstance(given, str) and hmac.compare_digest(expected.encode(), given.encode())


def logout(conn, raw_sid) -> bool:
    with db.transaction(conn):
        cur = conn.execute("UPDATE web_sessions SET revoked=1 WHERE sid_hash=? AND revoked=0", (_hash(raw_sid),))
    return cur.rowcount == 1


def logout_everywhere(conn, participant_id) -> int:
    with db.transaction(conn):
        cur = conn.execute("UPDATE web_sessions SET revoked=1 WHERE participant_id=? AND revoked=0", (participant_id,))
        conn.execute("UPDATE web_login_tokens SET used_at=? WHERE participant_id=? AND used_at IS NULL", (config.now_iso(), participant_id))
        db.audit(conn, 0, "web_logout_everywhere", "participant", participant_id, {"sessions": cur.rowcount})
    return cur.rowcount


def purge(conn, now=None) -> int:
    """Delete long-expired tokens and sessions (housekeeping)."""
    now = now or config.now()
    cutoff = (now - timedelta(days=2)).isoformat(timespec="seconds")
    with db.transaction(conn):
        a = conn.execute("DELETE FROM web_login_tokens WHERE expires_at<?", (cutoff,)).rowcount
        b = conn.execute("DELETE FROM web_sessions WHERE expires_at<? OR (revoked=1 AND last_seen<?)", (cutoff, cutoff)).rowcount
    return a + b
