"""Phase 5, part 11: a populated pre-Phase-5 (schema v5) database survives the upgrade, session switching and every page."""
from datetime import date

import config
import database as db
import participants as ppl
import web
from conftest import ADMIN, approved_report
from test_web import get

NEW_RANKS = ("ascendant", "vanguard", "sovereign", "mythic", "eternal", "transcendent")
PUBLIC = ["/", "/leaderboard", "/streaks", "/stats", "/calendar", "/participants", "/sessions", "/ranks", "/about",
          "/settings", "/gallery", "/login", "/admin/login", "/healthz"]


def snapshot(conn):
    """Every row of every table except the two the upgrade is allowed to write."""
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    return {n: sorted(repr(tuple(r)) for r in conn.execute(f"SELECT * FROM {n}"))
            for n in names if n not in ("rank_defs", "bot_settings")}


def test_upgrade_from_v5_keeps_records_and_history(tmp_path, monkeypatch):
    path, backups = tmp_path / "old.db", tmp_path / "bk"
    conn = db.connect(path)
    db.migrate(conn, backups, db.MIGRATIONS[:5])
    conn.execute(f"DELETE FROM rank_defs WHERE key IN ({','.join('?' * len(NEW_RANKS))})", NEW_RANKS)
    first = db.get_active_session(conn)
    person = ppl.register(conn, "Old Member", "dummy", first["id"], telegram_user_id=5001)
    for day in range(1, 6):
        approved_report(conn, person, first, date(2026, 11, day))
    before = snapshot(conn)
    ranks = {r[0]: r[1] for r in conn.execute("SELECT key, min_points FROM rank_defs")}

    db.migrate(conn, backups)
    assert db.schema_version(conn) == 6
    assert snapshot(conn) == before
    after = {r[0]: r[1] for r in conn.execute("SELECT key, min_points FROM rank_defs")}
    assert len(after) == 12 and all(after[k] == v for k, v in ranks.items())
    assert list(backups.glob("*pre-migration-v5*"))

    second = db.create_session(conn, "Next", 99, "G", "2026-11-01", "2026-11-30", copy_rules_from=first["id"])
    assert db.get_active_session(conn)["id"] != first["id"] and second
    assert snapshot(conn)["daily_reports"] == before["daily_reports"]

    monkeypatch.setattr(web, "CACHE_SECONDS", 0)
    cfg = config.Config(bot_token="", admin_ids=frozenset({ADMIN}), db_path=path, backup_dir=backups, log_level="INFO",
                        font_path="", run_mode="web", port=0, web_admin_password="pw", web_secret="s")
    import threading
    server = web.WebServer(("127.0.0.1", 0), cfg)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        for url in PUBLIC + [f"/participant/{person['id']}?s={first['id']}", f"/session?s={first['id']}"]:
            status = get(base + url)[0]
            assert status == 200, (url, status)
        assert get(f"{base}/participant/{person['id']}")[0] == 404  # not a member of the new, active session
        for url in ("/me", "/admin"):
            assert get(base + url)[0] in (200, 302, 303), url
    finally:
        server.shutdown()
        server.server_close()
        conn.close()
