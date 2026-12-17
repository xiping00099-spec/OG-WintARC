"""bests.py - a participant's personal records for the current session, from the same day records as the leaderboard. Pure and read-only."""
from datetime import timedelta

import scoring

FRESH_DAYS = 3   # a record set within this many days is flagged "new"


def _fresh(d, today):
    return d is not None and (today - d).days <= FRESH_DAYS


def compute(summary, perf_data, today):
    """Ordered list of {key, label, value, detail, on (date|None), fresh (bool)}. Records need at least one scored day."""
    scored = [(d, r) for d, r in sorted(summary.days.items()) if r.points is not None and not r.future]
    out = []
    if scored:
        d, r = max(scored, key=lambda x: (x[1].points.gross, -x[0].toordinal()))
        out.append({"key": "best_day", "label": "Best day", "value": f"{r.points.gross} pts", "detail": f"{r.minutes // 60}h {r.minutes % 60:02d}m verified study", "on": d})
        d, r = max(scored, key=lambda x: (x[1].minutes, -x[0].toordinal()))
        out.append({"key": "long_day", "label": "Longest study day", "value": f"{r.minutes // 60}h {r.minutes % 60:02d}m", "detail": f"{r.points.gross} pts that day", "on": d})
    if perf_data and perf_data["weeks"]:
        full = [w for w in perf_data["weeks"] if w["days"] >= 5] or perf_data["weeks"]
        w = max(full, key=lambda w: (w["gain"], -w["start"].toordinal()))
        out.append({"key": "best_week", "label": "Best week", "value": f"{w['gain']:+d} pts", "detail": f"{w['start'].day} {w['start']:%b} – {w['end'].day} {w['end']:%b}", "on": w["end"]})
    # longest run of consecutive calendar days that were all full green
    best_run, run, run_end, prev_green_day = 0, 0, None, None
    for d, r in sorted(summary.days.items()):
        if r.status == scoring.GREEN and not r.future:
            run = run + 1 if prev_green_day is not None and d == prev_green_day + timedelta(days=1) else 1
            prev_green_day = d
            if run > best_run:
                best_run, run_end = run, d
        else:
            run, prev_green_day = 0, None
    if best_run:
        out.append({"key": "green_run", "label": "Longest full-green run", "value": f"{best_run} day{'s' if best_run != 1 else ''}", "detail": "consecutive full-green days", "on": run_end})
    if summary.longest_streak:
        out.append({"key": "streak", "label": "Longest streak", "value": f"{summary.longest_streak} days", "detail": "streak freezes included", "on": None})
    if perf_data:
        out.append({"key": "best_rank", "label": "Best rank", "value": f"#{perf_data['best_rank']}", "detail": f"of {perf_data['n']} participants", "on": perf_data["best_date"]})
    for b in out:
        b["fresh"] = _fresh(b["on"], today)
    return out
