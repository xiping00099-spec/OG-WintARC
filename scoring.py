"""
scoring.py - the ONE place where points, rounding, status and streaks are defined.

Everything here is a pure function (no database, no Telegram), so it is
deterministic and easy to test.

STUDY-HOUR ROUNDING POLICY (explicit, configurable per session)
----------------------------------------------------------------
rounding_policy = "tolerance_up" (default)
    Complete hours always count. A leftover part of an hour counts as one more
    hour if it is within `tolerance_minutes` of the next full hour.
    With tolerance = 10:  7h49m -> 7 hours,  7h50m -> 8 hours,  8h09m -> 8 hours,
    8h50m -> 9 hours.  The SAME tolerance decides the full-green threshold:
    7h50m (470 min) is "full green" for an 8-hour threshold.
rounding_policy = "floor"
    Only complete hours count and the tolerance is ignored everywhere
    (7h59m -> 7 hours, not full green).
"""
from dataclasses import dataclass, fields
from datetime import date, timedelta

# ---- visual / logical day statuses (internal values, never inferred from colour) ----
GREEN, HALF, RED, EMPTY, PENDING, HEALTH = "GREEN", "HALF", "RED", "EMPTY", "PENDING", "HEALTH"
HOLIDAY = "HOLIDAY"  # computed from holidays.py, never stored in day_status
ALL_STATUSES = (GREEN, HALF, RED, EMPTY, PENDING, HEALTH, HOLIDAY)
OVERRIDE_STATUSES = (GREEN, HALF, RED, HEALTH, EMPTY)  # what an admin may force
STREAK_OK = (GREEN, HALF)  # statuses that keep a streak alive (HALF counts since the Phase-1 upgrade)
STREAK_NEUTRAL = (HEALTH, HOLIDAY)  # health excuse / global holiday: neither counts towards a streak nor breaks it

ROUND_FLOOR = "floor"
ROUND_TOLERANCE = "tolerance_up"

# sanity limits for user input
MAX_MINUTES_PER_FIELD = 24 * 60
MAX_EXERCISE_COUNT = 10
MAX_QUESTIONS = 1000


@dataclass(frozen=True)
class Rules:
    full_green_minutes: int = 480
    tolerance_minutes: int = 10
    rounding_policy: str = ROUND_TOLERANCE
    points_per_hour: int = 1
    max_exercise_points: int = 2
    subject_min_questions: int = 15
    subject_point_value: int = 1
    penalty_wasted: int = 5
    penalty_partial: int = 2
    penalty_health: int = 3
    apply_partial_penalty: bool = True
    health_penalty_confirmed: bool = False

    @classmethod
    def from_row(cls, row) -> "Rules":
        data = {f.name: row[f.name] for f in fields(cls)}
        data["apply_partial_penalty"] = bool(data["apply_partial_penalty"])
        data["health_penalty_confirmed"] = bool(data["health_penalty_confirmed"])
        return cls(**data)


@dataclass(frozen=True)
class DailyPoints:
    raw_minutes: int
    hours_credited: int
    study_points: int
    exercise_points: int
    subject_points: int
    subjects_met: tuple  # (physics, chemistry, biology) booleans

    @property
    def gross(self) -> int:
        return self.study_points + self.exercise_points + self.subject_points

    def breakdown(self) -> str:
        h, m = divmod(self.raw_minutes, 60)
        subj = ", ".join(n for n, ok in zip(("Physics", "Chemistry", "Biology"), self.subjects_met) if ok) or "none"
        return (
            f"Recorded study: {h}h {m:02d}m\n"
            f"Study-hour points: {self.study_points} ({self.hours_credited} credited hours)\n"
            f"Exercise points: {self.exercise_points}\n"
            f"Subject points: {self.subject_points} ({subj})\n"
            f"Gross points: {self.gross}"
        )


def effective_tolerance(rules: Rules) -> int:
    return rules.tolerance_minutes if rules.rounding_policy == ROUND_TOLERANCE else 0


def credited_hours(minutes: int, rules: Rules) -> int:
    """Whole study hours credited for `minutes` under the configured policy."""
    if minutes < 0:
        raise ValueError("minutes cannot be negative")
    hours, rest = divmod(minutes, 60)
    tol = effective_tolerance(rules)
    if tol > 0 and rest >= 60 - tol:
        hours += 1
    return hours


def is_full_green(minutes: int, rules: Rules) -> bool:
    return minutes + effective_tolerance(rules) >= rules.full_green_minutes


def is_partial(minutes: int, rules: Rules) -> bool:
    return minutes > 0 and not is_full_green(minutes, rules)


def exercise_points(count: int, rules: Rules) -> int:
    if count < 0:
        raise ValueError("exercise count cannot be negative")
    return min(count, rules.max_exercise_points)


def subject_points(physics: int, chemistry: int, biology: int, rules: Rules):
    if min(physics, chemistry, biology) < 0:
        raise ValueError("question counts cannot be negative")
    met = tuple(q >= rules.subject_min_questions for q in (physics, chemistry, biology))
    return sum(met) * rules.subject_point_value, met


def compute_daily_points(total_minutes, exercise_count, physics_q, chemistry_q, biology_q, rules: Rules) -> DailyPoints:
    hours = credited_hours(total_minutes, rules)
    sp, met = subject_points(physics_q, chemistry_q, biology_q, rules)
    return DailyPoints(
        raw_minutes=total_minutes,
        hours_credited=hours,
        study_points=hours * rules.points_per_hour,
        exercise_points=exercise_points(exercise_count, rules),
        subject_points=sp,
        subjects_met=met,
    )


