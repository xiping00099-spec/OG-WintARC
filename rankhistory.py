"""
rankhistory.py - points and rank *as of any past day*, replayed from the stored records.

Used by the daily/weekly Top 5 announcements (movement arrows, "points gained") and, in Phase 4, by rank-history charts.

Single source of truth: the daily changes are taken from the SAME records `reports.build_summaries` uses (approved-report points,
active penalties, session-milestone bonus, active admin adjustments), and the final cumulative total of every participant is
checked against `Summary.net_points` by the tests. A past standing can therefore never disagree with the leaderboard.

Read-only: this module never writes.
"""
from dataclasses import dataclass, field
from datetime import date, timedelta

import reports
import scoring


@dataclass
class History:
    dates: list                                   # every day of the session up to `upto`
    names: dict                                   # participant_id -> display name
    daily: dict = field(default_factory=dict)     # pid -> {date: net change that day}
    minutes: dict = field(default_factory=dict)   # pid -> {date: verified minutes that day}
    cum: dict = field(default_factory=dict)       # pid -> [cumulative net after each date]
    cum_minutes: dict = field(default_factory=dict)

    def index(self, d: date) -> int:
        """Position of day `d` in `dates` (clamped to the available range); -1 when the session had not started."""
        if not self.dates or d < self.dates[0]:
            return -1
        return min((d - self.dates[0]).days, len(self.dates) - 1)

    def net_on(self, pid, d: date) -> int:
        i = self.index(d)
        return self.cum[pid][i] if i >= 0 else 0

    def gain(self, pid, start: date, end: date) -> int:
        """Net points earned from `start` to `end` inclusive."""
        return sum(v for d, v in self.daily[pid].items() if start <= d <= end)

    def minutes_between(self, pid, start: date, end: date) -> int:
        return sum(v for d, v in self.minutes[pid].items() if start <= d <= end)


def _clamp(d: date, lo: date, hi: date) -> date:
    return max(lo, min(hi, d))


def build(conn, session, summaries, upto: date = None) -> History:
    """Replay the session day by day up to `upto` (default: today or the session end, whichever is earlier)."""
    start, end = reports.session_range(session)
    import config
    upto = min(upto or config.today(), end)
    dates = list(scoring.daterange(start, upto)) if upto >= start else []
    h = History(dates, {s.participant_id: s.name for s in summaries})
    sid = session["id"]
    bonus, adjust = {}, {}
    for r in conn.execute("SELECT participant_id, unlocked_on, points FROM milestone_awards WHERE session_id=? AND scope='session'", (sid,)):
        d = _clamp(date.fromisoformat(r["unlocked_on"]), start, end)
        bonus.setdefault(r["participant_id"], {}).setdefault(d, 0)
        bonus[r["participant_id"]][d] += r["points"]
    for r in conn.execute("SELECT participant_id, effective_date, amount FROM point_adjustments WHERE session_id=? AND status='active'", (sid,)):
        d = _clamp(date.fromisoformat(r["effective_date"]), start, end)
        adjust.setdefault(r["participant_id"], {}).setdefault(d, 0)
        adjust[r["participant_id"]][d] += r["amount"]
    for s in summaries:
        pid = s.participant_id
        daily, mins = {}, {}
        for d in dates:
            rec = s.days.get(d)
            gross = rec.points.gross if rec is not None and rec.points is not None else 0
            change = gross - (rec.penalty if rec is not None else 0)
            change += bonus.get(pid, {}).get(d, 0) + adjust.get(pid, {}).get(d, 0)
            daily[d] = change
            mins[d] = rec.minutes if rec is not None and rec.points is not None else 0
        # bonuses/adjustments dated after `upto` are not part of the past standing (but are in Summary.net_points, which is "today")
        h.daily[pid], h.minutes[pid] = daily, mins
        run, run_m, series, series_m = 0, 0, [], []
        for d in dates:
            run += daily[d]
            run_m += mins[d]
            series.append(run)
            series_m.append(run_m)
        h.cum[pid], h.cum_minutes[pid] = series, series_m
    return h


def ranking(h: History, d: date, pids=None):
    """[(rank, pid)] as of the end of day `d`. Equal net points share a rank (same rule as the leaderboard); ties are
    ordered by verified minutes, then name, then id."""
    i = h.index(d)
    pids = list(h.names) if pids is None else list(pids)
    key = lambda pid: (-(h.cum[pid][i] if i >= 0 else 0), -(h.cum_minutes[pid][i] if i >= 0 else 0), h.names[pid].casefold(), pid)  # noqa: E731
    out, last_val, last_rank = [], None, 0
    for pos, pid in enumerate(sorted(pids, key=key), 1):
        v = h.cum[pid][i] if i >= 0 else 0
        last_rank = last_rank if v == last_val else pos
        last_val = v
        out.append((last_rank, pid))
    return out


def rank_map(h: History, d: date, pids=None) -> dict:
    return {pid: r for r, pid in ranking(h, d, pids)}


def week_bounds(d: date):
    """Monday..Sunday (ISO week) containing `d`."""
    mon = d - timedelta(days=d.weekday())
    return mon, mon + timedelta(days=6)
