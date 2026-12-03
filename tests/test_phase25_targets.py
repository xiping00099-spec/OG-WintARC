"""Phase 2.5: personal target checklists (data layer)."""
import inspect
import io
from datetime import date, datetime

import pytest
from PIL import Image

import config
import database as db
import deadlines
import media
import reports
import scoring
import targets
from conftest import ADMIN, approved_report
from utils import ValidationError

D = date


def at(m, d, hh=12, mm=0):
    return datetime(2026, m, d, hh, mm, tzinfo=config.TZ)


def day(n):
    return D(2026, 11, n)


@pytest.fixture(autouse=True)
def _clock():
    config.now_func = lambda: at(11, 10, 7)  # 07:00 on the 10th: before that day's 09:00 target deadline


def image(color=(40, 90, 200), size=(600, 400)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    return media.process_image(buf.getvalue())


def titles(v):
    return [i["text"] for i in v["items"]]


# ------------------------------------------------------------------ creating
def test_create_clean_deduplicate_and_count(conn, session, alice):
    v = targets.save_list(conn, alice, session, day(11), ["  Finish   optics notes ", "Solve 20 organic problems", "finish optics NOTES", "Revise cell biology"])
    assert titles(v) == ["Finish optics notes", "Solve 20 organic problems", "Revise cell biology"]  # whitespace tidied, duplicate dropped
    assert (v["done"], v["total"], v["pct"], v["late"], v["list"]["version"]) == (0, 3, 0, False, 1)
    assert [i["position"] for i in v["items"]] == [1, 2, 3]


def test_late_creation_is_allowed_but_marked_and_locks_nothing_before_the_deadline(conn, session, alice):
    config.now_func = lambda: at(11, 10, 11)  # after the 10th's 09:00 deadline
    v = targets.save_list(conn, alice, session, day(10), ["Study physics"])
    assert v["late"] is True
    with pytest.raises(ValidationError, match="can no longer be edited"):
        targets.save_list(conn, alice, session, day(10), ["Study physics", "Another"])  # editing is only possible before the deadline
    tomorrow = targets.save_list(conn, alice, session, day(11), ["Plan for tomorrow"])
    assert tomorrow["late"] is False


@pytest.mark.parametrize("items,msg", [([""], "cannot be empty"), (["   "], "cannot be empty"), (["x" * 161], "too long"), ([], "at least one task")])
def test_validation(conn, session, alice, items, msg):
    with pytest.raises(ValidationError, match=msg):
        targets.save_list(conn, alice, session, day(11), items)
    assert conn.execute("SELECT COUNT(*) FROM target_lists").fetchone()[0] == 0


def test_item_limit_is_configurable_and_dates_are_restricted(conn, session, alice):
    with pytest.raises(ValidationError, match="too many tasks"):
        targets.save_list(conn, alice, session, day(11), [f"task {i}" for i in range(21)])
    db.set_setting(conn, "checklist_max_items", "30")
    assert targets.save_list(conn, alice, session, day(11), [f"task {i}" for i in range(25)])["total"] == 25
    for bad in (day(9), day(12), D(2026, 12, 1)):
        with pytest.raises(ValidationError, match="today or tomorrow"):
            targets.save_list(conn, alice, session, bad, ["x"])


# ------------------------------------------------------------------ editing, ticking, history
def test_edit_before_deadline_keeps_ticks_and_snapshots_the_old_version(conn, session, alice):
    v = targets.save_list(conn, alice, session, day(10), ["A", "B", "C"])
    config.now_func = lambda: at(11, 10, 8)
    targets.toggle_item(conn, alice["id"], v["items"][0]["id"])
    targets.toggle_item(conn, alice["id"], v["items"][1]["id"])
    edited = targets.save_list(conn, alice, session, day(10), ["A", "C", "D new"])  # B removed, D added
    assert titles(edited) == ["A", "C", "D new"] and [i["done"] for i in edited["items"]] == [1, 0, 0]  # A keeps its tick
    assert edited["list"]["version"] == 2 and edited["done"] == 1 and edited["pct"] == 33
    snap = conn.execute("SELECT * FROM target_list_history WHERE list_id=?", (edited["list"]["id"],)).fetchone()
    assert snap["version"] == 1 and "B" in snap["snapshot"] and snap["actor_id"] == alice["id"]  # the old version is never lost


def test_toggle_rules(conn, session, alice, bob):
    v = targets.save_list(conn, alice, session, day(10), ["A", "B"])
    item = v["items"][0]["id"]
    tomorrow = targets.save_list(conn, alice, session, day(11), ["next day task"])
    with pytest.raises(ValidationError, match="from the day"):
        targets.toggle_item(conn, alice["id"], tomorrow["items"][0]["id"])  # cannot tick tomorrow's tasks today
    with pytest.raises(ValidationError, match="not found"):
        targets.toggle_item(conn, bob["id"], item)  # someone else's task
    with pytest.raises(ValidationError, match="not found"):
        targets.toggle_item(conn, alice["id"], 99999)
    v1, row = targets.toggle_item(conn, alice["id"], item)
    assert row["done"] == 1 and row["done_at"] and (v1["done"], v1["pct"]) == (1, 50)
    v2, row = targets.toggle_item(conn, alice["id"], item)
    assert row["done"] == 0 and row["done_at"] is None and v2["done"] == 0  # untick works
    config.now_func = lambda: at(11, 11, 10, 1)  # the 10th's report deadline (11th 10:00) has passed
    with pytest.raises(ValidationError, match="fixed history"):
        targets.toggle_item(conn, alice["id"], item)


def test_images_attach_keep_replace_and_remove(conn, session, alice):
    only_image = targets.save_list(conn, alice, session, day(11), [], image=image())  # an image instead of a checklist
    assert only_image["total"] == 0 and only_image["media"] is not None and only_image["media"]["owner_participant_id"] == alice["id"]
    both = targets.save_list(conn, alice, session, day(11), ["Task with picture"])  # KEEP: the image stays when only text changes
    assert both["media"]["id"] == only_image["media"]["id"] and titles(both) == ["Task with picture"]
    swapped = targets.save_list(conn, alice, session, day(11), ["Task with picture"], image=image((200, 40, 40)))
    assert swapped["media"]["id"] != only_image["media"]["id"]
    gone = targets.save_list(conn, alice, session, day(11), ["Task with picture"], image=None)
    assert gone["media"] is None
    with pytest.raises(ValidationError, match="at least one task or a target image"):
        targets.save_list(conn, alice, session, day(11), [], image=None)
    assert conn.execute("SELECT COUNT(*) FROM media").fetchone()[0] == 2  # replaced pictures stay stored (they are history)


def test_history_keeps_every_day_and_old_style_targets(conn, session, alice):
    conn.execute("INSERT INTO daily_targets(participant_id, session_id, target_date, planned_minutes, planned_physics, submitted_at, updated_at) VALUES(?,?,?,?,?,?,?)",
                 (alice["id"], session["id"], "2026-11-05", 480, 40, "2026-11-05T07:00:00+05:30", "2026-11-05T07:00:00+05:30"))
    targets.save_list(conn, alice, session, day(10), ["today list"])
    targets.save_list(conn, alice, session, day(11), ["tomorrow list"])
    hist = targets.history(conn, alice["id"], session["id"])
    assert [h["date"] for h in hist] == [day(11), day(10), day(5)]  # newest first
    assert hist[0]["checklist"]["total"] == 1 and hist[2]["checklist"] is None
    assert hist[2]["legacy"]["planned_minutes"] == 480 and hist[2]["legacy"]["planned_physics"] == 40  # the old plan is still there
    assert targets.has_any_target(conn, alice["id"], session["id"], day(5)) and not targets.has_any_target(conn, alice["id"], session["id"], day(7))


def test_summaries_for_the_leaderboard(conn, session, alice, bob):
    v = targets.save_list(conn, alice, session, day(10), ["A", "B", "C", "D"], image=image())
    config.now_func = lambda: at(11, 10, 8)
    targets.toggle_item(conn, alice["id"], v["items"][0]["id"])
    targets.toggle_item(conn, alice["id"], v["items"][1]["id"])
    targets.save_list(conn, bob, session, day(10), [], image=image())
    assert targets.summaries_for_date(conn, session["id"], day(10)) == {alice["id"]: (2, 4, True), bob["id"]: (0, 0, True)}


def test_admin_can_hide_and_unhide_content_with_an_audit_trail(conn, session, alice):
    v = targets.save_list(conn, alice, session, day(10), ["questionable text"])
    targets.set_hidden(conn, v["list"]["id"], True, ADMIN, "not appropriate")
    assert targets.get_view(conn, alice["id"], session["id"], day(10)) is None
    assert targets.history(conn, alice["id"], session["id"]) == [] and targets.summaries_for_date(conn, session["id"], day(10)) == {}
    with pytest.raises(ValidationError, match="hidden"):
        targets.save_list(conn, alice, session, day(10), ["rewritten"])
    assert targets.get_view(conn, alice["id"], session["id"], day(10), include_hidden=True)["hidden"] is True  # kept for the record
    targets.set_hidden(conn, v["list"]["id"], False, ADMIN)
    assert targets.get_view(conn, alice["id"], session["id"], day(10)) is not None
    assert [r["action"] for r in conn.execute("SELECT action FROM audit_log WHERE action LIKE 'target_%' ORDER BY id")] == ["target_hidden", "target_unhidden"]


# ------------------------------------------------------------------ SEPARATION from points / penalties / status / streaks
def snapshot(conn, session, person):
    s = reports.get_summary(conn, session, person["id"], day(10))
    return (s.gross_points, s.penalty_total, s.net_points, s.current_streak, s.longest_streak, s.success_days, s.partial_days, s.unsuccessful_days,
            s.missing_reports, s.freeze_stock, {d: (r.status, r.penalty) for d, r in s.days.items()},
            conn.execute("SELECT COUNT(*) FROM penalties").fetchone()[0])


def test_checklist_completion_never_changes_points_penalties_status_or_streaks(conn, session, alice):
    db.set_setting(conn, "autored_from", "2026-11-01")
    conn.execute("UPDATE session_members SET enrolled_at='2026-11-01T08:00:00+05:30' WHERE participant_id=?", (alice["id"],))
    for n in (2, 3, 4):
        approved_report(conn, alice, session, day(n), indep=480)
    deadlines.process_missed_reports(conn, session, at(11, 10, 10, 1))
    before = snapshot(conn, session, alice)
    v = targets.save_list(conn, alice, session, day(10), [f"task {i}" for i in range(6)], image=image())
    config.now_func = lambda: at(11, 10, 8)
    for item in v["items"]:  # 100% completion
        targets.toggle_item(conn, alice["id"], item["id"])
    assert targets.get_view(conn, alice["id"], session["id"], day(10))["pct"] == 100
    assert snapshot(conn, session, alice) == before  # not one number moved
    for item in v["items"]:  # and 0% completion changes nothing either
        targets.toggle_item(conn, alice["id"], item["id"])
    assert snapshot(conn, session, alice) == before


def test_separation_is_structural_not_just_behavioural():
    assert "scoring" not in vars(targets) and not hasattr(targets, "scoring")  # the module cannot call into the scoring rules
    src = inspect.getsource(reports.build_summaries) + inspect.getsource(reports.sync_partial_penalty) + inspect.getsource(reports.apply_missed_report_red)
    for table in ("target_items", "target_lists", "target_list_history"):
        assert table not in src  # scoring, penalties and the automatic-RED job never read the checklist tables
    sc = inspect.getsource(scoring)
    assert "target_items" not in sc and "checklist" not in sc.lower()
