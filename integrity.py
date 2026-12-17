"""
integrity.py - continuous integrity and backup monitoring.

Every check is READ-ONLY and returns {"key", "label", "status": "ok" | "warn" | "fail", "detail"}. `run_checks` never raises: a check that
itself crashes is reported as a failed check, never as a crashed bot. No setting is written by the checks; only `record_run`, `beat` and `ack`
write (to bot_settings, so this feature needs no schema change).

What is watched:
  * the database file/backend itself (quick_check, foreign keys, schema version)
  * the numbers (the rank-history engine must agree with the leaderboard for everybody; orphaned records; lost target images)
  * data loss (row counts that suddenly shrink, e.g. a hosting disk that was wiped)
  * backups (off-site backup freshness; the newest backup is opened and verified to be restorable)
  * the announcement queue and the bot's own job loop (heartbeat)
"""
import gzip
import json
import shutil
import sqlite3
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import config
import database as db
import rankhistory as rh
import reports

OK, WARN, FAIL = "ok", "warn", "fail"
_RANK = {OK: 0, WARN: 1, FAIL: 2}
COUNT_TABLES = ("participants", "daily_reports", "penalties", "point_adjustments", "milestone_awards", "target_lists", "audit_log")
HEARTBEAT_KEY, LAST_KEY, HISTORY_KEY, COUNTS_KEY = "heartbeat_at", "integrity_last", "integrity_history", "integrity_counts"
HEARTBEAT_EVERY = timedelta(minutes=4)
HEARTBEAT_STALE = timedelta(minutes=15)


def _c(key, label, status, detail):
    return {"key": key, "label": label, "status": status, "detail": detail}


def overall(checks) -> str:
    return max((c["status"] for c in checks), key=lambda s: _RANK[s], default=OK)


def counts(conn) -> dict:
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in COUNT_TABLES}


# ------------------------------------------------------------------ individual checks
def check_database(conn):
    try:
        rows = [r[0] for r in conn.execute("PRAGMA quick_check").fetchall()]
    except Exception as e:  # noqa: BLE001 - not every backend supports the pragma
        return _c("db_integrity", "Database integrity", WARN, f"quick_check is not available on this database backend ({type(e).__name__}).")
    if rows == ["ok"]:
        return _c("db_integrity", "Database integrity", OK, "SQLite quick_check passed.")
    return _c("db_integrity", "Database integrity", FAIL, "Damaged: " + "; ".join(str(r) for r in rows[:3]))


def check_foreign_keys(conn):
    try:
        bad = conn.execute("PRAGMA foreign_key_check").fetchall()
    except Exception as e:  # noqa: BLE001
        return _c("foreign_keys", "Relationships (foreign keys)", WARN, f"Not available on this backend ({type(e).__name__}).")
    return (_c("foreign_keys", "Relationships (foreign keys)", OK, "Every record points at an existing parent.") if not bad
            else _c("foreign_keys", "Relationships (foreign keys)", FAIL, f"{len(bad)} record(s) point at a parent that does not exist."))


def check_schema(conn):
    have, want = db.schema_version(conn), db.MIGRATIONS[-1][0]
    if have == want:
        return _c("schema", "Schema version", OK, f"v{have} (current).")
    return _c("schema", "Schema version", FAIL if have > want else WARN, f"Database is v{have}, this code expects v{want}.")


def check_scoring(conn, session, summaries, today):
    """The rank-history engine replays the same records as the leaderboard: they must agree to the point for EVERY participant."""
    if session is None or not summaries:
        return _c("scoring", "Scoring consistency", OK, "No active session or participants to compare.")
    try:
        h = rh.build(conn, session, summaries, upto=today)
        if not h.dates:
            return _c("scoring", "Scoring consistency", OK, "The session has not started yet.")
        bad = [s.name for s in summaries if h.cum[s.participant_id][-1] != s.net_points]
    except Exception as e:  # noqa: BLE001
        return _c("scoring", "Scoring consistency", FAIL, f"Could not replay the scores: {type(e).__name__}: {str(e)[:100]}")
    if bad:
        return _c("scoring", "Scoring consistency", FAIL, f"Replayed points differ from the leaderboard for: {', '.join(bad[:5])}" + (" …" if len(bad) > 5 else ""))
    return _c("scoring", "Scoring consistency", OK, f"Replayed points match the leaderboard for all {len(summaries)} participants.")