def day_status(report_status, total_minutes, rules: Rules, override=None) -> str:
    """Visual status of a day. Independent from points."""
    if override:
        return override
    if report_status is None:
        return EMPTY
    if report_status == "approved":
        if total_minutes <= 0:
            return RED
        return GREEN if is_full_green(total_minutes, rules) else HALF
    if report_status in ("pending", "correction_requested"):
        return PENDING
    return EMPTY  # draft / rejected


def daterange(start: date, end: date):
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def compute_streaks(statuses: dict, start: date, end: date, today: date):
    """
    Streak policy: a streak is a run of consecutive calendar days that are GREEN or HALF (STREAK_OK).
    * Future days are ignored.
    * Today never breaks the *current* streak while it is still EMPTY or PENDING.
    * HEALTH and HOLIDAY days are skipped: they neither count nor break.
    * Any other past day (RED, EMPTY, PENDING) ends the run.
    Returns (current, longest).
    """
    last = min(end, today)
    longest = run = 0
    for d in daterange(start, last):
        if statuses.get(d, EMPTY) in STREAK_OK:
            run += 1
            longest = max(longest, run)
        elif statuses.get(d, EMPTY) not in STREAK_NEUTRAL:
            run = 0
    d = last
    if d == today and statuses.get(d, EMPTY) in (EMPTY, PENDING):
        d -= timedelta(days=1)
    current = 0
    while d >= start and statuses.get(d, EMPTY) in STREAK_OK + STREAK_NEUTRAL:
        current += statuses[d] in STREAK_OK
        d -= timedelta(days=1)
    return current, longest


# ------------------------------------------------------------------ streak with freezes
@dataclass
class StreakResult:
    current: int = 0
    longest: int = 0
    frozen: tuple = ()      # dates a freeze protected (the missed day is NOT turned into a green day, its penalty stays)
    earned: tuple = ()      # dates on which a freeze was earned
    stock: int = 0          # freezes available right now
    reached: dict = None    # streak length -> first date it was reached (for milestone dates)


def simulate_streaks(statuses: dict, start: date, end: date, today: date, freeze_every: int = 7, open_days=frozenset(),
                     freeze_from: date = None) -> StreakResult:
    """
    Streak with Streak Freezes. One deterministic pass over the calendar, so the bot, the website and the milestones
    can never disagree. Rules:
    * GREEN and HALF are eligible days: the streak grows by one.
    * A freeze is earned each time the streak reaches a multiple of `freeze_every` (0 = freezes off).
    * A settled missed day (RED or no report) breaks the streak, UNLESS a freeze is available and a streak is alive and
      the previous day was not itself frozen: then one freeze is used, the streak is kept (the frozen day adds nothing), and the
      day keeps its own status and penalty. A freeze never covers two days in a row; the second consecutive miss breaks the streak.
    * Undecided days neither count nor break: today, days still inside the report deadline (`open_days`) with no report, and
      days whose report is PENDING approval (submission and approval are separate states).
    * HEALTH (individual excuse) and HOLIDAY (global) are neutral: they neither count nor break, and use no freeze.
    * `freeze_from`: freezes are only EARNED on or after this date (so switching the feature on never rewrites past streaks).
    """
    last = min(end, today)
    run = longest = stock = 0
    prev_frozen = False
    frozen, earned, reached = [], [], {}
    for d in daterange(start, last):
        st = statuses.get(d, EMPTY)
        if st in STREAK_OK:
            run += 1
            prev_frozen = False
            longest = max(longest, run)
            reached.setdefault(run, d)
            if freeze_every and run % freeze_every == 0 and (freeze_from is None or d >= freeze_from):
                stock += 1
                earned.append(d)
        elif st == PENDING or st in STREAK_NEUTRAL or (st == EMPTY and (d == today or d in open_days)):
            continue
        elif run > 0 and stock > 0 and not prev_frozen:
            stock -= 1
            frozen.append(d)
            prev_frozen = True
        else:
            run = 0
            prev_frozen = False
    return StreakResult(run, longest, tuple(frozen), tuple(earned), stock, reached)


# ------------------------------------------------------------------ lifetime (cross-session) streak
# How one calendar day behaves in a chain. Higher number wins when two sessions cover the same date.
DAY_MISS, DAY_NEUTRAL, DAY_FROZEN, DAY_OK = 0, 1, 2, 3


def chain_kind(status, d: date, today: date, open_days=frozenset(), frozen=False) -> int:
    """The same classification simulate_streaks applies. `frozen` = the SESSION simulation protected this day with a freeze."""
    if status in STREAK_OK:
        return DAY_OK
    if status in STREAK_NEUTRAL:
        return DAY_NEUTRAL
    if frozen:
        return DAY_FROZEN
    if status == PENDING or (status == EMPTY and (d == today or d in open_days)):
        return DAY_NEUTRAL
    return DAY_MISS


def chain_streak(kinds: dict, today: date, holidays=frozenset()):
    """
    Consecutive calendar days across sessions. `kinds` = {date: DAY_*} for every date that some session covers.
    A date that NO session covers has no attendance record, so it breaks the chain (continuity is never assumed);
    only today is left undecided. A global holiday is neutral even when no session covers it. No freeze is earned or spent here: frozen days come from the session results.
    Returns (current, longest, {length: first date}, number of uncovered days).
    """
    run = longest = uncovered = 0
    reached = {}
    if not kinds:
        return 0, 0, reached, 0
    for d in daterange(min(kinds), today):
        kind = kinds.get(d)
        if kind is None:
            if d != today and d not in holidays:
                uncovered += 1
                run = 0
        elif kind == DAY_OK:
            run += 1
            longest = max(longest, run)
            reached.setdefault(run, d)
        elif kind == DAY_MISS:
            run = 0
    return run, longest, reached, uncovered
