"""Phase 4 (1): personal dashboard data, rank/compare charts and the pages that show them."""
from datetime import date, datetime

import pytest

import config
import database as db
import leaderboard
import participants as ppl
import perf
import reports
import web_charts as charts
from conftest import approved_report
from test_phase3_web import _fresh, call, login, site  # noqa: F401  (fixtures/helpers)


@pytest.fixture
def league(conn, session):
    config.now_func = lambda: datetime(2026, 11, 12, 12, 0, tzinfo=config.TZ)
    people = {}
    for i, (name, mins) in enumerate([("Alice", 480), ("Bob", 420), ("Cara", 360), ("Dan", 300)]):
        people[name] = ppl.register(conn, name, "dummy", session["id"], telegram_user_id=300 + i)
        for d in range(1, 11):
            approved_report(conn, people[name], session, date(2026, 11, d), indep=mins if not (name == "Dan" and d > 5) else 480)
    return people


def data_for(conn, session, pid):
    return perf.build(conn, session, reports.build_summaries(conn, session, config.today(), only_active=False), pid, config.today())


def test_numbers_agree_with_the_leaderboard(conn, session, league):
    board = leaderboard.rank(reports.build_summaries(conn, session, config.today()), "net")
    for rank, s in board:
        d = data_for(conn, session, s.participant_id)
        assert d["cur_rank"] == rank and d["net"] == s.net_points and d["n"] == 4
        assert sum(w["gain"] for w in d["weeks"]) == s.net_points          # weekly gains add up to the total
        assert d["best_rank"] <= d["cur_rank"] and len(d["ranks"]) == len(d["dates"]) == len(d["points"]) == 12
    top = data_for(conn, session, league["Alice"]["id"])
    assert top["above"] is None and top["below"]["name"] in ("Bob", "Dan")


def test_gap_to_next_place_is_the_real_gap(conn, session, league):
    summ = {s.name: s.net_points for s in reports.build_summaries(conn, session, config.today())}
    board = leaderboard.rank(reports.build_summaries(conn, session, config.today()), "net")
    mid = board[1][1]                                                     # second place: somebody above AND below
    d = data_for(conn, session, mid.participant_id)
    assert d["above"] is not None and d["above"]["gap"] == summ[d["above"]["name"]] - summ[mid.name] > 0
    assert d["below"]["gap"] == summ[mid.name] - summ[d["below"]["name"]] > 0
    assert d["vs_avg"] == pytest.approx(summ[mid.name] - sum(summ.values()) / 4)
    last = data_for(conn, session, board[-1][1].participant_id)
    assert last["below"] is None and last["cur_rank"] == 4


def test_momentum_and_unknown_participant(conn, session, league):
    d = data_for(conn, session, league["Dan"]["id"])
    assert d["last7"] == sum(x for x in [d["points"][-1] - d["points"][-8]]) and d["prev7"] is not None
    assert perf.build(conn, session, reports.build_summaries(conn, session, config.today()), 99999, config.today()) is None


def test_rank_chart_puts_rank_one_on_top_and_is_safe():
    svg = charts.rank_chart([3, 2, 1, 2], ["1", "2", "3", "4"], ["a", "b", "<script>c</script>", "d"], "aria", 6)
    ys = [float(x) for x in __import__("re").findall(r'class="hit" cx="[\d.]+" cy="([\d.]+)"', svg)]
    assert ys[2] < ys[1] < ys[0] and "<script>" not in svg and "podium-band" in svg and "best-ring" in svg and ">#1<" in svg and ">#6<" in svg
    assert charts.rank_chart([], [], [], "x", 3) == ""
    flat = charts.rank_chart([1, 1, 1], ["1", "2", "3"], ["a", "b", "c"], "x", 1)      # one-person cohort: no divide-by-zero
    assert "<svg" in flat


def test_compare_chart_has_two_lines_and_handles_negatives():
    svg = charts.compare_chart([0, 5, -3], [1, 2, 3], ["1", "2", "3"], ["a", "b", "c"], "aria")
    assert svg.count('class="stroke') == 2 and "s2" in svg and charts.compare_chart([], [], [], [], "x") == ""


def test_profile_page_and_my_space_show_the_dashboard(site, conn, session):
    config.now_func = lambda: datetime(2026, 11, 10, 12, 0, tzinfo=config.TZ)
    ppl.register(conn, "<img src=x onerror=alert(1)>", "dummy", session["id"], telegram_user_id=9001)
    for d in range(1, 6):
        approved_report(conn, conn.execute("SELECT * FROM participants WHERE telegram_user_id=9001").fetchone(), session, date(2026, 11, d), indep=500)
    pid = site.people[0]["id"]
    status, html, _ = call(f"{site.base}/participant/{pid}")
    assert status == 200 and "Rank history" in html and 'class="chart line rank"' in html and "Points vs the average" in html and "Points by week" in html
    assert "<img src=x" not in html and "onerror=alert" not in html.replace("&lt;img src=x onerror=alert(1)&gt;", "")
    cookie, _, _ = login(site)
    mine = call(f"{site.base}/me", cookie=cookie)[1]
    assert "My performance" in mine and mine.index("My performance") < mine.index('id="targets"')