_ORPHANS = (
    ("reports without a participant", "SELECT COUNT(*) FROM daily_reports r LEFT JOIN participants p ON p.id=r.participant_id WHERE p.id IS NULL"),
    ("penalties without a participant", "SELECT COUNT(*) FROM penalties r LEFT JOIN participants p ON p.id=r.participant_id WHERE p.id IS NULL"),
    ("checklist tasks without a list", "SELECT COUNT(*) FROM target_items i LEFT JOIN target_lists l ON l.id=i.list_id WHERE l.id IS NULL"),
    ("announcements for a missing session", "SELECT COUNT(*) FROM announcements a LEFT JOIN sessions s ON s.id=a.session_id WHERE s.id IS NULL"),
    ("profile photos pointing at nothing", "SELECT COUNT(*) FROM profile_photos f LEFT JOIN media m ON m.id=f.media_id WHERE m.id IS NULL OR m.data=''"),
    ("checklist images whose picture is missing", "SELECT COUNT(*) FROM target_lists l JOIN media m ON m.id=l.media_id WHERE m.data=''"),
)


def check_orphans(conn):
    found = []
    for label, sql in _ORPHANS:
        try:
            n = conn.execute(sql).fetchone()[0]
        except Exception:  # noqa: BLE001 - a table/column that does not exist in an older schema is not an orphan
            continue
        if n:
            found.append(f"{n} {label}")
    if not found:
        return _c("orphans", "Orphaned records", OK, "None found.")
    return _c("orphans", "Orphaned records", WARN, "; ".join(found))


def check_data_loss(conn):
    """Compare today's row counts with the previous run. A sudden drop (or an empty database that used to have data) is the signature of a wiped disk."""
    now = counts(conn)
    try:
        before = json.loads(db.get_setting(conn, COUNTS_KEY, "") or "{}")
    except ValueError:
        before = {}
    if not before:
        return _c("data_loss", "Data-loss watch", OK, "Baseline recorded; the next run compares against it."), now
    lost = {t: (before[t], now[t]) for t in COUNT_TABLES if t in before and now[t] < before[t] and t != "audit_log"}
    if not lost:
        return _c("data_loss", "Data-loss watch", OK, f"No records have disappeared ({now['participants']} participants, {now['daily_reports']} reports)."), now
    wiped = before.get("participants", 0) > 0 and now["participants"] == 0
    detail = ", ".join(f"{t}: {a} → {b}" for t, (a, b) in lost.items())
    if wiped:
        detail += ". The database looks EMPTY. If the host erased its disk, restore the latest backup (BACKUP-RESTORE.md) before anyone registers again."
    return _c("data_loss", "Data-loss watch", FAIL if wiped else WARN, "Records decreased since the last check: " + detail + ". Send /health ack once this is expected."), None


def check_offsite(conn, cfg, now):
    ok_at, err = db.get_setting(conn, "offsite_backup_last_ok", ""), db.get_setting(conn, "offsite_backup_last_error", "")
    n = counts(conn)
    if not n["participants"] and not n["daily_reports"]:
        return _c("offsite", "Off-site backup", OK, "Nothing to back up yet.")
    if not ok_at:
        return _c("offsite", "Off-site backup", WARN, "No off-site backup has been delivered yet." + (f" Last problem: {err}" if err else ""))
    age = now - datetime.fromisoformat(ok_at)
    limit = timedelta(hours=cfg.backup_every_hours * 1.5 + 1)
    hours = age.total_seconds() / 3600
    if age > limit * 2:
        return _c("offsite", "Off-site backup", FAIL, f"The last delivered backup is {hours:.0f} h old (expected every {cfg.backup_every_hours} h)." + (f" Problem: {err}" if err else ""))
    if age > limit or err:
        return _c("offsite", "Off-site backup", WARN, f"Last delivered {hours:.0f} h ago." + (f" Last problem: {err}" if err else ""))
    return _c("offsite", "Off-site backup", OK, f"Delivered {hours:.0f} h ago (every {cfg.backup_every_hours} h).")


