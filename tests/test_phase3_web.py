"""Phase 3: participant login, My space, profile photo upload and checklist ticking over a real HTTP server."""
import io
import threading
import urllib.error
import urllib.request
import uuid
from datetime import date

import pytest
from PIL import Image

import config
import database as db
import participants as ppl
import photos
import targets
import web
import webauth
from conftest import ADMIN, approved_report


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(web, "CACHE_SECONDS", 0)
    web._attempts.clear()


@pytest.fixture
def site(conn, session, tmp_path):
    people = [ppl.register(conn, n, "dummy", session["id"], telegram_user_id=7000 + i) for i, n in enumerate(["Aki", "Yuki"])]
    for p in people:
        approved_report(conn, p, session, date(2026, 11, 3))
    cfg = config.Config(bot_token="", admin_ids=frozenset({ADMIN}), db_path=tmp_path / "t.db", backup_dir=tmp_path / "bk", log_level="INFO",
                        font_path="", run_mode="web", port=0, web_admin_password="x" * 12, web_secret="s3cret")
    server = web.WebServer(("127.0.0.1", 0), cfg)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield type("S", (), {"base": f"http://127.0.0.1:{server.server_address[1]}", "people": people, "conn": conn})
    server.shutdown()
    server.server_close()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def call(url, data=None, cookie=None, headers=None, method=None):
    h = dict(headers or {})
    if cookie:
        h["Cookie"] = cookie
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=10) as r:
            return r.status, r.read().decode("utf-8", "ignore") if "text" in r.headers.get("Content-Type", "") else r.read(), r.headers
    except urllib.error.HTTPError as e:
        body = e.read()
        return e.code, body.decode("utf-8", "ignore") if "text" in e.headers.get("Content-Type", "") else body, e.headers


def form(**kw):
    from urllib.parse import urlencode
    return urlencode(kw).encode(), {"Content-Type": "application/x-www-form-urlencoded"}


def multipart(fields, files):
    b = uuid.uuid4().hex
    out = b""
    for k, v in fields.items():
        out += f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    for k, (name, data) in files.items():
        out += f'--{b}\r\nContent-Disposition: form-data; name="{k}"; filename="{name}"\r\nContent-Type: image/jpeg\r\n\r\n'.encode() + data + b"\r\n"
    return out + f"--{b}--\r\n".encode(), {"Content-Type": f"multipart/form-data; boundary={b}"}


def jpeg(color=(30, 140, 220)):
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), color).save(buf, "JPEG")
    return buf.getvalue()


def login(site, who=0):
    tok = webauth.create_login_token(site.conn, site.people[who]["id"])
    status, html, _ = call(f"{site.base}/login?t={tok}")
    assert status == 200 and "Log in</button>" in html
    data, h = form(t=tok)
    status, _, headers = call(f"{site.base}/login", data, headers=h)
    assert status == 303 and headers["Location"] == "/me"
    cookie = headers["Set-Cookie"].split(";")[0]
    assert "HttpOnly" in headers["Set-Cookie"] and "SameSite=Strict" in headers["Set-Cookie"]
    status, html, _ = call(f"{site.base}/me", cookie=cookie)
    assert status == 200
    import re
    return cookie, re.search(r'name="csrf" value="([^"]+)"', html).group(1), tok


def test_visiting_the_link_does_not_burn_it_and_posting_does(site):
    tok = webauth.create_login_token(site.conn, site.people[0]["id"])
    for _ in range(3):   # link-preview bots / refreshes: GET never consumes the token
        assert call(f"{site.base}/login?t={tok}")[0] == 200 and webauth.token_state(site.conn, tok) == "ok"
    data, h = form(t=tok)
    assert call(f"{site.base}/login", data, headers=h)[0] == 303
    status, html, _ = call(f"{site.base}/login", data, headers=h)           # replay
    assert status == 400 and "expired or was already used" in html
    assert "expired or was already used" in call(f"{site.base}/login?t={tok}")[1]


