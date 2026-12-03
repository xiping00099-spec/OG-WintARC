"""
targets.py - personal daily target checklists (database logic, no Telegram).

A participant lists their own tasks for a day (and/or attaches a target image). Ticking tasks off is a personal progress tracker.

SEPARATION (a hard requirement): checklist completion never feeds points, penalties, daily status or streaks. This module does not
import `scoring`, and nothing in `reports.build_summaries` reads these tables; tests prove that ticking tasks changes no number.

Rules
* A list can be created for today or tomorrow (within the session). Creating after the day's target deadline is allowed but marked late.
* An existing list can be EDITED only before that day's target deadline (session setting, default 09:00 IST). After it, it is locked history.
* Tasks can be ticked from the target day until that day's report deadline. Ticks survive edits (matched by task text).
* Every edit keeps a snapshot of the previous version, so nothing a participant wrote is ever lost.
* Old-style targets (planned hours/questions, collected before this feature) stay readable in the history.
"""
import json
import re
from datetime import date, datetime, timedelta

import config
import database as db
import media
import reports
from utils import ValidationError

MAX_ITEM_LEN = 160
KEEP = object()  # "leave the attached image as it is"


def max_items(conn) -> int:
    try:
        return max(1, int(db.get_setting(conn, "checklist_max_items", "20")))
    except ValueError:
        return 20


def clean_item(text) -> str:
    t = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(text or ""))
    t = re.sub(r"\s+", " ", t).strip()
    if not t:
        raise ValidationError("A task cannot be empty.")
    if len(t) > MAX_ITEM_LEN:
        raise ValidationError(f"That task is too long ({len(t)} characters; the limit is {MAX_ITEM_LEN}). Please shorten it.")
    return t


def open_dates(session, now=None):
    """Dates a participant can create a checklist for: today and tomorrow, inside the session."""
    now = now or config.now()
    start, end = reports.session_range(session)
    return [d for d in (now.date(), now.date() + timedelta(days=1)) if start <= d <= end]


def is_editable(session, d: date, now=None) -> bool:
    return (now or config.now()) < reports.target_deadline(session, d)


# ------------------------------------------------------------------ reading
def completion(items):
    total = len(items)
    done = sum(1 for i in items if i["done"])
    return done, total, (round(100 * done / total) if total else 0)


def _view(conn, row):
    items = conn.execute("SELECT * FROM target_items WHERE list_id=? ORDER BY position, id", (row["id"],)).fetchall()
    done, total, pct = completion(items)
    return {"list": row, "date": date.fromisoformat(row["target_date"]), "items": items, "done": done, "total": total, "pct": pct,
            "media": media.get_by_id(conn, row["media_id"]), "late": bool(row["is_late"]), "hidden": bool(row["hidden"])}


def get_view(conn, participant_id, session_id, d: date, include_hidden=False):
    row = conn.execute("SELECT * FROM target_lists WHERE participant_id=? AND session_id=? AND target_date=?", (participant_id, session_id, d.isoformat())).fetchone()
    if row is None or (row["hidden"] and not include_hidden):
        return None
    return _view(conn, row)


def history(conn, participant_id, session_id, limit=30):
    """Newest first. Each entry: {'date', 'checklist': view|None, 'legacy': dict|None}. Old planned-hours targets are kept, not dropped."""
    out = {}
    for r in conn.execute("SELECT * FROM target_lists WHERE participant_id=? AND session_id=? AND hidden=0 ORDER BY target_date DESC LIMIT ?", (participant_id, session_id, limit)):
        out[r["target_date"]] = {"date": date.fromisoformat(r["target_date"]), "checklist": _view(conn, r), "legacy": None}
    for r in conn.execute("SELECT * FROM daily_targets WHERE participant_id=? AND session_id=? ORDER BY target_date DESC LIMIT ?", (participant_id, session_id, limit)):
        ent = out.setdefault(r["target_date"], {"date": date.fromisoformat(r["target_date"]), "checklist": None, "legacy": None})
        ent["legacy"] = dict(r)
    return [out[k] for k in sorted(out, reverse=True)][:limit]


def summaries_for_date(conn, session_id, d: date):
    """{participant_id: (done, total, has_image)} for visible checklists on one date: one query, for leaderboards."""
    out = {}
    for r in conn.execute(
            "SELECT l.participant_id AS pid, l.media_id AS mid, COUNT(i.id) AS total, COALESCE(SUM(i.done), 0) AS done FROM target_lists l "
            "LEFT JOIN target_items i ON i.list_id=l.id WHERE l.session_id=? AND l.target_date=? AND l.hidden=0 GROUP BY l.id", (session_id, d.isoformat())):
        out[r["pid"]] = (int(r["done"]), int(r["total"]), r["mid"] is not None)
    return out


def has_any_target(conn, participant_id, session_id, d: date) -> bool:
    """A checklist, a target image or an old-style target exists for that day (used by the morning reminder)."""
    if conn.execute("SELECT 1 FROM target_lists WHERE participant_id=? AND session_id=? AND target_date=? AND hidden=0", (participant_id, session_id, d.isoformat())).fetchone():
        return True
    return conn.execute("SELECT 1 FROM daily_targets WHERE participant_id=? AND session_id=? AND target_date=?", (participant_id, session_id, d.isoformat())).fetchone() is not None