def _newest_backup(cfg):
    folder = Path(cfg.backup_dir)
    if not folder.exists():
        return None
    files = [p for p in folder.iterdir() if p.is_file() and (p.name.endswith(".db.gz") or (p.suffix == ".db" and p.name.startswith("arc-")))]
    return max(files, key=lambda p: p.stat().st_mtime, default=None)


def verify_backup_file(path: Path) -> dict:
    """Open a backup (plain or gzip) in a temporary copy and prove it is a healthy, restorable database. Never touches the live database."""
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "check.db"
        if path.name.endswith(".gz"):
            with gzip.open(path, "rb") as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
        else:
            shutil.copyfile(path, target)
        conn = sqlite3.connect(f"file:{target}?mode=ro", uri=True)
        try:
            verdict = conn.execute("PRAGMA integrity_check").fetchone()[0]
            version = conn.execute("PRAGMA user_version").fetchone()[0] or None
            n = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("participants", "daily_reports")}
        finally:
            conn.close()
    return {"integrity": verdict, "schema": version, **n}


def check_backup_restorable(conn, cfg, now):
    path = _newest_backup(cfg)
    live = counts(conn)
    if path is None:
        return _c("backup_verify", "Newest backup is restorable", WARN if (live["participants"] or live["daily_reports"]) else OK, "No backup file is stored next to the database yet.")
    age_h = max(0.0, (now.timestamp() - path.stat().st_mtime) / 3600)
    try:
        info = verify_backup_file(path)
    except Exception as e:  # noqa: BLE001
        return _c("backup_verify", "Newest backup is restorable", FAIL, f"{path.name} could not be opened ({type(e).__name__}). It would NOT restore.")
    if info["integrity"] != "ok":
        return _c("backup_verify", "Newest backup is restorable", FAIL, f"{path.name} failed its integrity check: {info['integrity'][:80]}")
    if (live["participants"] or live["daily_reports"]) and not info["participants"] and not info["daily_reports"]:
        return _c("backup_verify", "Newest backup is restorable", WARN, f"{path.name} is healthy but EMPTY while the live database has data.")
    return _c("backup_verify", "Newest backup is restorable", OK, f"{path.name} ({age_h:.0f} h old) opened cleanly: {info['participants']} participants, {info['daily_reports']} reports.")


def check_announcements(conn, now):
    if db.schema_version(conn) < 5:
        return _c("announcements", "Announcement queue", OK, "Not installed.")
    failed = conn.execute("SELECT COUNT(*) FROM announcements WHERE status='failed'").fetchone()[0]
    stuck = conn.execute("SELECT COUNT(*) FROM announcements WHERE status='pending' AND created_at<?", ((now - timedelta(hours=3)).isoformat(timespec="seconds"),)).fetchone()[0]
    if failed:
        return _c("announcements", "Announcement queue", WARN, f"{failed} announcement(s) could not be delivered. See /announce status, then /announce retry.")
    if stuck:
        return _c("announcements", "Announcement queue", WARN, f"{stuck} announcement(s) have been waiting for more than 3 hours.")
    return _c("announcements", "Announcement queue", OK, "Nothing is stuck or failed.")


def check_heartbeat(conn, cfg, now):
    if getattr(cfg, "run_mode", "all") == "web":
        return _c("heartbeat", "Bot job loop", OK, "This process runs only the website; the bot is checked where it runs.")
    raw = db.get_setting(conn, HEARTBEAT_KEY, "")
    if not raw:
        return _c("heartbeat", "Bot job loop", WARN, "No heartbeat recorded yet (the bot has not completed a job cycle since this feature was installed).")
    age = now - datetime.fromisoformat(raw)
    if age > HEARTBEAT_STALE:
        return _c("heartbeat", "Bot job loop", FAIL, f"The scheduler has not run for {int(age.total_seconds() // 60)} minutes. Reminders, backups and announcements are not happening.")
    return _c("heartbeat", "Bot job loop", OK, f"Last cycle {int(age.total_seconds() // 60)} minute(s) ago.")


