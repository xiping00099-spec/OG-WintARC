"""Phase 2.5 website: the interactive (read-only) target checklist, its history, and the guarded image route. Real HTTP."""
import io
import re
from datetime import date, datetime

import pytest
from PIL import Image

import config
import database as db
import media
import targets
from conftest import ADMIN
from test_web import get, no_cache, site, text  # noqa: F401  (fixtures)

D = date


def jpeg(color=(70, 40, 160)):
    buf = io.BytesIO()
    Image.new("RGB", (800, 500), color).save(buf, "JPEG")
    return media.process_image(buf.getvalue())


def clock(m, d, hh):
    config.now_func = lambda: datetime(2026, m, d, hh, 0, tzinfo=config.TZ)


def make(conn, session, person, day, items, image=targets.KEEP, hh=7):
    clock(11, day, hh) if day == 10 else clock(11, 10, hh)
    v = targets.save_list(conn, person, session, D(2026, 11, day), items, image=image)
    clock(11, 10, 20)
    return v


def test_profile_shows_an_interactive_checklist_with_ring_filters_and_percentage(site, conn, session):
    p = site.people[0]
    v = make(conn, session, p, 10, ["Finish optics notes", "Solve 20 problems", "Revise biology", "Sleep by 11"])
    clock(11, 10, 8)
    targets.toggle_item(conn, p["id"], v["items"][0]["id"])
    targets.toggle_item(conn, p["id"], v["items"][1]["id"])
    clock(11, 10, 20)
    page = text(get(site.base + f"/participant/{p['id']}"))
    assert "Daily targets" in page and "2 of 4 tasks done" in page and "2 pending" in page
    assert 'stroke-dasharray="50 100"' in page and ">50%<" in page  # the progress ring
    assert page.count('class="ck done"') == 2 and page.count('class="ck todo"') == 2
    assert 'data-f="todo"' in page and 'data-f="done"' in page and "Pending 2" in page and "Done 2" in page and 'role="group"' in page
    assert re.search(r'<div class="ck-filter"[^>]*hidden', page)  # hidden until the script enables it: no-JS visitors just see every task
    js = get(site.base + "/static/app.js")[1].decode()
    assert "data-ck" in js and "ck-filter" in js
    assert "Finish optics notes" in page and "Tick" not in page  # read-only on the web: ticking happens in Telegram


def test_tomorrows_list_and_empty_state(site, conn, session):
    p, other = site.people[0], site.people[1]
    make(conn, session, p, 11, ["Plan the week"])
    page = text(get(site.base + f"/participant/{p['id']}"))
    assert "Tomorrow" in page and "Plan the week" in page
    empty = text(get(site.base + f"/participant/{other['id']}"))
    assert "No targets set for today yet" in empty


def test_text_is_escaped_everywhere(site, conn, session):
    p = site.people[0]
    make(conn, session, p, 10, ['<script>alert("x")</script>', "<img src=x onerror=alert(1)>"])
    for url in (f"/participant/{p['id']}", "/leaderboard"):
        page = text(get(site.base + url))
        assert "<script>alert" not in page and "<img src=x" not in page
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in text(get(site.base + f"/participant/{p['id']}"))


def test_leaderboard_cell_shows_task_progress_picture_only_and_old_plans(site, conn, session):
    a, b, c = site.people[0], site.people[1], site.people[2]
    v = make(conn, session, a, 10, ["one", "two", "three", "four"])
    clock(11, 10, 8)
    targets.toggle_item(conn, a["id"], v["items"][0]["id"])
    clock(11, 10, 20)
    make(conn, session, b, 10, [], image=jpeg())
    page = text(get(site.base + "/leaderboard"))
    assert "1 of 4 tasks · 25%" in page and "Target image set" in page


