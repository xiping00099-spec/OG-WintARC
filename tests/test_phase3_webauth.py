"""Phase 3: participant website login (one-time links, hashed storage, sessions, CSRF)."""
from datetime import timedelta

import pytest

import config
import database as db
import participants as ppl
import webauth
from conftest import FAKE_NOW
from utils import ValidationError


def test_link_works_once_and_only_hashes_are_stored(conn, alice):
    raw = webauth.create_login_token(conn, alice["id"])
    stored = " ".join(str(v) for r in conn.execute("SELECT * FROM web_login_tokens") for v in tuple(r))
    assert raw not in stored and len(raw) >= 40
    assert webauth.token_state(conn, raw) == "ok"
    sid, csrf, pid = webauth.redeem(conn, raw)
    assert pid == alice["id"] and webauth.token_state(conn, raw) == "used"
    assert webauth.redeem(conn, raw) is None                                   # a second click / replay fails
    dump = " ".join(str(v) for r in conn.execute("SELECT * FROM web_sessions") for v in tuple(r))
    assert sid not in dump                                                      # the cookie value is not stored either
    assert webauth.lookup(conn, sid)["id"] == alice["id"] and webauth.lookup(conn, sid)["csrf"] == csrf


def test_token_expires_and_garbage_is_rejected(conn, alice):
    raw = webauth.create_login_token(conn, alice["id"])
    late = FAKE_NOW + timedelta(minutes=11)
    assert webauth.token_state(conn, raw, late) == "expired" and webauth.redeem(conn, raw, late) is None
    for junk in ("", "x", "a" * 30, None, "../../etc/passwd" * 3):
        assert webauth.token_state(conn, junk) == "unknown" and webauth.redeem(conn, junk) is None
    assert webauth.lookup(conn, "nope") is None and webauth.lookup(conn, None) is None


def test_a_newer_link_cancels_the_older_one(conn, alice):
    old = webauth.create_login_token(conn, alice["id"])
    new = webauth.create_login_token(conn, alice["id"])
    assert webauth.token_state(conn, old) == "used" and webauth.redeem(conn, old) is None
    assert webauth.redeem(conn, new) is not None


def test_hourly_limit(conn, alice, bob):
    for _ in range(webauth.LINKS_PER_HOUR):
        webauth.create_login_token(conn, alice["id"])
    with pytest.raises(ValidationError):
        webauth.create_login_token(conn, alice["id"])
    assert webauth.create_login_token(conn, bob["id"])                         # per participant, not global
    assert webauth.create_login_token(conn, alice["id"], FAKE_NOW + timedelta(hours=1, minutes=1))


def test_session_expiry_logout_and_everywhere(conn, alice):
    sid, _, _ = webauth.redeem(conn, webauth.create_login_token(conn, alice["id"]))
    assert webauth.lookup(conn, sid, FAKE_NOW + timedelta(days=13))
    assert webauth.lookup(conn, sid, FAKE_NOW + timedelta(days=15)) is None
    assert webauth.logout(conn, sid) is True and webauth.lookup(conn, sid) is None and webauth.logout(conn, sid) is False
    s1, _, _ = webauth.redeem(conn, webauth.create_login_token(conn, alice["id"]))
    s2, _, _ = webauth.redeem(conn, webauth.create_login_token(conn, alice["id"]))
    pending = webauth.create_login_token(conn, alice["id"])
    assert webauth.logout_everywhere(conn, alice["id"]) == 2
    assert webauth.lookup(conn, s1) is None and webauth.lookup(conn, s2) is None and webauth.redeem(conn, pending) is None


def test_deactivated_participant_loses_access_at_once(conn, alice, session):
    sid, _, _ = webauth.redeem(conn, webauth.create_login_token(conn, alice["id"]))
    ppl.set_active(conn, alice["id"], False, 111)
    assert webauth.lookup(conn, sid) is None
    again = webauth.create_login_token(conn, alice["id"])
    assert webauth.redeem(conn, again) is None


def test_csrf_comparison_and_purge(conn, alice):
    sid, csrf, _ = webauth.redeem(conn, webauth.create_login_token(conn, alice["id"]))
    assert webauth.csrf_ok(csrf, csrf) and not webauth.csrf_ok(csrf, "x") and not webauth.csrf_ok(csrf, None) and not webauth.csrf_ok("", "")
    assert webauth.purge(conn, FAKE_NOW + timedelta(days=30)) >= 2
    assert conn.execute("SELECT COUNT(*) FROM web_sessions").fetchone()[0] == 0
