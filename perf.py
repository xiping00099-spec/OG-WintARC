"""
perf.py - one participant's performance story, computed from the SAME records as the leaderboard (via rankhistory).

Pure data, read-only: rank per day, cumulative points vs the cohort average, weekly gains, distance to the next place, momentum.
Used by the website's personal dashboard (public profile page and the logged-in "My space").
"""
from datetime import timedelta

import rankhistory as rh


def build(conn, session, summaries, pid, today):
    """Returns a dict, or None when there is nothing to show (not a member, or the session has not started)."""
    mine = next((s for s in summaries if s.participant_id == pid), None)
    if mine is None:
        return None
    cohort = [s.participant_id for s in summaries if s.active]
    if pid not in cohort:
        cohort.append(pid)
    h = rh.build(conn, session, summaries, upto=today)
    if not h.dates:
        return None
    ranks = [{p: r for r, p in rh.ranking(h, d, cohort)} for d in h.dates]
    series_rank = [r[pid] for r in ranks]
    cum = h.cum[pid]
    avg = [sum(h.cum[p][i] for p in cohort) / len(cohort) for i in range(len(h.dates))]
    n = len(cohort)
    best_rank = min(series_rank)
    best_date = h.dates[series_rank.index(best_rank)]
    # weekly gains (ISO weeks, partial first/last week included)
    weeks, seen = [], []
    for d in h.dates:
        mon, sun = rh.week_bounds(d)
        if mon in seen:
            continue
        seen.append(mon)
        last = min(sun, h.dates[-1])
        weeks.append({"start": max(mon, h.dates[0]), "end": last, "gain": h.gain(pid, max(mon, h.dates[0]), last), "rank": ranks[h.index(last)][pid],
                      "days": (last - max(mon, h.dates[0])).days + 1})
    today_ranking = rh.ranking(h, h.dates[-1], cohort)
    above = below = None
    for i, (r, p) in enumerate(today_ranking):
        if p == pid:
            if i > 0:
                above = next(((rr, pp) for rr, pp in reversed(today_ranking[:i]) if h.cum[pp][-1] > cum[-1]), None)
            if i + 1 < len(today_ranking):
                below = next(((rr, pp) for rr, pp in today_ranking[i + 1:] if h.cum[pp][-1] < cum[-1]), None)
    last7 = sum(h.daily[pid][d] for d in h.dates[-7:])
    prev7 = sum(h.daily[pid][d] for d in h.dates[-14:-7]) if len(h.dates) > 7 else None
    cur_rank = series_rank[-1]
    return {
        "dates": h.dates, "ranks": series_rank, "points": cum, "avg": avg, "n": n, "cur_rank": cur_rank, "best_rank": best_rank, "best_date": best_date,
        "weeks": weeks, "last7": last7, "prev7": prev7, "net": cum[-1],
        "above": ({"gap": h.cum[above[1]][-1] - cum[-1], "name": h.names[above[1]], "pid": above[1]} if above else None),
        "below": ({"gap": cum[-1] - h.cum[below[1]][-1], "name": h.names[below[1]], "pid": below[1]} if below else None),
        "top_pct": max(1, round(100 * cur_rank / n)), "vs_avg": cum[-1] - avg[-1],
        "moved": (series_rank[-8] - cur_rank) if len(series_rank) > 7 else (series_rank[0] - cur_rank),
    }
