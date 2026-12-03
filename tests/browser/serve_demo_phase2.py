"""Phase 2 demo: throwaway database with made-up people: a finalised Session 2 (badges), a running Session 3 (milestones, a Streak Freeze)."""
import os, pathlib, random, sys, tempfile
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from datetime import date, datetime
import achievements as ach, config, database as db, participants as ppl, reports, web

def clock(y, m, d, h=12):
    config.now_func = lambda: datetime(y, m, d, h, 0, tzinfo=config.TZ)

tmp = pathlib.Path(tempfile.mkdtemp())
clock(2026, 12, 2)
conn = db.open_database(tmp / "demo.db", tmp / "bk")
s2 = db.get_active_session(conn)
db.set_setting(conn, "freeze_from", "2026-11-01")
random.seed(11)
names = ["Aarav Sharma", "Ishita Rao", "Rohan K.", "Meera Nair", "Zoya Khan", "Karthik Iyer", "Dev Patel", "Ananya Das"]
quality = [.97, .9, .8, .93, .7, .85, .6, .5]  # chance that a day is a proper day
people = []
for i, n in enumerate(names):
    p = ppl.register(conn, n, "school" if i % 2 else "dummy", s2["id"], telegram_user_id=300 + i)
    people.append(p)
    for k in range(30):
        if random.random() < quality[i]:
            mins = random.choice([480, 500, 520, 480, 360])
            reports.submit_report(conn, p, s2, date(2026, 11, 1 + k), dict(independent_minutes=mins, exercise_count=random.randint(1, 3), physics_q=15, chemistry_q=random.choice([0, 15]), biology_q=15), 9, by_admin=True)
ach.evaluate_session(conn, s2, date(2026, 11, 30))
ach.finalize_session(conn, s2, config.now(), force=True, admin_id=9)
# session 3 is created and runs
sid = db.create_session(conn, "WINTER ARC", 3, "THE OG ASSOCIATION", "2026-12-01", "2026-12-31", copy_rules_from=s2["id"], make_active=True)
s3 = db.get_session(conn, sid)
for p in people:
    conn.execute("INSERT INTO session_members(session_id, participant_id, enrolled_at, is_active) VALUES(?,?,?,1)", (sid, p["id"], "2026-12-01T08:00:00+05:30"))
clock(2026, 12, 10)
for i, p in enumerate(people):
    for d in range(1, 10):
        if i == 3 and d == 8:
            continue  # Meera misses Dec 8: her freeze (earned after 7 days) protects the streak
        if random.random() < quality[i] + .03:
            reports.submit_report(conn, p, s3, date(2026, 12, d), dict(independent_minutes=random.choice([480, 500, 360]), exercise_count=2, physics_q=15, chemistry_q=15, biology_q=15), 9, by_admin=True)
ach.evaluate_session(conn, s3, date(2026, 12, 10))
cfg = config.Config(bot_token="", admin_ids=frozenset({9}), db_path=tmp / "demo.db", backup_dir=tmp / "bk", log_level="INFO", font_path="", run_mode="web", port=0,
                    web_admin_password="demo-password-123", web_secret="k")
srv = web.WebServer(("127.0.0.1", int(os.environ.get("PORT", "18091"))), cfg)
print("READY", flush=True)
srv.serve_forever()