def test_history_lists_earlier_days_and_old_style_plans(site, conn, session):
    p = site.people[0]
    conn.execute("INSERT INTO daily_targets(participant_id, session_id, target_date, planned_minutes, planned_physics, submitted_at, updated_at) VALUES(?,?,?,?,?,?,?)",
                 (p["id"], session["id"], "2026-11-03", 480, 40, "2026-11-03T07:00:00+05:30", "2026-11-03T07:00:00+05:30"))
    conn.execute("INSERT INTO target_lists(participant_id, session_id, target_date, created_at, updated_at) VALUES(?,?,?,?,?)", (p["id"], session["id"], "2026-11-05", "2026-11-05T07:00:00+05:30", "2026-11-05T07:00:00+05:30"))
    lid = conn.execute("SELECT id FROM target_lists WHERE target_date='2026-11-05'").fetchone()[0]
    for pos, (t, dn) in enumerate((("Old day task A", 1), ("Old day task B", 0)), 1):
        conn.execute("INSERT INTO target_items(list_id, position, text, done, created_at) VALUES(?,?,?,?,?)", (lid, pos, t, dn, "2026-11-05T07:00:00+05:30"))
    page = text(get(site.base + f"/participant/{p['id']}"))
    assert "Earlier days" in page and "5 Nov, Thu" in page and "1/2 · 50%" in page and "Old day task A" in page
    assert "3 Nov, Tue" in page and "earlier plan" in page and "study 8h" in page and "Physics 40" in page  # the old plan is preserved


# ------------------------------------------------------------------ the image route
def test_image_is_served_with_safe_headers_only_for_visible_lists(site, conn, session):
    p = site.people[0]
    v = make(conn, session, p, 10, ["with picture"], image=jpeg())
    tok = v["media"]["token"]
    page = text(get(site.base + f"/participant/{p['id']}"))
    assert f'href="/media/{tok}.jpg"' in page and f'src="/media/{tok}.jpg"' in page and 'alt="Target image"' in page and 'loading="lazy"' in page
    code, body, headers = get(site.base + f"/media/{tok}.jpg")
    assert code == 200 and headers["Content-Type"] == "image/jpeg" and body[:3] == b"\xff\xd8\xff" and body == media.decode(v["media"])
    assert headers["X-Content-Type-Options"] == "nosniff" and "default-src 'none'" in headers["Content-Security-Policy"]
    assert headers["Cross-Origin-Resource-Policy"] == "same-origin" and "inline" in headers["Content-Disposition"] and "max-age=3600" in headers["Cache-Control"]
    assert get(site.base + f"/media/{tok}.jpg", data=b"x=1")[0] in (404, 405, 501)  # nothing writes through it


@pytest.mark.parametrize("path", ["/media/.jpg", "/media/short.jpg", "/media/" + "a" * 24 + ".jpg", "/media/" + "z" * 24 + ".jpg", "/media/../app.jpg",
                                  "/media/%2e%2e%2fadmin.jpg", "/media/" + "a" * 100 + ".jpg", "/media/1.jpg", "/media/%27%20OR%201%3D1%20--.jpg"])
def test_forged_or_unknown_tokens_are_a_plain_404(site, path):
    code, body, headers = get(site.base + path)
    assert code == 404 and b"jpeg" not in body.lower() and headers["Content-Type"].startswith("text/plain")


def test_hidden_replaced_and_emptied_pictures_are_not_served(site, conn, session):
    p = site.people[0]
    v = make(conn, session, p, 10, ["a"], image=jpeg((10, 10, 10)))
    old = v["media"]["token"]
    assert get(site.base + f"/media/{old}.jpg")[0] == 200
    new = make(conn, session, p, 10, ["a"], image=jpeg((200, 100, 20)))["media"]["token"]  # replaced: the old picture is no longer public
    assert get(site.base + f"/media/{old}.jpg")[0] == 404 and get(site.base + f"/media/{new}.jpg")[0] == 200
    targets.set_hidden(conn, v["list"]["id"], True, ADMIN, "inappropriate")  # an admin hides the list: picture and text disappear
    assert get(site.base + f"/media/{new}.jpg")[0] == 404
    page = text(get(site.base + f"/participant/{p['id']}"))
    assert "No targets set for today yet" in page and "/media/" not in page
    targets.set_hidden(conn, v["list"]["id"], False, ADMIN)
    conn.execute("UPDATE media SET data='' WHERE token=?", (new,))  # as after restoring a lean backup that had no picture bytes
    assert get(site.base + f"/media/{new}.jpg")[0] == 404
    assert "/media/" not in text(get(site.base + f"/participant/{p['id']}"))  # no broken <img> either


def test_private_data_never_reaches_the_new_pages_or_headers(site, conn, session):
    p = site.people[0]
    make(conn, session, p, 10, ["private-looking task"], image=jpeg())
    page = text(get(site.base + f"/participant/{p['id']}"))
    for private in ("telegram_user_id", "7000", "7001", "owner_participant_id", "sha256", "hidden_reason"):
        assert private not in page
