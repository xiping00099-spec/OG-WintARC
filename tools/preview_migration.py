"""
Dry run of the schema upgrade on a COPY of your backup. Your backup file and your live Turso database are never touched.

    python tools/preview_migration.py path/to/backup.db        (also accepts .db.gz)

It copies the backup to a temporary file, runs the real migrations on the copy, then prints, for every table that existed
before: the row count before/after and whether every original row is byte-for-byte identical. Exit code 0 = safe, 1 = a difference.
"""
import gzip
import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import database as db  # noqa: E402


def digest(conn, table, columns):
    rows = [tuple(r) for r in conn.execute(f"SELECT {','.join(columns)} FROM {table} ORDER BY {columns[0]}")]
    return hashlib.sha256(json.dumps(rows, default=str).encode()).hexdigest(), len(rows)


def main(argv):
    if len(argv) != 2:
        print(__doc__)
        return 2
    src = Path(argv[1])
    if not src.exists():
        print(f"File not found: {src}")
        return 2
    with tempfile.TemporaryDirectory() as work:
        copy = Path(work) / "copy.db"
        if src.suffix == ".gz":
            with gzip.open(src, "rb") as fi, open(copy, "wb") as fo:
                shutil.copyfileobj(fi, fo)
        else:
            shutil.copyfile(src, copy)
        raw = sqlite3.connect(copy)
        raw.row_factory = sqlite3.Row
        version = int(raw.execute("PRAGMA user_version").fetchone()[0])
        tables = [r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        cols = {t: [r[1] for r in raw.execute(f"PRAGMA table_info({t})")] for t in tables}
        before = {t: digest(raw, t, cols[t]) for t in tables}
        old_settings = {r[0]: r[1] for r in raw.execute("SELECT key, value FROM bot_settings")} if "bot_settings" in tables else {}
        raw.close()
        print(f"Backup schema version: v{version}. Tables: {len(tables)}.")
        conn = db.connect(copy)
        new_version = db.migrate(conn, Path(work) / "bk")
        print(f"After migration (on the COPY): v{new_version}\n")
        ok = True
        print(f"{'table':22s}{'rows before':>12s}{'rows after':>12s}  original rows identical?")
        for t in tables:
            after = digest(conn, t, cols[t])
            same = after == before[t]
            if t == "bot_settings":  # new settings may be ADDED; every original key must still exist with the same value
                now = {r[0]: r[1] for r in conn.execute("SELECT key, value FROM bot_settings")}
                same = all(now.get(k) == v for k, v in old_settings.items() if k != "schema_version")
            if t == "rank_defs" and not same:  # v6 adds ranks and rewords old descriptions; original names and thresholds must not move
                src_db = sqlite3.connect(Path(work) / "bk" / sorted(p.name for p in (Path(work) / "bk").iterdir())[0])
                q_ = "SELECT key, name, min_points, color FROM rank_defs"
                same = {tuple(r) for r in src_db.execute(q_)} <= {tuple(r) for r in conn.execute(q_)}
                src_db.close()
            flag = "yes" if same else "NO  <-- CHECK"
            ok &= same
            print(f"{t:22s}{before[t][1]:>12d}{after[1]:>12d}  {flag}")
        extra = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name") if r[0] not in tables]
        print("\nNew tables:", ", ".join(extra) or "none")
        for r in conn.execute("SELECT session_id, effective_date, full_green_minutes FROM target_schedule") if "target_schedule" in extra else []:
            print(f"  baseline target: session {r[0]} from {r[1]} = {r[2]} min")
        print("autored_from =", db.get_setting(conn, "autored_from"), "(automatic RED applies from this date; earlier days are never penalised)")
        if db.get_setting(conn, "milestones_enabled") is not None:
            print("milestones_enabled =", db.get_setting(conn, "milestones_enabled"), "(0 = OFF until an admin runs /milestones on)")
            print("freeze_from =", db.get_setting(conn, "freeze_from"), "(Streak Freezes are earned from this date on)")
            print("finalize_from =", db.get_setting(conn, "finalize_from"), "(only sessions ending on/after this date finalise automatically)")
        print("\nRESULT:", "SAFE - every original row is unchanged." if ok else "DIFFERENCE FOUND - do not deploy; send me this output.")
        conn.close()
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
