"""
database.py - SQLite connection, versioned migrations, backups and small shared helpers
(sessions, settings, audit log, one-time confirmation tokens).

Schema versioning: `PRAGMA user_version` stores the schema number. On startup
`migrate()` runs every migration newer than the stored number, each inside a
transaction. A backup copy of the database is made before any migration of an
existing database.

Backends: by default a local SQLite file. When TURSO_DATABASE_URL + TURSO_AUTH_TOKEN are configured (configure_backend), every
module receives the shared Turso connection from dbconn.py instead. There is NEVER an automatic fallback from Turso to a local
file: if Turso is configured but unreachable the app waits, retries and finally stops (a fallback would split the records).
"""
import json
import logging
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

import config
import dbconn
import scoring

log = logging.getLogger(__name__)


# --------------------------------------------------------------------- connection
_REMOTE = None    # (url, token) when Turso is configured
_FACTORY = None   # tests only: callable(db_path) -> RemoteConnection over a local libSQL file


def configure_backend(url, token):
    """Switch every connection in this process to Turso."""
    global _REMOTE
    _REMOTE = (url, token)


def configure_backend_factory(factory):
    global _FACTORY
    _FACTORY = factory


def reset_backend():
    global _REMOTE, _FACTORY
    _REMOTE = _FACTORY = None
    dbconn.reset_shared()


def is_remote() -> bool:
    return bool(_REMOTE or _FACTORY)


def describe_backend() -> str:
    if _REMOTE:
        from urllib.parse import urlparse
        return f"Turso ({urlparse(_REMOTE[0]).hostname or 'remote'})"
    return "Turso (test driver)" if _FACTORY else "SQLite file"