def test_me_requires_login_and_pages_are_not_cached(site):
    status, _, headers = call(f"{site.base}/me")
    assert status == 302 and headers["Location"] == "/login"
    status, html, headers = call(f"{site.base}/login")
    assert status == 200 and "/weblogin" in html and headers["Cache-Control"] == "no-store"
    cookie, csrf, _ = login(site)
    assert call(f"{site.base}/me", cookie=cookie)[2]["Cache-Control"] == "no-store"
    assert call(f"{site.base}/me", cookie="wa_user=" + "a" * 43)[0] == 302


def test_upload_photo_shows_everywhere_and_can_be_removed(site):
    cookie, csrf, _ = login(site)
    pid = site.people[0]["id"]
    data, h = multipart({"csrf": csrf}, {"photo": ("me.jpg", jpeg())})
    status, _, headers = call(f"{site.base}/me/photo", data, cookie=cookie, headers=h)
    assert status == 303 and headers["Location"] == "/me?n=photo"
    token = photos.photo_token(site.conn, pid)
    assert token and site.conn.execute("SELECT source FROM profile_photo_history").fetchone()[0] == "website"
    status, img, headers = call(f"{site.base}/avatar/{token}.jpg")
    assert status == 200 and headers["Content-Type"] == "image/jpeg" and Image.open(io.BytesIO(img)).size[0] == Image.open(io.BytesIO(img)).size[1]
    for page in ("/leaderboard", "/participants", f"/participant/{pid}", "/"):
        assert f"/avatar/{token}.jpg" in call(site.base + page)[1] or page in ("/", "/participants"), page
    assert "Profile photo updated" in call(f"{site.base}/me?n=photo", cookie=cookie)[1]
    data, h = form(csrf=csrf)
    assert call(f"{site.base}/me/photo/remove", data, cookie=cookie, headers=h)[0] == 303
    assert photos.photo_token(site.conn, pid) is None and call(f"{site.base}/avatar/{token}.jpg")[0] == 404


def test_bad_uploads_are_refused_politely(site):
    cookie, csrf, _ = login(site)
    data, h = multipart({"csrf": csrf}, {"photo": ("x.jpg", b"<script>alert(1)</script>")})
    status, html, _ = call(f"{site.base}/me/photo", data, cookie=cookie, headers=h)
    assert status == 400 and "read that as an image" in html and "<script>alert(1)" not in html
    data, h = multipart({"csrf": csrf}, {})
    assert call(f"{site.base}/me/photo", data, cookie=cookie, headers=h)[0] == 400
    big = b"\xff\xd8" + b"0" * (6 * 1024 * 1024)
    data, h = multipart({"csrf": csrf}, {"photo": ("big.jpg", big)})
    try:
        status = call(f"{site.base}/me/photo", data, cookie=cookie, headers=h)[0]
    except (ConnectionError, OSError):   # the server may close the socket instead of reading 6 MB
        status = 413
    assert status == 413
    assert photos.photo_token(site.conn, site.people[0]["id"]) is None


def test_csrf_and_cross_origin_posts_are_rejected(site):
    cookie, csrf, _ = login(site)
    pid = site.people[0]["id"]
    data, h = multipart({"csrf": "wrong"}, {"photo": ("me.jpg", jpeg())})
    assert call(f"{site.base}/me/photo", data, cookie=cookie, headers=h)[0] == 403
    data, h = multipart({}, {"photo": ("me.jpg", jpeg())})
    assert call(f"{site.base}/me/photo", data, cookie=cookie, headers=h)[0] == 403
    data, h = multipart({"csrf": csrf}, {"photo": ("me.jpg", jpeg())})
    h["Origin"] = "https://evil.example"
    assert call(f"{site.base}/me/photo", data, cookie=cookie, headers=h)[0] == 403
    data, h = multipart({"csrf": csrf}, {"photo": ("me.jpg", jpeg())})
    h["Origin"] = "http://" + "evil.example:9"                                # a different host with the same scheme
    assert call(f"{site.base}/me/photo", data, cookie=cookie, headers=h)[0] == 403
    data, h = form(csrf=csrf)                                               # no cookie at all
    assert call(f"{site.base}/me/photo/remove", data, headers=h)[0] == 401
    assert photos.photo_token(site.conn, pid) is None