# ------------------------------------------------------------------ writing
def _snapshot(conn, row):
    items = conn.execute("SELECT text, done, done_at FROM target_items WHERE list_id=? ORDER BY position, id", (row["id"],)).fetchall()
    m = media.get_by_id(conn, row["media_id"])
    return json.dumps({"items": [dict(i) for i in items], "media_token": m["token"] if m else None, "is_late": row["is_late"], "updated_at": row["updated_at"]})


def save_list(conn, participant, session, d: date, items, image=KEEP, now=None):
    """
    Create or replace a participant's checklist for day `d`. `items`: list of task texts (may be empty if an image is attached).
    `image`: KEEP (default), None (remove) or a media.Processed to attach. Returns the new view.
    """
    now = now or config.now()
    if d not in open_dates(session, now):
        raise ValidationError("You can set targets for today or tomorrow only (inside the session).")
    cleaned, seen = [], set()
    for t in items:
        c = clean_item(t)
        if c.casefold() not in seen:  # the same task twice adds nothing
            seen.add(c.casefold())
            cleaned.append(c)
    if len(cleaned) > max_items(conn):
        raise ValidationError(f"That is too many tasks (limit {max_items(conn)} per day). Please merge a few.")
    pid, sid, ts = participant["id"], session["id"], config.now_iso()
    with db.transaction(conn):
        row = conn.execute("SELECT * FROM target_lists WHERE participant_id=? AND session_id=? AND target_date=?", (pid, sid, d.isoformat())).fetchone()
        if row is not None and row["hidden"]:
            raise ValidationError("An admin has hidden that day's targets; please contact an admin.")
        if row is not None and not is_editable(session, d, now):
            raise ValidationError(f"The target deadline for {d:%d %b} ({session['target_deadline']} IST) has passed, so it can no longer be edited.")
        if image is KEEP:
            media_id = row["media_id"] if row else None
        elif image is None:
            media_id = None
        else:
            media_id = media.store_image(conn, image, owner_participant_id=pid)["id"]
        if not cleaned and media_id is None:
            raise ValidationError("Add at least one task or a target image.")
        late = 1 if now >= reports.target_deadline(session, d) else 0
        if row is None:
            cur = conn.execute("INSERT INTO target_lists(participant_id, session_id, target_date, media_id, is_late, version, created_at, updated_at) VALUES(?,?,?,?,?,1,?,?)",
                               (pid, sid, d.isoformat(), media_id, late, ts, ts))
            list_id, previous = cur.lastrowid, {}
        else:
            list_id = row["id"]
            conn.execute("INSERT INTO target_list_history(list_id, version, snapshot, actor_id, created_at) VALUES(?,?,?,?,?)", (list_id, row["version"], _snapshot(conn, row), pid, ts))
            previous = {i["text"].casefold(): (i["done"], i["done_at"]) for i in conn.execute("SELECT text, done, done_at FROM target_items WHERE list_id=?", (list_id,))}
            conn.execute("UPDATE target_lists SET media_id=?, version=version+1, updated_at=? WHERE id=?", (media_id, ts, list_id))
            conn.execute("DELETE FROM target_items WHERE list_id=?", (list_id,))
        for pos, text in enumerate(cleaned, 1):
            done, done_at = previous.get(text.casefold(), (0, None))
            conn.execute("INSERT INTO target_items(list_id, position, text, done, done_at, created_at) VALUES(?,?,?,?,?,?)", (list_id, pos, text, done, done_at, ts))
    return get_view(conn, pid, sid, d)


def toggle_item(conn, participant_id, item_id, now=None, done=None):
    """Tick/untick one task. Only its owner; from the target day until that day's report deadline. Returns (view, item_row)."""
    now = now or config.now()
    row = conn.execute("SELECT i.*, l.participant_id AS owner, l.target_date AS tdate, l.session_id AS sid, l.hidden AS hidden FROM target_items i "
                       "JOIN target_lists l ON l.id=i.list_id WHERE i.id=?", (item_id,)).fetchone()
    if row is None or row["owner"] != participant_id or row["hidden"]:
        raise ValidationError("That task was not found.")
    d = date.fromisoformat(row["tdate"])
    if d > now.date():
        raise ValidationError("You can tick tasks from the day they apply to.")
    if now >= reports.report_deadline(conn, d):
        raise ValidationError(f"The window for {d:%d %b} has closed, so its checklist is now fixed history.")
    new = (0 if row["done"] else 1) if done is None else (1 if done else 0)
    conn.execute("UPDATE target_items SET done=?, done_at=? WHERE id=?", (new, config.now_iso() if new else None, item_id))
    return get_view(conn, participant_id, row["sid"], d), conn.execute("SELECT * FROM target_items WHERE id=?", (item_id,)).fetchone()


# ------------------------------------------------------------------ moderation (admins)
def set_hidden(conn, list_id, hidden: bool, admin_id, reason=""):
    """Hide a list from the website and the bot (content is kept for the record). Audited."""
    with db.transaction(conn):
        row = conn.execute("SELECT * FROM target_lists WHERE id=?", (list_id,)).fetchone()
        if row is None:
            raise ValidationError("Target list not found.")
        conn.execute("UPDATE target_lists SET hidden=?, hidden_by=?, hidden_reason=? WHERE id=?", (1 if hidden else 0, admin_id if hidden else None, reason if hidden else None, list_id))
        db.audit(conn, admin_id, "target_hidden" if hidden else "target_unhidden", "target_list", list_id,
                 {"participant": row["participant_id"], "date": row["target_date"], "reason": reason})
    return row