def connect(db_path):
    if _FACTORY:
        return _FACTORY(db_path)
    if _REMOTE:
        return dbconn.shared_remote(*_REMOTE)   # ONE shared connection for bot, website and scheduler
    conn = sqlite3.connect(str(db_path), isolation_level=None, check_same_thread=False, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def connect_readonly(db_path):
    """Remote backends only: the shared connection wrapped so that nothing can write through it (used by the website)."""
    return dbconn.ReadOnlyView(connect(db_path))


def _quiet(conn, sql):
    """Run a cleanup statement; a dead connection must not hide the original error."""
    try:
        conn.execute(sql)
    except Exception:  # noqa: BLE001
        pass


@contextmanager
def _transaction(conn):
    if conn.in_transaction:
        name = "sp_" + secrets.token_hex(4)
        conn.execute(f"SAVEPOINT {name}")
        try:
            yield conn
        except BaseException:
            _quiet(conn, f"ROLLBACK TO {name}")
            _quiet(conn, f"RELEASE {name}")
            raise
        else:
            conn.execute(f"RELEASE {name}")
    else:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            _quiet(conn, "ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")


@contextmanager
def transaction(conn):
    """
    BEGIN IMMEDIATE ... COMMIT, or ROLLBACK on error. Nested use becomes a SAVEPOINT.
    On a shared (remote) connection the connection's lock is held for the WHOLE transaction, so other threads (website, scheduler)
    wait instead of slipping statements into it. (No `await` is ever used inside a transaction block - a test enforces that.)
    """
    lock = getattr(conn, "tx_lock", None)
    if lock is None:
        with _transaction(conn) as c:
            yield c
    else:
        with lock:
            with _transaction(conn) as c:
                yield c


def backup_database(conn, backup_dir, label="manual") -> Path:
    """Consistent copy of the live database as a plain SQLite file (works for the local file and for Turso)."""
    backup_dir = Path(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = config.now().strftime("%Y%m%d-%H%M%S")
    target = dbconn.unique_path(backup_dir / f"arc-{label}-{stamp}.db")
    if getattr(conn, "is_remote", False):
        dbconn.dump_to_sqlite(conn, target)
    else:
        dest = sqlite3.connect(str(target))
        try:
            conn.backup(dest)
        finally:
            dest.close()
    log.info("Database backup written: %s", target.name)
    return target


# --------------------------------------------------------------------- schema v1
SCHEMA_V1 = [
    """CREATE TABLE sessions(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        session_number INTEGER NOT NULL,
        group_name TEXT NOT NULL,
        start_date TEXT NOT NULL,
        end_date TEXT NOT NULL,
        full_green_minutes INTEGER NOT NULL DEFAULT 480 CHECK(full_green_minutes > 0),
        tolerance_minutes INTEGER NOT NULL DEFAULT 10 CHECK(tolerance_minutes BETWEEN 0 AND 59),
        rounding_policy TEXT NOT NULL DEFAULT 'tolerance_up' CHECK(rounding_policy IN ('floor','tolerance_up')),
        points_per_hour INTEGER NOT NULL DEFAULT 1 CHECK(points_per_hour >= 0),
        max_exercise_points INTEGER NOT NULL DEFAULT 2 CHECK(max_exercise_points >= 0),
        subject_min_questions INTEGER NOT NULL DEFAULT 15 CHECK(subject_min_questions >= 1),
        subject_point_value INTEGER NOT NULL DEFAULT 1 CHECK(subject_point_value >= 0),
        penalty_wasted INTEGER NOT NULL DEFAULT 5 CHECK(penalty_wasted >= 0),
        penalty_partial INTEGER NOT NULL DEFAULT 2 CHECK(penalty_partial >= 0),
        penalty_health INTEGER NOT NULL DEFAULT 3 CHECK(penalty_health >= 0),
        apply_partial_penalty INTEGER NOT NULL DEFAULT 1,
        health_penalty_confirmed INTEGER NOT NULL DEFAULT 0,
        target_deadline TEXT NOT NULL DEFAULT '09:00',
        report_window_days INTEGER NOT NULL DEFAULT 2 CHECK(report_window_days >= 1),
        is_active INTEGER NOT NULL DEFAULT 0,
        archived INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        UNIQUE(name, session_number),
        CHECK(start_date <= end_date))""",
    "CREATE UNIQUE INDEX ux_one_active_session ON sessions(is_active) WHERE is_active = 1",
    """CREATE TABLE participants(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        telegram_user_id INTEGER UNIQUE,
        username TEXT,
        display_name TEXT NOT NULL,
        school_type TEXT NOT NULL DEFAULT 'dummy' CHECK(school_type IN ('school','dummy')),
        registered_at TEXT NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1,
        registered_by INTEGER)""",
    """CREATE TABLE session_members(
        session_id INTEGER NOT NULL REFERENCES sessions(id),
        participant_id INTEGER NOT NULL REFERENCES participants(id),
        enrolled_at TEXT NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1,
        removed_at TEXT,
        PRIMARY KEY(session_id, participant_id))""",
    """CREATE TABLE daily_targets(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        participant_id INTEGER NOT NULL REFERENCES participants(id),
        session_id INTEGER NOT NULL REFERENCES sessions(id),
        target_date TEXT NOT NULL,
        planned_minutes INTEGER NOT NULL CHECK(planned_minutes >= 0),
        planned_physics INTEGER NOT NULL DEFAULT 0 CHECK(planned_physics >= 0),
        planned_chemistry INTEGER NOT NULL DEFAULT 0 CHECK(planned_chemistry >= 0),
        planned_biology INTEGER NOT NULL DEFAULT 0 CHECK(planned_biology >= 0),
        planned_exercises INTEGER NOT NULL DEFAULT 0 CHECK(planned_exercises >= 0),
        notes TEXT,
        version INTEGER NOT NULL DEFAULT 1,
        is_late INTEGER NOT NULL DEFAULT 0,
        submitted_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(participant_id, session_id, target_date))""",
    """CREATE TABLE target_history(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        target_id INTEGER NOT NULL REFERENCES daily_targets(id),
        version INTEGER NOT NULL,
        snapshot TEXT NOT NULL,
        actor_id INTEGER,
        created_at TEXT NOT NULL)""",
    """CREATE TABLE daily_reports(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        participant_id INTEGER NOT NULL REFERENCES participants(id),
        session_id INTEGER NOT NULL REFERENCES sessions(id),
        report_date TEXT NOT NULL,
        independent_minutes INTEGER NOT NULL DEFAULT 0 CHECK(independent_minutes >= 0),
        school_minutes INTEGER NOT NULL DEFAULT 0 CHECK(school_minutes >= 0),
        exercise_count INTEGER NOT NULL DEFAULT 0 CHECK(exercise_count >= 0),
        exercise_names TEXT,
        physics_q INTEGER NOT NULL DEFAULT 0 CHECK(physics_q >= 0),
        chemistry_q INTEGER NOT NULL DEFAULT 0 CHECK(chemistry_q >= 0),
        biology_q INTEGER NOT NULL DEFAULT 0 CHECK(biology_q >= 0),
        notes TEXT,
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK(status IN ('draft','pending','approved','rejected','correction_requested')),
        version INTEGER NOT NULL DEFAULT 1,
        entered_by_admin INTEGER NOT NULL DEFAULT 0,
        submitted_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        reviewed_by INTEGER,
        reviewed_at TEXT,
        review_note TEXT,
        UNIQUE(participant_id, session_id, report_date))""",
    "CREATE INDEX ix_reports_session_status ON daily_reports(session_id, status)",
    """CREATE TABLE report_history(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        report_id INTEGER NOT NULL REFERENCES daily_reports(id),
        version INTEGER NOT NULL,
        action TEXT NOT NULL,
        snapshot TEXT NOT NULL,
        actor_id INTEGER,
        note TEXT,
        created_at TEXT NOT NULL)""",
    """CREATE TABLE day_status(
        participant_id INTEGER NOT NULL REFERENCES participants(id),
        session_id INTEGER NOT NULL REFERENCES sessions(id),
        status_date TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('GREEN','HALF','RED','HEALTH','EMPTY')),
        set_by INTEGER NOT NULL,
        reason TEXT,
        set_at TEXT NOT NULL,
        PRIMARY KEY(participant_id, session_id, status_date))""",
    """CREATE TABLE penalties(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        participant_id INTEGER NOT NULL REFERENCES participants(id),
        session_id INTEGER NOT NULL REFERENCES sessions(id),
        penalty_date TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('wasted','partial','health')),
        amount INTEGER NOT NULL CHECK(amount >= 0),
        reason TEXT NOT NULL,
        admin_id INTEGER NOT NULL,
        is_auto INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','reversed')),
        reversed_by INTEGER,
        reversed_at TEXT,
        reversal_reason TEXT)""",
    # one ACTIVE penalty per participant per day: blocks accidental duplicates
    """CREATE UNIQUE INDEX ux_penalty_one_per_day
        ON penalties(participant_id, session_id, penalty_date) WHERE status = 'active'""",
    """CREATE TABLE audit_log(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        actor_id INTEGER NOT NULL,
        action TEXT NOT NULL,
        entity TEXT,
        entity_id TEXT,
        details TEXT)""",
    "CREATE TABLE bot_settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE pending_actions(
        token TEXT PRIMARY KEY,
        actor_id INTEGER NOT NULL,
        action TEXT NOT NULL,
        payload TEXT NOT NULL,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        used INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE reminders_sent(
        key TEXT PRIMARY KEY,
        participant_id INTEGER,
        status TEXT NOT NULL,
        created_at TEXT NOT NULL)""",
]

SESSION_COLUMNS = {  # columns an admin may edit -> type
    "name": str, "group_name": str, "start_date": str, "end_date": str,
    "full_green_minutes": int, "tolerance_minutes": int, "rounding_policy": str,
    "points_per_hour": int, "max_exercise_points": int, "subject_min_questions": int,
    "subject_point_value": int, "penalty_wasted": int, "penalty_partial": int,
    "penalty_health": int, "apply_partial_penalty": int, "health_penalty_confirmed": int,
    "target_deadline": str, "report_window_days": int,
}


def _migration_1(conn):
    """Create the full schema, the first session, default settings; absorb legacy data."""
    legacy = _has_table(conn, "p") and _has_table(conn, "l")
    for stmt in SCHEMA_V1:
        conn.execute(stmt)
    d = config.DEFAULT_SESSION
    cur = conn.execute(
        """INSERT INTO sessions(name, session_number, group_name, start_date, end_date,
           full_green_minutes, tolerance_minutes, target_deadline, is_active, created_at)
           VALUES(?,?,?,?,?,?,?,?,1,?)""",
        (d["name"], d["session_number"], d["group_name"], d["start_date"], d["end_date"],
         d["full_green_minutes"], d["tolerance_minutes"], d["target_deadline"], config.now_iso()),
    )
    session_id = cur.lastrowid
    for k, v in config.DEFAULT_BOT_SETTINGS.items():
        conn.execute("INSERT INTO bot_settings(key, value) VALUES(?,?)", (k, v))
    if legacy:
        _import_legacy(conn, session_id)


def _has_table(conn, name) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _import_legacy(conn, session_id):
    """Convert the old single-session tables p(id,name,type) and l(pid,day,hours,ex,subj,status)."""
    rules = scoring.Rules.from_row(conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone())
    now = config.now_iso()
    n_people = n_logs = 0
    for p in conn.execute("SELECT id, name, type FROM p").fetchall():
        kind = "school" if "school" in (p["type"] or "").lower() and "dummy" not in (p["type"] or "").lower() else "dummy"
        conn.execute(
            "INSERT INTO participants(id, display_name, school_type, registered_at) VALUES(?,?,?,?)",
            (p["id"], p["name"] or f"Participant {p['id']}", kind, now))
        conn.execute("INSERT INTO session_members(session_id, participant_id, enrolled_at) VALUES(?,?,?)",
                     (session_id, p["id"], now))
        n_people += 1
    for r in conn.execute("SELECT pid, day, hours, ex, subj, status FROM l").fetchall():
        if conn.execute("SELECT 1 FROM participants WHERE id=?", (r["pid"],)).fetchone() is None:
            continue  # orphan row: keep it in legacy_l only
        n_logs += 1
        if r["status"] in ("wasted", "health"):
            st = scoring.RED if r["status"] == "wasted" else scoring.HEALTH
            conn.execute("INSERT OR IGNORE INTO day_status VALUES(?,?,?,?,?,?,?)",
                         (r["pid"], session_id, r["day"], st, 0, "Migrated from legacy bot", now))
            amount = rules.penalty_wasted if r["status"] == "wasted" else rules.penalty_health
            conn.execute(
                """INSERT OR IGNORE INTO penalties(participant_id, session_id, penalty_date, kind, amount,
                   reason, admin_id, is_auto, created_at) VALUES(?,?,?,?,?,?,0,0,?)""",
                (r["pid"], session_id, r["day"], r["status"], amount, "Migrated from legacy bot", now))
            continue
        minutes = int(round(float(r["hours"] or 0) * 60))
        subj = max(0, min(3, int(r["subj"] or 0)))
        q = [rules.subject_min_questions if i < subj else 0 for i in range(3)]
        conn.execute(
            """INSERT INTO daily_reports(participant_id, session_id, report_date, independent_minutes,
               exercise_count, physics_q, chemistry_q, biology_q, notes, status, entered_by_admin,
               submitted_at, updated_at, reviewed_by, reviewed_at)
               VALUES(?,?,?,?,?,?,?,?,?,'approved',1,?,?,0,?)""",
            (r["pid"], session_id, r["day"], minutes, max(0, int(r["ex"] or 0)), q[0], q[1], q[2],
             f"Migrated from legacy bot ({subj} subject(s) completed)", now, now, now))
        if rules.apply_partial_penalty and scoring.is_partial(minutes, rules):
            conn.execute(
                """INSERT OR IGNORE INTO penalties(participant_id, session_id, penalty_date, kind, amount,
                   reason, admin_id, is_auto, created_at) VALUES(?,?,?,'partial',?,?,0,1,?)""",
                (r["pid"], session_id, r["day"], rules.penalty_partial, "Migrated: partial day", now))
    conn.execute("ALTER TABLE p RENAME TO legacy_p")  # old data kept, never dropped
    conn.execute("ALTER TABLE l RENAME TO legacy_l")
    conn.execute("INSERT INTO audit_log(created_at, actor_id, action, entity, details) VALUES(?,?,?,?,?)",
                 (now, 0, "migrate_legacy", "database", json.dumps({"participants": n_people, "logs": n_logs})))
    log.info("Imported legacy data: %s participants, %s daily logs", n_people, n_logs)


def _column_exists(conn, table, column) -> bool:
    try:
        conn.execute(f"SELECT {column} FROM {table} LIMIT 0")
        return True
    except Exception:  # noqa: BLE001 - sqlite3 / libsql / compat layer all raise different classes
        return False


def _migration_2(conn):
    """
    Phase-1 upgrade. PURELY ADDITIVE and safe to re-run: nothing is deleted, no existing row is rewritten.
      * target_schedule : effective-dated daily study target (history of every change)
      * penalties.trigger_action : what caused a penalty (deadline_missed, report_rejected, manual_red, ...)
      * bot_settings : report deadline (10:00 next day), 09:30 reminder, and the automatic-RED start date
    Every existing session gets one baseline target row = the target it already uses, valid from its start date,
    so all historical days keep the target that applied to them.
    """
    conn.execute("""CREATE TABLE IF NOT EXISTS target_schedule(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id INTEGER NOT NULL REFERENCES sessions(id),
        effective_date TEXT NOT NULL,
        full_green_minutes INTEGER NOT NULL CHECK(full_green_minutes > 0),
        set_by INTEGER NOT NULL DEFAULT 0,
        set_at TEXT NOT NULL,
        reason TEXT,
        UNIQUE(session_id, effective_date))""")
    for s in conn.execute("SELECT id, start_date, full_green_minutes FROM sessions").fetchall():
        conn.execute("INSERT OR IGNORE INTO target_schedule(session_id, effective_date, full_green_minutes, set_by, set_at, reason) "
                     "VALUES(?,?,?,0,?,?)", (s["id"], s["start_date"], s["full_green_minutes"], config.now_iso(),
                                             "Baseline: the target the session already used (migration v2)"))
    if not _column_exists(conn, "penalties", "trigger_action"):
        conn.execute("ALTER TABLE penalties ADD COLUMN trigger_action TEXT")
    defaults = dict(config.DEFAULT_BOT_SETTINGS)
    # Automatic RED for missed reports starts on the day of the upgrade, NEVER retroactively: days that
    # already passed under the old rules (no automatic penalty) must not be penalised now.
    defaults["autored_from"] = config.today().isoformat()
    for k, v in defaults.items():
        if k in ("report_deadline_time", "rem_deadline_enabled", "rem_deadline_time", "autored_from"):
            conn.execute("INSERT OR IGNORE INTO bot_settings(key, value) VALUES(?,?)", (k, v))


# Defaults for the achievement system. They are only SEEDED (INSERT OR IGNORE); afterwards the database rows are the truth and
# admins edit them (/milestones, /setmilestone, /ranks, /setrank). Nothing in the code reads these constants after seeding.
DEFAULT_SESSION_HOUR_MILESTONES = [(25, 2), (50, 3), (100, 5), (150, 7), (200, 10), (300, 15), (500, 25)]    # hours -> bonus points
DEFAULT_SESSION_STREAK_MILESTONES = [(3, 1), (7, 3), (14, 5), (21, 7), (30, 10), (50, 15), (100, 25)]       # days -> bonus points
DEFAULT_LIFETIME_HOUR_MILESTONES = [50, 100, 250, 500, 1000, 2000]                                           # badge only
DEFAULT_LIFETIME_STREAK_MILESTONES = [7, 14, 30, 60, 100]                                                    # badge only
DEFAULT_RANKS = [  # key, name, min session points, colour, how to earn
    ("initiate", "Initiate", 0, "#9a93b4", "Everyone starts here."),
    ("disciplined", "Disciplined", 120, "#7aa2f7", "You keep showing up."),
    ("warrior", "Warrior", 210, "#a78bfa", "Effort has become a habit."),
    ("elite", "Elite", 320, "#c084fc", "Consistency that stands out."),
    ("legend", "Legend", 450, "#e0b84a", "A session others will remember."),
    ("arcane", "Arcane", 500, "#f0d48a", "Mastery of the daily ritual."),
    ("ascendant", "Ascendant", 650, "#5eead4", "You have risen above the climb."),
    ("vanguard", "Vanguard", 850, "#fb923c", "You lead from the front."),
    ("sovereign", "Sovereign", 1100, "#f472b6", "You rule your own hours."),
    ("mythic", "Mythic", 1400, "#f87171", "Few will believe it was done."),
    ("eternal", "Eternal", 1750, "#67e8f9", "Discipline that does not fade."),
    ("transcendent", "Transcendent", 2150, "#fff1b8", "The summit of Winter Arc."),
]


def _migration_3(conn):
    """
    Phase-2 upgrade (milestones, ranks, badges, streak freeze, session results). PURELY ADDITIVE and safe to re-run:
    only new tables and new settings; no existing row is touched.
    """
    conn.execute("""CREATE TABLE IF NOT EXISTS milestone_defs(
        key TEXT PRIMARY KEY, scope TEXT NOT NULL CHECK(scope IN ('session','lifetime')), kind TEXT NOT NULL CHECK(kind IN ('hours','streak')),
        threshold INTEGER NOT NULL CHECK(threshold > 0), bonus_points INTEGER NOT NULL DEFAULT 0 CHECK(bonus_points >= 0),
        title TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, sort_order INTEGER NOT NULL DEFAULT 0)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS milestone_awards(
        id INTEGER PRIMARY KEY AUTOINCREMENT, participant_id INTEGER NOT NULL REFERENCES participants(id),
        milestone_key TEXT NOT NULL, scope TEXT NOT NULL, session_id INTEGER NOT NULL DEFAULT 0,
        points INTEGER NOT NULL DEFAULT 0, unlocked_on TEXT NOT NULL, awarded_at TEXT NOT NULL, notified_at TEXT,
        UNIQUE(participant_id, milestone_key, session_id))""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_awards_session ON milestone_awards(session_id, participant_id)")
    conn.execute("""CREATE TABLE IF NOT EXISTS rank_defs(
        key TEXT PRIMARY KEY, name TEXT NOT NULL, min_points INTEGER NOT NULL CHECK(min_points >= 0), color TEXT NOT NULL,
        description TEXT NOT NULL, sort_order INTEGER NOT NULL DEFAULT 0)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS badges(
        id INTEGER PRIMARY KEY AUTOINCREMENT, participant_id INTEGER NOT NULL REFERENCES participants(id),
        session_id INTEGER NOT NULL REFERENCES sessions(id), badge_key TEXT NOT NULL, title TEXT NOT NULL, detail TEXT,
        awarded_at TEXT NOT NULL, UNIQUE(participant_id, session_id, badge_key))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS session_results(
        session_id INTEGER NOT NULL REFERENCES sessions(id), participant_id INTEGER NOT NULL REFERENCES participants(id),
        final_rank INTEGER NOT NULL, net_points INTEGER NOT NULL, gross_points INTEGER NOT NULL, bonus_points INTEGER NOT NULL,
        penalty_total INTEGER NOT NULL, verified_minutes INTEGER NOT NULL, longest_streak INTEGER NOT NULL,
        green_days INTEGER NOT NULL, half_days INTEGER NOT NULL, red_days INTEGER NOT NULL, approved_reports INTEGER NOT NULL,
        questions_total INTEGER NOT NULL, milestones INTEGER NOT NULL, rank_key TEXT, PRIMARY KEY(session_id, participant_id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS session_finalized(
        session_id INTEGER PRIMARY KEY REFERENCES sessions(id), finalized_at TEXT NOT NULL, summary TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS streak_freeze_ledger(
        id INTEGER PRIMARY KEY AUTOINCREMENT, participant_id INTEGER NOT NULL REFERENCES participants(id),
        session_id INTEGER NOT NULL REFERENCES sessions(id), event TEXT NOT NULL CHECK(event IN ('earned','used')),
        event_date TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','void')),
        void_reason TEXT, created_at TEXT NOT NULL, notified_at TEXT,
        UNIQUE(participant_id, session_id, event, event_date))""")
    order = 0
    for hours, pts in DEFAULT_SESSION_HOUR_MILESTONES:
        order += 1
        conn.execute("INSERT OR IGNORE INTO milestone_defs(key, scope, kind, threshold, bonus_points, title, sort_order) VALUES(?,?,?,?,?,?,?)",
                     (f"s_hours_{hours}", "session", "hours", hours, pts, f"{hours} study hours", order))
    for days, pts in DEFAULT_SESSION_STREAK_MILESTONES:
        order += 1
        conn.execute("INSERT OR IGNORE INTO milestone_defs(key, scope, kind, threshold, bonus_points, title, sort_order) VALUES(?,?,?,?,?,?,?)",
                     (f"s_streak_{days}", "session", "streak", days, pts, f"{days}-day streak", order))
    for hours in DEFAULT_LIFETIME_HOUR_MILESTONES:
        order += 1
        conn.execute("INSERT OR IGNORE INTO milestone_defs(key, scope, kind, threshold, bonus_points, title, sort_order) VALUES(?,?,?,?,0,?,?)",
                     (f"l_hours_{hours}", "lifetime", "hours", hours, f"{hours} lifetime hours", order))
    for days in DEFAULT_LIFETIME_STREAK_MILESTONES:
        order += 1
        conn.execute("INSERT OR IGNORE INTO milestone_defs(key, scope, kind, threshold, bonus_points, title, sort_order) VALUES(?,?,?,0+?,0,?,?)",
                     (f"l_streak_{days}", "lifetime", "streak", days, f"{days}-day lifetime streak", order))
    for i, (key, name, pts, color, how) in enumerate(DEFAULT_RANKS):
        conn.execute("INSERT OR IGNORE INTO rank_defs(key, name, min_points, color, description, sort_order) VALUES(?,?,?,?,?,?)",
                     (key, name, pts, color, how, i))
    # Sessions that END after the upgrade are finalised automatically (results + badges); older ones only on request (/finalize).
    # A database that already has history is upgraded with milestones OFF: turning them on awards bonus points for hours/streaks
    # already reached this session, which an admin should decide (/milestones on). A brand-new database starts with them on.
    upgrading = _has_table(conn, "participants") and conn.execute("SELECT COUNT(*) FROM participants").fetchone()[0] > 0
    for k, v in (("freeze_every", "7"), ("comeback_gap_days", "3"), ("comeback_run_days", "5"), ("finalize_from", config.today().isoformat()),
                 ("freeze_from", config.today().isoformat()), ("milestones_enabled", "0" if upgrading else "1")):
        conn.execute("INSERT OR IGNORE INTO bot_settings(key, value) VALUES(?,?)", (k, v))


def _migration_4(conn):
    """
    Phase-2.5 upgrade: personal target checklists (+ images), admin point adjustments, report date corrections.
    PURELY ADDITIVE and safe to re-run. The old `daily_targets` / `target_history` tables are kept untouched (they are history).
    """
    conn.execute("""CREATE TABLE IF NOT EXISTS media(
        id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, mime TEXT NOT NULL,
        width INTEGER NOT NULL, height INTEGER NOT NULL, bytes INTEGER NOT NULL, sha256 TEXT NOT NULL,
        data TEXT NOT NULL, owner_participant_id INTEGER, created_at TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS target_lists(
        id INTEGER PRIMARY KEY AUTOINCREMENT, participant_id INTEGER NOT NULL REFERENCES participants(id),
        session_id INTEGER NOT NULL REFERENCES sessions(id), target_date TEXT NOT NULL,
        media_id INTEGER REFERENCES media(id), is_late INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 1,
        hidden INTEGER NOT NULL DEFAULT 0, hidden_by INTEGER, hidden_reason TEXT,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(participant_id, session_id, target_date))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS target_items(
        id INTEGER PRIMARY KEY AUTOINCREMENT, list_id INTEGER NOT NULL REFERENCES target_lists(id), position INTEGER NOT NULL,
        text TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0 CHECK(done IN (0,1)), done_at TEXT, created_at TEXT NOT NULL)""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_target_items_list ON target_items(list_id, position)")
    conn.execute("""CREATE TABLE IF NOT EXISTS target_list_history(
        id INTEGER PRIMARY KEY AUTOINCREMENT, list_id INTEGER NOT NULL REFERENCES target_lists(id), version INTEGER NOT NULL,
        snapshot TEXT NOT NULL, actor_id INTEGER, created_at TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS point_adjustments(
        id INTEGER PRIMARY KEY AUTOINCREMENT, participant_id INTEGER NOT NULL REFERENCES participants(id),
        session_id INTEGER NOT NULL REFERENCES sessions(id), amount INTEGER NOT NULL CHECK(amount <> 0),
        reason TEXT NOT NULL, admin_id INTEGER NOT NULL, effective_date TEXT NOT NULL, created_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','reversed')),
        reversed_by INTEGER, reversed_at TEXT, reversal_reason TEXT)""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_adjust_session ON point_adjustments(session_id, participant_id, status)")
    conn.execute("""CREATE TABLE IF NOT EXISTS report_date_changes(
        id INTEGER PRIMARY KEY AUTOINCREMENT, report_id INTEGER NOT NULL REFERENCES daily_reports(id),
        participant_id INTEGER NOT NULL REFERENCES participants(id), session_id INTEGER NOT NULL REFERENCES sessions(id),
        old_date TEXT NOT NULL, new_date TEXT NOT NULL, admin_id INTEGER NOT NULL, reason TEXT NOT NULL,
        original_submitted_at TEXT NOT NULL, changed_at TEXT NOT NULL)""")
    for k, v in (("adjust_max", "500"), ("checklist_max_items", "20"), ("backup_include_media", "0")):
        conn.execute("INSERT OR IGNORE INTO bot_settings(key, value) VALUES(?,?)", (k, v))


def _migration_5(conn):
    """
    Phase-3 upgrade: announcements, profile photos, participant website login.
    PURELY ADDITIVE and safe to re-run: new tables and new settings only; no existing row is touched.
    Announcements start OFF and are never retroactive (nothing from before the upgrade day is ever announced).
    """
    conn.execute("""CREATE TABLE IF NOT EXISTS announcements(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL CHECK(kind IN ('daily_top5','weekly_top5','session_report','achievements')),
        session_id INTEGER NOT NULL REFERENCES sessions(id), period_key TEXT NOT NULL,
        title TEXT NOT NULL, caption TEXT NOT NULL, payload TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','sent','failed','skipped')),
        attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT, next_try_at TEXT NOT NULL,
        chat_id INTEGER, message_id INTEGER, created_at TEXT NOT NULL, sent_at TEXT,
        UNIQUE(kind, session_id, period_key))""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_announcements_due ON announcements(status, next_try_at)")
    conn.execute("""CREATE TABLE IF NOT EXISTS profile_photos(
        participant_id INTEGER PRIMARY KEY REFERENCES participants(id), media_id INTEGER NOT NULL REFERENCES media(id),
        source TEXT NOT NULL CHECK(source IN ('telegram','website','admin')), updated_at TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS profile_photo_history(
        id INTEGER PRIMARY KEY AUTOINCREMENT, participant_id INTEGER NOT NULL REFERENCES participants(id),
        media_id INTEGER REFERENCES media(id), action TEXT NOT NULL CHECK(action IN ('set','removed')),
        source TEXT NOT NULL, actor_id INTEGER, created_at TEXT NOT NULL)""")
    # Only HASHES of login secrets are stored: a database backup never contains a usable login link or cookie.
    conn.execute("""CREATE TABLE IF NOT EXISTS web_login_tokens(
        token_hash TEXT PRIMARY KEY, participant_id INTEGER NOT NULL REFERENCES participants(id),
        created_at TEXT NOT NULL, expires_at TEXT NOT NULL, used_at TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS web_sessions(
        sid_hash TEXT PRIMARY KEY, participant_id INTEGER NOT NULL REFERENCES participants(id), csrf TEXT NOT NULL,
        created_at TEXT NOT NULL, expires_at TEXT NOT NULL, last_seen TEXT NOT NULL, revoked INTEGER NOT NULL DEFAULT 0)""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_web_sessions_participant ON web_sessions(participant_id)")
    today = config.today().isoformat()
    for k, v in (("announce_enabled", "0"), ("announce_chat_id", ""), ("announce_from", today),
                 ("announce_daily_enabled", "1"), ("announce_daily_time", "10:15"),
                 ("announce_weekly_enabled", "1"), ("announce_weekly_time", "10:30"),
                 ("announce_session_enabled", "1"), ("announce_achievements_enabled", "1"),
                 ("web_login_minutes", "10"), ("web_session_days", "14")):
        conn.execute("INSERT OR IGNORE INTO bot_settings(key, value) VALUES(?,?)", (k, v))


def _migration_6(conn):
    """
    Phase-5 part 4: ranks 7-12. ADDITIVE: inserts missing rank rows only. No threshold of an existing row is ever changed
    (admins own them: /setrank) and no score is touched. Old seeded descriptions, which quoted numbers, are refreshed.
    """
    old = {"disciplined": "Show up consistently: reach 40 session points.", "warrior": "Reach 100 session points.",
           "elite": "Reach 180 session points.", "legend": "Reach 260 session points.", "arcane": "Reach 340 session points: the highest rank."}
    top = 0
    for i, (key, name, pts, color, how) in enumerate(DEFAULT_RANKS):
        row = conn.execute("SELECT min_points FROM rank_defs WHERE key=?", (key,)).fetchone()
        if row is None:
            pts = max(pts, top + 1)  # keeps the ladder strictly increasing even if an admin raised a lower rank very high
            conn.execute("INSERT INTO rank_defs(key, name, min_points, color, description, sort_order) VALUES(?,?,?,?,?,?)",
                         (key, name, pts, color, how, i))
        else:
            pts = row[0]
            if key in old:
                conn.execute("UPDATE rank_defs SET description=? WHERE key=? AND description=?", (how, key, old[key]))
        top = max(top, pts)


MIGRATIONS = [(1, _migration_1), (2, _migration_2), (3, _migration_3), (4, _migration_4), (5, _migration_5), (6, _migration_6)]  # append (6, fn)... for future schema changes


def schema_version(conn) -> int:
    if getattr(conn, "is_remote", False):
        # Turso/libSQL does not reliably support SQLite PRAGMA user_version.
        # Keep the schema version in the application settings table instead.
        try:
            row = conn.execute(
                "SELECT value FROM bot_settings WHERE key='schema_version'"
            ).fetchone()
            return int(row[0]) if row else 0
        except sqlite3.OperationalError:
            # The table does not exist yet in a brand-new database.
            return 0

    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0])


def _set_schema_version(conn, version):
    version = int(version)
    if getattr(conn, "is_remote", False):
        # Do not send PRAGMA statements to Turso; store the version in bot_settings.
        conn.execute(
            "INSERT INTO bot_settings(key, value) VALUES('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(version),),
        )
        return

    conn.execute(f"PRAGMA user_version={version}")


def migrate(conn, backup_dir, migrations=None) -> int:
    migrations = MIGRATIONS if migrations is None else migrations
    current = schema_version(conn)
    latest = max((v for v, _ in migrations), default=0)
    if current > latest:
        raise RuntimeError(f"Database schema v{current} is newer than this bot (v{latest}). Update the bot.")
    todo = [(v, fn) for v, fn in sorted(migrations, key=lambda m: m[0]) if v > current]
    if not todo:
        return current
    has_data = current > 0 or _has_table(conn, "p")
    if has_data:  # never migrate existing records without a safety copy
        backup_database(conn, backup_dir, label=f"pre-migration-v{current}")
    for version, fn in todo:
        with transaction(conn):
            fn(conn)
            _set_schema_version(conn, version)
        log.info("Database migrated to schema v%s", version)
    return schema_version(conn)


def open_database(db_path, backup_dir):
    conn = connect(db_path)
    if getattr(conn, "is_remote", False):
        conn.wait_until_ready()  # retries ~35 s, then raises DatabaseUnavailable. Never falls back to a local file.
    migrate(conn, backup_dir)
    return conn


# --------------------------------------------------------------------- sessions
def get_session(conn, session_id):
    return conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()


def get_active_session(conn):
    return conn.execute("SELECT * FROM sessions WHERE is_active=1").fetchone()


def list_sessions(conn):
    return conn.execute("SELECT * FROM sessions ORDER BY session_number DESC, id DESC").fetchall()


def create_session(conn, name, session_number, group_name, start_date, end_date, copy_rules_from=None, make_active=True):
    """New session. Rules are copied from another session when given; old data is untouched."""
    base = {}
    if copy_rules_from is not None:
        src = get_session(conn, copy_rules_from)
        base = {k: src[k] for k in SESSION_COLUMNS if k not in ("name", "group_name", "start_date", "end_date")}
    cols = ["name", "session_number", "group_name", "start_date", "end_date", "created_at"] + list(base)
    vals = [name, session_number, group_name, start_date, end_date, config.now_iso()] + list(base.values())
    with transaction(conn):
        if make_active:
            conn.execute("UPDATE sessions SET is_active=0 WHERE is_active=1")
        cur = conn.execute(
            f"INSERT INTO sessions({','.join(cols)}, is_active) VALUES({','.join('?' * len(cols))}, ?)",
            vals + [1 if make_active else 0])
        # The new session starts from the target its source session ended with (not the source's original column value).
        if copy_rules_from is not None:
            minutes = latest_target_minutes(conn, copy_rules_from)
            if minutes:
                conn.execute("UPDATE sessions SET full_green_minutes=? WHERE id=?", (minutes, cur.lastrowid))
        row = conn.execute("SELECT full_green_minutes FROM sessions WHERE id=?", (cur.lastrowid,)).fetchone()
        conn.execute("INSERT OR IGNORE INTO target_schedule(session_id, effective_date, full_green_minutes, set_by, set_at, reason) "
                     "VALUES(?,?,?,0,?,?)", (cur.lastrowid, start_date, row[0], config.now_iso(), "Baseline at session creation"))
    return cur.lastrowid


def latest_target_minutes(conn, session_id):
    """The most recent (highest effective date) daily target of a session, or None."""
    row = conn.execute("SELECT full_green_minutes FROM target_schedule WHERE session_id=? "
                       "ORDER BY effective_date DESC, id DESC LIMIT 1", (session_id,)).fetchone()
    return int(row[0]) if row else None


def update_session(conn, session_id, **fields):
    if "full_green_minutes" in fields:  # would silently re-grade history; targets change through the effective-dated schedule only
        raise ValueError("Change the daily target with reports.set_daily_target(): it is effective-dated and keeps history intact.")
    for k in fields:
        if k not in SESSION_COLUMNS:
            raise ValueError(f"Unknown session setting: {k}")
    if not fields:
        return
    sets = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE sessions SET {sets} WHERE id=?", [*fields.values(), session_id])


def archive_session(conn, session_id):
    conn.execute("UPDATE sessions SET archived=1, is_active=0 WHERE id=?", (session_id,))


def activate_session(conn, session_id):
    with transaction(conn):
        conn.execute("UPDATE sessions SET is_active=0 WHERE is_active=1")
        conn.execute("UPDATE sessions SET is_active=1, archived=0 WHERE id=?", (session_id,))


# --------------------------------------------------------------------- settings, audit, tokens
def get_setting(conn, key, default=None):
    row = conn.execute("SELECT value FROM bot_settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn, key, value):
    conn.execute("INSERT INTO bot_settings(key, value) VALUES(?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def audit(conn, actor_id, action, entity=None, entity_id=None, details=None):
    conn.execute(
        "INSERT INTO audit_log(created_at, actor_id, action, entity, entity_id, details) VALUES(?,?,?,?,?,?)",
        (config.now_iso(), int(actor_id), action, entity, None if entity_id is None else str(entity_id),
         json.dumps(details, default=str, ensure_ascii=False) if details is not None else None))


def create_pending_action(conn, actor_id, action, payload, ttl_seconds=600) -> str:
    """One-time, expiring confirmation token (used for 'Are you sure?' buttons)."""
    token = secrets.token_urlsafe(6)
    now = config.now()
    conn.execute(
        "INSERT INTO pending_actions(token, actor_id, action, payload, created_at, expires_at) VALUES(?,?,?,?,?,?)",
        (token, int(actor_id), action, json.dumps(payload, default=str),
         now.isoformat(timespec="seconds"), (now + timedelta(seconds=ttl_seconds)).isoformat(timespec="seconds")))
    return token


def consume_pending_action(conn, token, actor_id):
    """Returns (action, payload) exactly once, or None if expired/used/not yours."""
    now_s = config.now_iso()
    with transaction(conn):
        row = conn.execute(
            "SELECT action, payload FROM pending_actions WHERE token=? AND actor_id=? AND used=0 AND expires_at>=?",
            (token, int(actor_id), now_s)).fetchone()
        if row is None:
            return None
        cur = conn.execute("UPDATE pending_actions SET used=1 WHERE token=? AND used=0", (token,))
        if cur.rowcount != 1:
            return None
    return row["action"], json.loads(row["payload"])


def purge_old_pending_actions(conn):
    cutoff = (config.now() - timedelta(days=1)).isoformat(timespec="seconds")
    conn.execute("DELETE FROM pending_actions WHERE expires_at < ?", (cutoff,))