# ------------------------------------------------------------------ running
def run_checks(conn, cfg, session=None, summaries=None, now=None):
    """Returns (checks, new_counts). Read-only; a crashing check becomes a failed check."""
    now = now or config.now()
    today = now.date()
    if session is None:
        session = db.get_active_session(conn)
    if summaries is None and session is not None:
        summaries = reports.build_summaries(conn, session, today)
    out, new_counts = [], None
    steps = [lambda: check_database(conn), lambda: check_foreign_keys(conn), lambda: check_schema(conn), lambda: check_scoring(conn, session, summaries, today),
             lambda: check_orphans(conn), lambda: check_offsite(conn, cfg, now), lambda: check_backup_restorable(conn, cfg, now),
             lambda: check_announcements(conn, now), lambda: check_heartbeat(conn, cfg, now)]
    for step in steps:
        try:
            out.append(step())
        except Exception as e:  # noqa: BLE001
            out.append(_c("internal", "Health check", FAIL, f"A check crashed: {type(e).__name__}: {str(e)[:100]}"))
    try:
        loss, new_counts = check_data_loss(conn)
        out.insert(3, loss)
    except Exception as e:  # noqa: BLE001
        out.insert(3, _c("data_loss", "Data-loss watch", FAIL, f"Could not compare record counts: {type(e).__name__}"))
    return out, new_counts


def record_run(conn, checks, new_counts, now=None):
    """Persist the result (latest + short history). The count baseline only moves forward when nothing was lost."""
    now = now or config.now()
    status = overall(checks)
    summary = {"at": now.isoformat(timespec="seconds"), "status": status, "checks": checks}
    try:
        hist = json.loads(db.get_setting(conn, HISTORY_KEY, "[]") or "[]")
    except ValueError:
        hist = []
    hist = ([{"at": summary["at"], "status": status, "problems": [c["key"] for c in checks if c["status"] != OK]}] + hist)[:30]
    with db.transaction(conn):
        db.set_setting(conn, LAST_KEY, json.dumps(summary))
        db.set_setting(conn, HISTORY_KEY, json.dumps(hist))
        if new_counts is not None:
            db.set_setting(conn, COUNTS_KEY, json.dumps(new_counts))
    return summary


def last_run(conn):
    try:
        return json.loads(db.get_setting(conn, LAST_KEY, "") or "null")
    except ValueError:
        return None


def history(conn):
    try:
        return json.loads(db.get_setting(conn, HISTORY_KEY, "[]") or "[]")
    except ValueError:
        return []


def ack(conn, admin_id):
    """Accept today's record counts as the new baseline (after an intended deletion or after restoring a backup)."""
    with db.transaction(conn):
        db.set_setting(conn, COUNTS_KEY, json.dumps(counts(conn)))
        db.audit(conn, admin_id, "integrity_ack", "settings", COUNTS_KEY)


def beat(conn, now=None):
    """Heartbeat from the scheduler. Writes at most once every few minutes (one small write)."""
    now = now or config.now()
    raw = db.get_setting(conn, HEARTBEAT_KEY, "")
    if raw:
        try:
            if now - datetime.fromisoformat(raw) < HEARTBEAT_EVERY:
                return False
        except ValueError:
            pass
    with db.transaction(conn):
        db.set_setting(conn, HEARTBEAT_KEY, now.isoformat(timespec="seconds"))
    return True


def problem_signature(checks) -> str:
    """Stable identity of the current problems: alert admins when it CHANGES, not every run."""
    return ",".join(sorted(f"{c['key']}:{c['status']}" for c in checks if c["status"] != OK))
