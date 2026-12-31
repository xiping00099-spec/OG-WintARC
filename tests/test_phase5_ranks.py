import database as db
import web_badges as wb

OLD = [("initiate", 0), ("disciplined", 40), ("warrior", 100), ("elite", 180), ("legend", 260), ("arcane", 340)]


def test_existing_ladder_keeps_its_thresholds_and_gains_six_ranks(tmp_path):
    c = db.open_database(tmp_path / "a.db", tmp_path / "bk")
    c.execute("DELETE FROM rank_defs WHERE sort_order > 5")
    for key, pts in OLD:
        c.execute("UPDATE rank_defs SET min_points=? WHERE key=?", (pts, key))
    db._migration_6(c)
    db._migration_6(c)  # safe to repeat
    rows = [(r["key"], r["min_points"]) for r in c.execute("SELECT * FROM rank_defs ORDER BY min_points")]
    assert rows[:6] == OLD
    assert [p for _, p in rows[6:]] == [650, 850, 1100, 1400, 1750, 2150]


def test_every_rank_has_its_own_emblem():
    assert len(wb.RANK_ORDER) == 12
    assert len({wb.insignia(k, "#ffffff") for k in wb.RANK_ORDER}) == 12