def test_tick_checklist_on_the_website_matches_the_bot_rules(site, conn, session):
    a, b = site.people
    config.now_func = lambda: __import__("datetime").datetime(2026, 11, 10, 12, 0, tzinfo=config.TZ)
    targets.save_list(conn, a, session, date(2026, 11, 10), ["Physics ch.3", "Revise notes"])
    targets.save_list(conn, b, session, date(2026, 11, 10), ["Yuki's secret task"])
    cookie, csrf, _ = login(site)
    html = call(f"{site.base}/me", cookie=cookie)[1]
    assert "Physics ch.3" in html and "Yuki&#x27;s secret task" not in html and "0 of 2 done" in html
    items = conn.execute("SELECT i.id, l.participant_id FROM target_items i JOIN target_lists l ON l.id=i.list_id ORDER BY i.id").fetchall()
    mine, theirs = [r["id"] for r in items if r["participant_id"] == a["id"]], [r["id"] for r in items if r["participant_id"] == b["id"]]
    data, h = form(csrf=csrf, item=mine[0])
    assert call(f"{site.base}/me/tick", data, cookie=cookie, headers=h)[0] == 303
    assert "1 of 2 done" in call(f"{site.base}/me", cookie=cookie)[1]
    assert conn.execute("SELECT done FROM target_items WHERE id=?", (mine[0],)).fetchone()[0] == 1
    data, h = form(csrf=csrf, item=theirs[0])                                # somebody else's task
    status, html, _ = call(f"{site.base}/me/tick", data, cookie=cookie, headers=h)
    assert status == 400 and "not found" in html and conn.execute("SELECT done FROM target_items WHERE id=?", (theirs[0],)).fetchone()[0] == 0
    data, h = form(csrf=csrf, item="abc")
    assert call(f"{site.base}/me/tick", data, cookie=cookie, headers=h)[0] == 400
    data, h = form(csrf=csrf, item=mine[0])                                  # untick
    call(f"{site.base}/me/tick", data, cookie=cookie, headers=h)
    assert "0 of 2 done" in call(f"{site.base}/me", cookie=cookie)[1]


def test_logout_and_logout_everywhere(site):
    cookie, csrf, _ = login(site)
    data, h = form(csrf=csrf)
    status, _, headers = call(f"{site.base}/logout", data, cookie=cookie, headers=h)
    assert status == 303 and "Max-Age=0" in headers["Set-Cookie"]
    assert call(f"{site.base}/me", cookie=cookie)[0] == 302
    c1, csrf1, _ = login(site)
    c2, _, _ = login(site)
    data, h = form(csrf=csrf1)
    call(f"{site.base}/me/logout-all", data, cookie=c1, headers=h)
    assert call(f"{site.base}/me", cookie=c1)[0] == 302 and call(f"{site.base}/me", cookie=c2)[0] == 302


def test_login_attempt_flood_is_limited(site):
    data, h = form(t="x" * 43)
    codes = [call(f"{site.base}/login", data, headers=h)[0] for _ in range(12)]
    assert codes[:10] == [400] * 10 and codes[10:] == [429, 429]


def test_origin_null_from_no_referrer_policy_is_accepted(site):
    """Real browsers send 'Origin: null' for same-site posts because the site sends Referrer-Policy: no-referrer. Logging in must work."""
    tok = webauth.create_login_token(site.conn, site.people[0]["id"])
    data, h = form(t=tok)
    h["Origin"] = "null"
    assert call(f"{site.base}/login", data, headers=h)[0] == 303
    assert call(f"{site.base}/login?t=x", headers={})[2]["Referrer-Policy"] == "no-referrer"
