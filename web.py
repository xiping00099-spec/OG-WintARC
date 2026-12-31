"""
web.py - the WINTER ARC website: dashboard, calendar, leaderboard, streaks, statistics, participants,
profiles, settings, About the Creator and a read-only admin control room.

* Runs inside the same process as the bot and reads the SAME SQLite database file.
* Pure standard library. Pages are rendered on the server; a small static JavaScript file adds interactions.
* Every request opens its own connection with PRAGMA query_only=ON, so the website can never change records
  (the only write is one audit line when an admin downloads the export).
* Public pages show names and verified numbers only: no notes, Telegram IDs or review comments.
"""
import re
import gzip
import email.policy
import hmac
import json
import contextlib
import hashlib
import logging
import secrets
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from email.parser import BytesParser
from urllib.parse import parse_qs, urlparse

import config
import dashboard
import database as db
import achievements
import adjustments
import dbconn
import export
import leaderboard
import media
import participants as ppl
import bests
import gallery
import integrity
import perf
import photos
import reports
import targets
import scoring
import streak_badges
import study_hours
from web_history import rank_timeline
import web_badges as wb
import web_characters as wc
import web_charts as charts
import web_hours
import web_me
import web_streaks
import webauth
from utils import ValidationError, fmt_hours, fmt_minutes
from web_doctor import STATES as DOCTOR_STATES, doctor
from web_theme import (STATIC_DIR, STATIC_FILES, asset_version, count, empty_state, human_range, initials, layout, meter, page_head,
                       stat_item, stats_row, status_dot)
from web_theme_base import q

log = logging.getLogger("winter_arc.web")
CACHE_SECONDS = 5          # statistics are recalculated at most every 5 s however many visitors there are
SESSION_HOURS = 8          # admin login lasts 8 hours
STATUS_NAME = {"GREEN": "Full green", "HALF": "Partial", "RED": "Failed", "PENDING": "Pending", "HEALTH": "Health day", "HOLIDAY": "Holiday", "EMPTY": "No record"}
REPORT_NAME = {"approved": "Approved", "pending": "Awaiting approval", "correction_requested": "Correction requested", "rejected": "Rejected", "draft": "Draft"}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; media-src 'self'; font-src 'self'; "
       "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
_cache, _cache_lock = {}, threading.Lock()
_attempts, _attempts_lock = {}, threading.Lock()
_static_cache = {}


# ------------------------------------------------------------------ data access
def open_ro(db_path):
    if db.is_remote():  # Turso: the SAME shared connection the bot uses, wrapped so nothing can write through it
        return db.connect_readonly(db_path)
    conn = sqlite3.connect(str(db_path), timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


class Ctx:
    """Everything one page needs: a read-only connection, the chosen session, cached statistics."""

    def __init__(self, cfg, query):
        self.cfg, self.query = cfg, query
        self.conn = open_ro(cfg.db_path)
        self.sessions = db.list_sessions(self.conn)
        self.default = db.get_active_session(self.conn) or (self.sessions[0] if self.sessions else None)
        self.session = self.default
        sid = (query.get("s") or [""])[0]
        if sid.isdigit():
            self.session = db.get_session(self.conn, int(sid)) or self.default
        self.today = config.today()

    def url(self, path, **params):
        if self.session is not None and self.default is not None and self.session["id"] != self.default["id"]:
            params.setdefault("s", self.session["id"])
        return path + ("?" + "&".join(f"{k}={v}" for k, v in params.items()) if params else "")

    @property
    def summaries(self):
        key = (str(self.cfg.db_path), self.session["id"], self.today)
        now = time.monotonic()
        with _cache_lock:
            hit = _cache.get(key)
            if hit and now - hit[0] < CACHE_SECONDS:
                return hit[1]
        lock = getattr(self.conn, "tx_lock", None)  # shared connection: one consistent snapshot, no writer in between
        with (lock if lock is not None else contextlib.nullcontext()):
            data = reports.build_summaries(self.conn, self.session, self.today, only_active=False)
        with _cache_lock:
            _cache[key] = (now, data)
            if len(_cache) > 50:
                _cache.clear()
        return data

    @property
    def avatars(self):
        """{participant_id: media token} of everybody with a public profile photo (one query per request)."""
        if not hasattr(self, "_avatars"):
            self._avatars = photos.tokens_for(self.conn)
        return self._avatars

    @property
    def active(self):
        return [s for s in self.summaries if s.active]

    @property
    def ranks(self):
        if not hasattr(self, "_ranks"):
            self._ranks = achievements.list_ranks(self.conn)
        return self._ranks

    @property
    def badges(self):
        """{participant_id: [permanent badges, most prestigious first]} (all sessions: a badge never expires)."""
        if not hasattr(self, "_badges"):
            self._badges = achievements.badges_by_participant(self.conn)
        return self._badges

    @property
    def targets_today(self):
        """Old-style planned hours for today (kept readable for days that were planned before checklists existed)."""
        rows = self.conn.execute("SELECT participant_id, planned_minutes FROM daily_targets WHERE session_id=? AND target_date=?",
                                 (self.session["id"], self.today.isoformat())).fetchall()
        return {r["participant_id"]: r["planned_minutes"] for r in rows}

    @property
    def checklists_today(self):
        """{participant_id: (done, total, has_image)} for today's visible target checklists (one query)."""
        if not hasattr(self, "_checklists_today"):
            self._checklists_today = targets.summaries_for_date(self.conn, self.session["id"], self.today)
        return self._checklists_today

    def page(self, title, body, active, head_extra="", foot_extra=""):
        return layout(title, body, active, self.session, self.url, self.sessions, head_extra, foot_extra)

    def close(self):
        self.conn.close()


# ------------------------------------------------------------------ shared pieces
def day_label(d: date) -> str:
    return f"{d:%a} {d.day} {d:%b}"


def link(ctx, s):
    return f'<a href="{q(ctx.url("/participant/" + str(s.participant_id)))}">{q(s.name)}</a>'


def name_cell(ctx, s):
    """Name + current-session rank + permanent badges from earlier (and this) sessions. Badges never affect the ranking."""
    rank = achievements.rank_for(ctx.ranks, s.net_points)
    return f'<span class="nm">{web_me.avatar_html(ctx.avatars.get(s.participant_id), s.name, 28, "avatar sm")}<span data-rg="{(wb.tier(rank["key"]) - 1) // 3 + 1}" style="--rk:{q(wb.color_of(rank["color"]))}">{link(ctx, s)}</span></span><span class="name-tags">{wb.rank_chip(rank, compact=True)}{wb.badge_chips(ctx.badges.get(s.participant_id, []))}</span>'


def legend():
    items = [("GREEN", "Full green"), ("HALF", "Partial"), ("RED", "Failed"), ("PENDING", "Pending report"), ("HEALTH", "Health day"), ("HOLIDAY", "Holiday"), ("EMPTY", "No record")]
    return ('<div class="legend" aria-label="Legend">' + "".join(f'<span>{status_dot(k)}{t}</span>' for k, t in items)
            + f'<span class="lg-ice">{wb.ICE}Streak frozen</span></div>')


def day_button(rec, with_data=True):
    st = rec.status
    short = fmt_minutes(rec.minutes).replace(" ", "") if rec.minutes else {"PENDING": "pending", "RED": "failed", "HEALTH": "health", "HOLIDAY": "holiday"}.get(st, "")
    status = (STATUS_NAME[st] + (" (set by admin)" if rec.source == "override" else "")
              + (" · streak frozen: the streak is protected, the day and its penalty are unchanged" if rec.frozen else ""))
    study = fmt_minutes(rec.minutes) if rec.minutes else ""
    points = (f"{rec.points.gross}  ({rec.points.study_points} hours + {rec.points.exercise_points} exercise + {rec.points.subject_points} subjects)" if rec.points else "")
    penalty = f"−{rec.penalty}" if rec.penalty else ""
    target = f"{fmt_minutes(rec.target_minutes)} target" if rec.target_minutes else ""
    label = day_label(rec.day)
    aria = f"{label}: {status}" + (f", {study}" if study else "")
    return (f'<button type="button" class="day {st}{" fut" if rec.future else ""}{" frozen" if rec.frozen else ""}" data-label="{q(label)}" data-status="{q(status)}" data-study="{q(study)}" '
            f'data-report="{q(REPORT_NAME.get(rec.report_status, ""))}" data-points="{q(points)}" data-penalty="{q(penalty)}" data-target="{q(target)}" aria-pressed="false" aria-label="{q(aria)}">'
            f'{rec.day.day}<small>{q(short)}</small>{wb.ICE if rec.frozen else ""}</button>')


def month_calendars(s):
    out = []
    for y, m in sorted({(d.year, d.month) for d in s.days}):
        first = date(y, m, 1)
        nxt = date(y + (m == 12), m % 12 + 1, 1)
        cells = [f'<div class="wd" aria-hidden="true">{n}</div>' for n in ("S", "M", "T", "W", "T", "F", "S")]
        cells += ['<div class="day out" aria-hidden="true"></div>'] * ((first.weekday() + 1) % 7)
        d = first
        while d < nxt:
            cells.append(day_button(s.days[d]) if d in s.days else '<div class="day out" aria-hidden="true"></div>')
            d += timedelta(days=1)
        out.append(f'<div class="cal-month reveal"><h3>{first:%B %Y}</h3><div class="cal">{"".join(cells)}</div></div>')
    return "".join(out)


def calendar_block(s):
    return (f'<div class="cal-layout">{"<div>" + legend() + month_calendars(s) + "</div>"}'
            '<div class="card panel reveal" id="day-panel" role="region" aria-label="Selected day" aria-live="polite"><h3>Select a day</h3><p class="muted small" style="margin-top:8px">'
            'Tap or click any date to see its status, verified study time and points.</p></div></div>')


def heatmap(ctx, ordered):
    days = sorted(ordered[0].days) if ordered else []
    head = '<tr><th class="nm"><span class="sr-only">Participant</span></th>' + "".join(f"<th>{d.day}</th>" for d in days) + "</tr>"
    body = ""
    for s in ordered:
        cells = "".join(f'<td class="c {s.days[d].status}{" fut" if s.days[d].future else ""}" title="{q(s.name)} · {d.isoformat()}: {q(STATUS_NAME[s.days[d].status])}"></td>' for d in days)
        body += f'<tr><td class="nm">{link(ctx, s)}</td>{cells}</tr>'
    return f'<div class="card heat-wrap reveal"><table class="heat">{head}{body}</table></div>'


def chart_card(title, sub, svg, extra=""):
    return f'<div class="card reveal"><div class="eyebrow">{q(title)}</div><p class="muted small" style="margin:4px 0 14px">{q(sub)}</p>{svg}{extra}</div>'


def today_progress(ctx, s):
    rec = s.days.get(ctx.today)
    if rec is None:
        return '<span class="muted small">Not running today</span>'
    planned = ctx.targets_today.get(s.participant_id)
    ck = ctx.checklists_today.get(s.participant_id)
    if rec.report_status in ("pending", "correction_requested"):
        return f'<span class="small">{status_dot("PENDING")} Report pending</span>'
    if ck is not None:  # the personal checklist: tasks done of tasks set (separate from points and streaks)
        done, total, has_image = ck
        if total:
            pct = round(100 * done / total)
            return f'<small>{done} of {total} tasks · {pct}%</small>{meter(pct)}'
        return '<span class="small">🖼 Target image set</span>' if has_image else '<span class="muted small">No target set</span>'
    if planned:
        pct = min(100, rec.minutes / planned * 100)
        return f'<small>{fmt_minutes(rec.minutes)} of {fmt_minutes(planned)}</small>{meter(pct)}'
    return '<span class="muted small">No target set</span>'


def doctor_state_for(s, today):
    rec = s.days.get(today)
    if rec is None:
        return "welcome"
    if rec.report_status in ("pending", "correction_requested"):
        return "pending"
    if rec.status == "GREEN":
        return "completed"
    if rec.status in ("HEALTH", "HOLIDAY"):
        return "rest"
    if rec.report_status == "approved":
        return "approved"
    return "progress"


# ------------------------------------------------------------------ public pages
def page_home(ctx):
    sess, sm = ctx.session, ctx.summaries
    data = dashboard.dashboard_data(sess, sm, ctx.today)
    ranked = leaderboard.rank(sm, "net")
    total, dayno = data["total_days"], data["day_no"]
    pct = min(100, dayno / total * 100) if total else 0
    start, end = reports.session_range(sess)
    hero = (f'<section class="hero"><div class="reveal"><div class="eyebrow">Session {int(sess["session_number"]):02d} · {q(sess["group_name"])}</div>'
            f'<h1 class="display" style="margin-top:12px">Winter Arc</h1><div class="sub"><span>{q(human_range(sess))}</span></div>'
            f'<div class="progress"><div class="row"><span>Challenge progress</span><span>Day {dayno} of {total}</span></div>{meter(pct)}</div>'
            f'<div class="btn-row"><a class="btn" href="{q(ctx.url("/leaderboard"))}">View leaderboard</a><a class="btn ghost" href="{q(ctx.url("/calendar"))}">Open calendar</a></div></div>'
            f'{doctor("welcome", 132)}</section>')
    stats = stats_row([
        stat_item("Registered participants", count(data["active_participants"])),
        stat_item("Verified study", count(data["verified_minutes"] / 60, 1, "<small>h</small>"), "approved reports only"),
        stat_item("Net points", count(data["net_points"]), f"gross {data['gross_points']} − penalties {data['penalty_total']}"),
        stat_item("Leading streak", count(data["longest_current_streak"], 0, "<small>days</small>"), data["streak_holder"] if data["streak_holder"] != "-" else "no active streak yet"),
        stat_item("Challenge progress", count(pct, 0, "<small>%</small>"), f"day {dayno} of {total}")])
    counts = {}
    for s in ctx.active:
        if ctx.today in s.days:
            st = s.days[ctx.today].status
            counts[st] = counts.get(st, 0) + 1
    state = "welcome" if ctx.today < start else "completed" if ctx.today > end else "progress"
    chips = "".join(f'<span class="chip">{status_dot(k)}{STATUS_NAME[k]} <b class="num">{v}</b></span>' for k, v in sorted(counts.items())) or '<span class="muted">The session is not running today.</span>'
    today_card = (f'<section class="section"><div class="card reveal" style="display:flex;gap:20px;align-items:center;justify-content:space-between;flex-wrap:wrap">'
                  f'<div><div class="eyebrow">Today · {day_label(ctx.today)}</div><h2 class="h2" style="margin:6px 0 14px">How the team is doing</h2><div class="chips">{chips}</div></div>'
                  f'{doctor(state, 84, decorative=True)}</div></section>')
    if ranked:
        rows = "".join(f'<tr class="{"top" if r <= 3 else ""}"><td class="rank"><span class="medal m{r if r <= 3 else 0}">{r}</span></td><td class="name">{name_cell(ctx, s)}</td>'
                       f'<td class="r num" data-l="Net points"><b>{s.net_points}</b> <span class="muted small">pts</span></td><td class="r num" data-l="Hours">{fmt_hours(s.verified_minutes)}</td></tr>' for r, s in ranked[:3])
        board = (f'<section class="section"><div class="head reveal"><h2 class="h2">Leading the board</h2><a class="link-arrow" href="{q(ctx.url("/leaderboard"))}">Full leaderboard</a></div>'
                 f'<div class="card pad-0 reveal"><table class="board"><tbody>{rows}</tbody></table></div></section>')
    else:
        board = f'<section class="section">{empty_state("No participants yet", "Registered participants will appear here as soon as they join the challenge in Telegram.")}</section>'
    explore = "".join(f'<a class="card interactive" href="{q(ctx.url(p))}"><div class="eyebrow">{e}</div><h3 class="h2" style="margin-top:6px">{t}</h3><p class="muted small" style="margin-top:6px">{d}</p></a>'
                      for p, e, t, d in (("/calendar", "Calendar", "Every day at a glance", "Monthly attendance for each participant."),
                                         ("/stats", "Statistics", "The numbers behind the challenge", "Study hours, points and consistency over time."),
                                         ("/participants", "Participants", "Everyone taking part", "Profiles with streaks and verified points.")))
    return ctx.page("Home", hero + stats + today_card + board + f'<section class="section"><div class="grid g3 stagger">{explore}</div></section>', "home")


_ORBITERS = ((wc.owl, wc.fox), (wc.phoenix, wc.owl), (wc.fox, wc.phoenix))  # gold, silver, bronze


def podium_html(ctx, ranked, main):
    """Top three as a podium. DOM order is 1-2-3 (reading order for screen readers); CSS places 2-1-3. Ties keep the shared rank number."""
    cols = ""
    for pos, (r, s) in enumerate(ranked[:3]):
        medal = ("gold", "silver", "bronze")[pos]
        crown = f'<span class="crown" aria-hidden="true">{"♛❖✦"[pos]}</span>'
        orbit = "".join(f'<span class="orb" style="--a:{i * 180 + 90}deg"><span>{art()}</span></span>' for i, art in enumerate(_ORBITERS[pos]))
        motes = "".join(f'<i style="--x:{x}%;--w:{.2 + i * 1.1:.1f}s"></i>' for i, x in enumerate((8, 88, 24, 74)))
        size = 88 if pos == 0 else 68
        href = q(ctx.url("/participant/" + str(s.participant_id)))
        cols += (f'<li class="pod {medal} p{pos}"><div class="pod-who">{crown}<span class="pod-av"><span class="pod-ring" aria-hidden="true"></span>{web_me.avatar_html(ctx.avatars.get(s.participant_id), s.name, size, "avatar")}<span class="orbit" aria-hidden="true">{orbit}</span></span>'
                 f'<a class="pod-name" href="{href}">{q(s.name)}</a></div><span class="pod-val">{q(main(s))}</span>'
                 f'<span class="pod-step" aria-hidden="true"><b>{r}</b></span><span class="motes" aria-hidden="true">{motes}</span></li>')
    return (f'<ol class="podium reveal" aria-label="Top three" data-podium data-winner="{q(ranked[0][1].name)}">{cols}</ol>'
            '<p class="muted small podium-tip" data-podium-tip hidden>Tap the winner to celebrate.</p>') if cols else ""


def doctor_lines_public(ctx, s):
    lines = []
    if s.current_streak >= 2:
        lines.append(f"{s.name.split()[0]} is on a {s.current_streak}-day streak. Keep it alive!")
    if s.verified_minutes:
        lines.append(f"{fmt_hours(s.verified_minutes)} of verified study so far this session.")
    lines.append(f"{s.net_points} net points and counting.")
    lines.append("Small steps every day add up to big results.")
    return lines


def doctor_lines_me(user, view, data, s):
    first = user["display_name"].split()[0]
    lines = []
    if view is not None and view["total"]:
        left = view["total"] - view["done"]
        lines.append(f"All {view['total']} tasks done today. Brilliant, {first}!" if left == 0 else f"{left} task{'s' if left != 1 else ''} left today. You've got this, {first}!")
    if data:
        if data["moved"] > 0:
            lines.append(f"You climbed {data['moved']} place{'s' if data['moved'] != 1 else ''} this week!")
        if data["above"]:
            lines.append(f"Only {data['above']['gap'] + 1} points to pass {data['above']['name'].split()[0]}.")
        elif data["cur_rank"] == 1:
            lines.append("You are on top of the leaderboard. Defend it!")
    if s is not None and s.current_streak >= 2:
        lines.append(f"{s.current_streak}-day streak. Don't break the chain!")
    lines.append("Small steps every day add up to big results.")
    return lines


def talking_doctor(state, size, lines):
    """Dr. Arc as a button: tapping shows the next message (written by the server from real data) with a small hop. Works without JavaScript as a static picture."""
    return (f'<span class="doc-talk" data-say="{q(json.dumps(lines))}"><button type="button" class="doc-btn" aria-label="Dr. Arc says something encouraging. Tap to hear it.">'
            f'{doctor(state, size, True)}</button><span class="doc-say" role="status" aria-live="polite"></span></span>')


def page_leaderboard(ctx, kind, page):
    kind = kind if kind in leaderboard.BOARDS else "net"
    ranked = leaderboard.rank(ctx.summaries, kind)
    size = 25
    pages = max(1, -(-len(ranked) // size))
    page = max(0, min(page, pages - 1))
    tabs = "".join(f'<a href="{q(ctx.url("/leaderboard", kind=k))}"{" aria-current=true" if k == kind else ""}>{q(v[0])}</a>' for k, v in leaderboard.BOARDS.items())
    head = page_head("Leaderboard", leaderboard.BOARDS[kind][1], "Ranked by admin-verified results only.")
    if not ranked:
        return ctx.page("Leaderboard", head + empty_state("The board is empty", "As soon as participants register and have a report approved, they will be ranked here."), "leaderboard")
    main = {"net": lambda s: str(s.net_points), "hours": lambda s: fmt_hours(s.verified_minutes), "streak": lambda s: f"{s.longest_streak} days",
            "days": lambda s: f"{s.success_days} days", "avg": lambda s: f"{fmt_hours(s.avg_minutes)}/day"}[kind]
    rows = ""
    for r, s in ranked[page * size:(page + 1) * size]:
        net_cell = "" if kind == "net" else f'<td class="r num" data-l="Net points">{s.net_points}</td>'
        rows += (f'<tr class="{"top" if r <= 3 else ""}{" top5" if r <= 5 else ""}{" top1" if r == 1 else ""}"><td class="rank"><span class="medal m{r if r <= 3 else 0}">{r}</span></td><td class="name">{name_cell(ctx, s)}</td>'
                 f'<td class="r num" data-l="{q(leaderboard.BOARDS[kind][1])}"><b>{q(main(s))}</b></td><td class="r num" data-l="Hours">{fmt_hours(s.verified_minutes)}</td>'
                 f'{net_cell}<td class="r num" data-l="Streak">{s.current_streak}</td><td class="today-cell" data-l="Today\'s target">{today_progress(ctx, s)}</td></tr>')
    table = ('<div class="card pad-0 reveal board-rest"><table class="board"><thead><tr><th>#</th><th>Participant</th><th class="r">' + q(leaderboard.BOARDS[kind][1]) +
             '</th><th class="r">Hours</th>' + ('' if kind == 'net' else '<th class="r">Net</th>') + '<th class="r">Streak</th><th>Today\'s target</th></tr></thead><tbody>' + rows + '</tbody></table></div>')
    pager = ""
    if pages > 1:
        pager = '<div class="seg" style="margin-top:20px">' + "".join(f'<a href="{q(ctx.url("/leaderboard", kind=kind, page=i))}"{" aria-current=true" if i == page else ""}>{i + 1}</a>' for i in range(pages)) + "</div>"
    note = '<p class="muted small" style="margin-top:16px">Ties are broken by net points, then hours, then longest streak, then name.</p>'
    podium = podium_html(ctx, ranked, main) if page == 0 else ""
    return ctx.page("Leaderboard", f'{head}<div class="seg reveal" style="margin-bottom:20px">{tabs}</div>{podium}{table}{pager}{note}', "leaderboard")


def streak_series(act, days):
    runs = {s.participant_id: 0 for s in act}
    best = []
    for d in days:
        top = 0
        for s in act:
            rec = s.days[d]
            if rec.status in scoring.STREAK_OK:
                runs[s.participant_id] += 1
            elif not (rec.frozen or rec.status == scoring.PENDING or rec.status in scoring.STREAK_NEUTRAL):  # such a day neither counts nor breaks
                runs[s.participant_id] = 0
            top = max(top, runs[s.participant_id])
        best.append(top)
    return best


def elapsed_days(ctx):
    start, end = reports.session_range(ctx.session)
    last = min(end, ctx.today)
    return list(scoring.daterange(start, last)) if last >= start else []


def page_streaks(ctx):
    act = sorted(ctx.active, key=lambda s: (-s.current_streak, -s.longest_streak, -s.net_points, s.name.casefold(), s.participant_id))
    head = page_head("Streaks", "Consistency, day after day", "A streak is a run of consecutive full-green, approved days.", "progress")
    if not act:
        return ctx.page("Streaks", head + empty_state("No streaks yet", "Streaks begin once participants have approved full-green days."), "streaks")
    days = elapsed_days(ctx)
    total = max(1, len(days))
    lead = act[0]
    hero = stats_row([stat_item("Leading streak", count(lead.current_streak, 0, "<small>days</small>"), lead.name if lead.current_streak else "no active streak yet"),
                      stat_item("Longest streak so far", count(max(s.longest_streak for s in act), 0, "<small>days</small>")),
                      stat_item("Participants on a streak", count(sum(1 for s in act if s.current_streak > 0)))])
    rows = "".join(f'<tr><td class="rank"><span class="medal m{i if i <= 3 else 0}">{i}</span></td><td class="name">{name_cell(ctx, s)}</td>'
                   f'<td class="r num" data-l="Current"><b>{s.current_streak}</b></td><td data-l="Progress" style="min-width:140px">{meter(s.current_streak / total * 100)}</td>'
                   f'<td class="r num" data-l="Longest">{s.longest_streak}</td><td class="r num" data-l="Full-green days">{s.success_days}</td></tr>' for i, s in enumerate(act, 1))
    table = ('<div class="card pad-0 reveal" style="margin-top:28px"><table class="board"><thead><tr><th>#</th><th>Participant</th><th class="r">Current</th><th><span class="sr-only">Progress</span></th>'
             '<th class="r">Longest</th><th class="r">Green days</th></tr></thead><tbody>' + rows + '</tbody></table></div>')
    best = streak_series(act, days)
    hist = chart_card("Streak history", "The longest active streak on each day.", charts.line_chart(
        best, [str(d.day) for d in days], [f"{day_label(d)}: best streak {v} day{'s' if v != 1 else ''}" for d, v in zip(days, best)],
        "Line chart of the longest active streak per day", fmt=lambda v: f"{v:.0f}")) if days else ""
    return ctx.page("Streaks", head + hero + table + f'<section class="section">{hist}</section>', "streaks")


def page_stats(ctx):
    sess, act = ctx.session, ctx.active
    data = dashboard.dashboard_data(sess, ctx.summaries, ctx.today)
    head = page_head("Statistics", "The challenge in numbers", "Calculated live from admin-approved records.", "progress")
    days = elapsed_days(ctx)
    if not act or not days:
        return ctx.page("Statistics", head + empty_state("Nothing to chart yet", "Charts appear once the challenge has started and participants have approved reports.", "empty"), "stats")
    total_days = data["total_days"]
    pct = min(100, data["day_no"] / total_days * 100) if total_days else 0
    cells = len(act) * len(days)
    status_counts = {k: 0 for k in STATUS_NAME}
    for s in act:
        for d in days:
            status_counts[s.days[d].status] += 1
    working = cells - status_counts["HOLIDAY"]  # holidays are neutral: left out of both percentages
    consistency = status_counts["GREEN"] / working * 100 if working else 0
    off_reports = sum(1 for s in act for d in days if s.days[d].status == "HOLIDAY" and s.days[d].report_status == "approved")
    completion = (data["approved_reports"] - off_reports) / working * 100 if working else 0
    top = stats_row([
        stat_item("Participants", count(data["active_participants"])), stat_item("Verified study", count(data["verified_minutes"] / 60, 1, "<small>h</small>")),
        stat_item("Net points", count(data["net_points"]), f"gross {data['gross_points']} − penalties {data['penalty_total']}"),
        stat_item("Full-green days", count(data["success_days"]), f"{data['partial_days']} partial"), stat_item("Pending reports", count(data["pending_reports"]))])
    daily = [sum(s.days[d].minutes for s in act) / 60 for d in days]
    c_daily = chart_card("Daily study hours", "Total verified hours across all participants.", charts.bar_chart(
        daily, [str(d.day) for d in days], [f"{day_label(d)}: {v:.1f} h" for d, v in zip(days, daily)], "Bar chart of verified study hours per day", fmt=lambda v: f"{v:g}"))
    start = days[0]
    weeks = {}
    for d, v in zip(days, daily):
        w = (d - start).days // 7
        tot, n = weeks.get(w, (0, 0))
        weeks[w] = (tot + v, n + 1)
    wk = sorted(weeks)
    wvals = [weeks[w][0] for w in wk]
    c_week = chart_card("Weekly performance", "Verified hours per week of the challenge.", charts.bar_chart(
        wvals, [f"W{w + 1}" for w in wk], [f"Week {w + 1}: {weeks[w][0]:.1f} h · {weeks[w][0] / max(1, weeks[w][1] * len(act)):.1f} h per participant per day" for w in wk],
        "Bar chart of verified study hours per week", fmt=lambda v: f"{v:g}", every=1))
    cum, running = [], 0
    for d in days:
        running += sum((s.days[d].points.gross if s.days[d].points else 0) - s.days[d].penalty for s in act)
        cum.append(running)
    c_points = chart_card("Verified points over time", "Cumulative net points of all participants.", charts.line_chart(
        cum, [str(d.day) for d in days], [f"{day_label(d)}: {v} net points" for d, v in zip(days, cum)], "Line chart of cumulative net points", fmt=lambda v: f"{v:.0f}"))
    best = streak_series(act, days)
    c_streak = chart_card("Streak history", "Longest active streak on each day.", charts.line_chart(
        best, [str(d.day) for d in days], [f"{day_label(d)}: best streak {v}" for d, v in zip(days, best)], "Line chart of the longest active streak per day", fmt=lambda v: f"{v:.0f}"))
    colors = ["GREEN", "HALF", "RED", "PENDING", "HEALTH", "HOLIDAY", "EMPTY"]
    stack = "".join(f'<i class="dot {k}" style="--f:{status_counts[k]};border-radius:0;box-shadow:none;height:100%;width:auto" title="{STATUS_NAME[k]}: {status_counts[k]}"></i>' for k in colors if status_counts[k])
    legend_ = '<div class="legend" style="margin:14px 0 0">' + "".join(f'<span>{status_dot(k)}{STATUS_NAME[k]} <b class="num">{status_counts[k]}</b></span>' for k in colors) + "</div>"
    c_att = (f'<div class="card reveal"><div class="eyebrow">Attendance consistency</div><div class="bignum">{count(consistency, 0, "<small>%</small>")}</div>'
             f'<div class="stack" role="img" aria-label="Share of participant-days by status">{stack}</div>{legend_}'
             f'<p class="muted small" style="margin-top:12px">Share of participant-days that were full green. Report completion: {completion:.0f}% of participant-days have an approved report.</p></div>')
    prog = (f'<div class="card reveal"><div class="eyebrow">Overall challenge progress</div><div class="bignum">{count(pct, 0, "<small>%</small>")}</div>'
            f'{meter(pct)}<p class="muted small" style="margin-top:10px">Day {data["day_no"]} of {total_days} · {q(human_range(sess))}</p></div>')
    totals = stats_row([stat_item("Physics questions", count(sum(s.physics_total for s in act))), stat_item("Chemistry questions", count(sum(s.chemistry_total for s in act))),
                        stat_item("Biology questions", count(sum(s.biology_total for s in act))), stat_item("Exercise sessions", count(sum(s.exercise_total for s in act)))])
    rows = "".join(f'<tr><td class="rank"><span class="medal m{i if i <= 3 else 0}">{i}</span></td><td class="name">{name_cell(ctx, s)}</td><td class="r num" data-l="Net points"><b>{s.net_points}</b> <span class="muted small">pts</span></td><td class="r num" data-l="Hours">{fmt_hours(s.verified_minutes)}</td></tr>'
                   for i, s in enumerate(data["top5"], 1))
    top5 = f'<div class="card pad-0 reveal"><table class="board"><tbody>{rows}</tbody></table></div>'
    body = (head + top + f'<section class="section"><div class="grid g2">{prog}{c_att}</div></section><section class="section"><div class="grid g2">{c_daily}{c_week}</div></section>'
            f'<section class="section"><div class="grid g2">{c_points}{c_streak}</div></section><section class="section"><div class="head"><h2 class="h2">Questions &amp; exercise</h2></div>{totals}</section>'
            f'<section class="section"><div class="head"><h2 class="h2">Top five</h2></div>{top5}</section>')
    return ctx.page("Statistics", body, "stats")


def page_calendar(ctx, pid):
    ordered = [s for _, s in leaderboard.rank(ctx.summaries, "net")]
    head = page_head("Calendar", "Study calendar", "Every day, every participant. Select a date for details.", "progress")
    if not ordered:
        return ctx.page("Calendar", head + empty_state("No participants yet", "The calendar fills in once participants join and submit reports."), "calendar")
    opts = "".join(f'<option value="{s.participant_id}"{" selected" if s.participant_id == pid else ""}>{q(s.name)}</option>' for s in ordered)
    sess = f'<input type="hidden" name="s" value="{ctx.session["id"]}">' if ctx.session["id"] != ctx.default["id"] else ""
    form = (f'<form class="form-row reveal" method="get" action="/calendar" data-noload>{sess}<label class="sr-only" for="pick">Participant</label>'
            f'<select id="pick" name="p" data-autosubmit><option value="">Whole team</option>{opts}</select><button class="btn ghost" type="submit">Show</button></form>')
    chosen = next((s for s in ctx.summaries if s.participant_id == pid), None)
    body = head + form
    if chosen:
        body += (f'<section class="section"><div class="head"><h2 class="h2">{link(ctx, chosen)}</h2><span class="muted num">Net {chosen.net_points} · streak {chosen.current_streak}</span></div>{calendar_block(chosen)}</section>')
    body += f'<section class="section"><div class="head"><h2 class="h2">Team overview</h2></div>{legend()}{heatmap(ctx, ordered)}</section>'
    return ctx.page("Calendar", body, "calendar")


def page_participants(ctx):
    people = sorted(ctx.active, key=lambda s: (s.name.casefold(), s.participant_id))
    head = page_head("Participants", "Everyone taking part", f"{len(people)} registered" if people else "")
    if not people:
        return ctx.page("Participants", head + empty_state("No one has joined yet", "Participants appear here after registering with the Telegram bot."), "participants")
    cards = ""
    for s in people:
        rec = s.days.get(ctx.today)
        st = rec.status if rec else "EMPTY"
        cards += (f'<a class="card interactive" href="{q(ctx.url("/participant/" + str(s.participant_id)))}"><div class="person"><div class="initials">{q(initials(s.name))}</div>'
                  f'<div class="meta"><b>{q(s.name)}</b><span class="muted small">{"School-going" if s.school_type == "school" else "Dummy-school"}</span></div></div>'
                  f'<div class="chips" style="margin-top:16px"><span class="chip">Net <b class="num">{s.net_points}</b></span><span class="chip">Streak <b class="num">{s.current_streak}</b></span>'
                  f'<span class="chip" title="Today">{status_dot(st)}{STATUS_NAME[st]}</span></div></a>')
    return ctx.page("Participants", f'{head}<div class="grid g3 stagger">{cards}</div>', "participants")


def page_gallery(ctx, viewer_id=None):
    g = gallery.overview(ctx.conn, ctx.session, ctx.today)
    lock = getattr(ctx.conn, "tx_lock", None)
    with (lock if lock is not None else contextlib.nullcontext()):
        titles = gallery.titles(ctx.conn, ctx.today, viewer_id, {ctx.session["id"]: ctx.summaries})
    lifetime_titles = "".join(
        f'<section class="section {cls}"><div class="head"><h2 class="h2">{label}</h2></div><p class="muted small">Lifetime · permanent titles, no points · '
        f'{sum(1 for i in titles[key] if i["holders"])} of {len(titles[key])} unlocked by someone</p>{module.gallery(titles[key])}</section>'
        for key, cls, label, module in (("hours", "hr", "Study-hour titles", web_hours), ("streaks", "sa", "Streak titles", web_streaks)))
    t = g["totals"]
    stats = stats_row([stat_item("Badges awarded", count(t["badges"]), "permanent, across all sessions"), stat_item("Milestones unlocked", count(t["milestones"]), "bonus-point and lifetime"),
                       stat_item("Achievers", count(t["achievers"]), f"of {t['members']} active in this session")])
    items = []
    for r in g["recent"]:
        pts = f' <span class="chip">+{r["points"]} pts</span>' if r["points"] else ""
        who = web_me.avatar_html(ctx.avatars.get(r["pid"]), r["name"], 36, "avatar")
        href = q(ctx.url("/participant/" + str(r["pid"])))
        items.append(f'<li><span class="nm">{who}<span><a href="{href}">{q(r["name"])}</a> unlocked <b>{q(r["title"])}</b>{pts}'
                     f'<span class="muted small"> · {_fmt_date(r["unlocked_on"], True)}</span></span></span></li>')
    recent = "".join(items)
    recent = (f'<section class="section"><div class="head"><h2 class="h2">Recent unlocks</h2></div><ul class="feed card reveal">{recent}</ul></section>'
              if recent else f'<section class="section">{empty_state("No unlocks yet", "Milestones appear here the moment someone reaches them.")}</section>')
    rar = ""
    for scope, label in (("session", "This session (bonus points)"), ("lifetime", "Lifetime (permanent badges)")):
        tiles = "".join(f'<div class="ms{" on" if r["held"] else " locked"}"><b>{q(r["title"])}</b><div class="small">{"+" + str(r["points"]) + " pts · " if r["points"] else "badge · "}'
                        f'held by {r["held"]} of {r["of"]}</div>{meter(r["pct"])}</div>' for r in g["rarity"] if r["scope"] == scope)
        if tiles:
            rar += f'<h3 class="h3 muted-h">{label}</h3><div class="ms-grid reveal" data-filterable>{tiles}</div>'
    rarity = f'<section class="section"><div class="head"><h2 class="h2">How rare is each milestone?</h2></div>{rar}</section>' if rar else ""
    hall = ""
    for grp in g["hall"]:
        chips = "".join(f'<a class="holder" href="{q(ctx.url("/participant/" + str(h["pid"])))}" title="{q(h["detail"])}">{web_me.avatar_html(ctx.avatars.get(h["pid"]), h["name"], 28, "avatar sm")}'
                        f'<span>{q(h["name"])}<small> · S{int(h["session"]):02d}</small></span></a>' for h in grp["holders"])
        hall += f'<div class="card hall-row reveal"><div class="hall-head">{wb.badge_icon(grp["key"], 26)}<b>{q(grp["label"])}</b><span class="muted small">{len(grp["holders"])} awarded</span></div><div class="holders">{chips}</div></div>'
    hall = (f'<section class="section"><div class="head"><h2 class="h2">Hall of badges</h2></div>{hall}</section>' if hall else
            f'<section class="section"><div class="head"><h2 class="h2">Hall of badges</h2></div>{empty_state("No badges yet", "Badges are awarded permanently when a session is finalised.")}</section>')
    head = '<div class="page-head reveal"><div><div class="eyebrow">Hall of fame</div><h1 class="h1" style="margin-top:4px">Achievement gallery</h1></div></div>'
    return ctx.page("Achievement gallery", head + stats + recent + lifetime_titles + rarity + hall, "gallery")


def page_participant(ctx, pid):
    s = next((x for x in ctx.summaries if x.participant_id == pid), None)
    if s is None:
        return None
    days = elapsed_days(ctx)
    state = doctor_state_for(s, ctx.today)
    hero = (f'<div class="page-head reveal"><div class="person">{web_me.avatar_html(ctx.avatars.get(s.participant_id), s.name, 72)}<div class="meta">'
            f'<div class="eyebrow">{"School-going" if s.school_type == "school" else "Dummy-school"}{"" if s.active else " · inactive"}</div><h1 class="h1" style="margin-top:4px">{q(s.name)}</h1></div></div>{talking_doctor(state, 96, doctor_lines_public(ctx, s))}</div>')
    stats = stats_row([stat_item("Net points", count(s.net_points), f"gross {s.gross_points} + milestones {s.bonus_points}" + (f" {s.adjustment_total:+d} admin" if s.adjustment_total else "") + f" − penalties {s.penalty_total}"),
                       stat_item("Verified study", count(s.verified_minutes / 60, 1, "<small>h</small>"), f"avg {fmt_hours(s.avg_minutes)} per day"),
                       stat_item("Current streak", count(s.current_streak, 0, "<small>days</small>"), f"longest {s.longest_streak}"),
                       stat_item("Full-green days", count(s.success_days), f"{s.partial_days} partial · {s.unsuccessful_days} failed"),
                       stat_item("Reports", count(s.approved_reports), f"{s.pending_reports} pending · {s.missing_reports} missing")])
    extra = ""
    if days:
        hrs = [s.days[d].minutes / 60 for d in days]
        cum, run = [], 0
        for d in days:
            run += (s.days[d].points.gross if s.days[d].points else 0) - s.days[d].penalty
            cum.append(run)
        extra = (f'<section class="section"><div class="grid g2">'
                 + chart_card("Daily study hours", "Verified hours per day.", charts.bar_chart(hrs, [str(d.day) for d in days], [f"{day_label(d)}: {v:.1f} h" for d, v in zip(days, hrs)],
                                                                                              f"Bar chart of {s.name}'s verified study hours per day", fmt=lambda v: f"{v:g}"))
                 + chart_card("Net points over time", "Cumulative verified points.", charts.line_chart(cum, [str(d.day) for d in days], [f"{day_label(d)}: {v} net points" for d, v in zip(days, cum)],
                                                                                                         f"Line chart of {s.name}'s cumulative net points", fmt=lambda v: f"{v:.0f}", vmin=min(0, min(cum))))
                 + "</div></section>")
    subj = (f'<section class="section"><div class="head"><h2 class="h2">Questions &amp; exercise</h2></div>' + stats_row([
        stat_item("Physics", count(s.physics_total), f"{s.physics_days} days at 15+"), stat_item("Chemistry", count(s.chemistry_total), f"{s.chemistry_days} days at 15+"),
        stat_item("Biology", count(s.biology_total), f"{s.biology_days} days at 15+"), stat_item("Exercise", count(s.exercise_total), f"on {s.exercise_days} days")]) + "</section>")
    rows = ""
    for d, r in sorted(s.days.items(), reverse=True):
        if r.points is not None or r.penalty:
            p = r.points
            rows += (f'<tr><td>{day_label(d)}</td><td>{status_dot(r.status)} {STATUS_NAME[r.status]}</td><td class="r num">{fmt_minutes(p.raw_minutes) if p else "–"}</td>'
                     f'<td class="r num">{p.study_points if p else "–"}</td><td class="r num">{p.exercise_points if p else "–"}</td><td class="r num">{p.subject_points if p else "–"}</td>'
                     f'<td class="r num"><b>{p.gross if p else 0}</b></td><td class="r num">{"−" + str(r.penalty) if r.penalty else "0"}</td></tr>')
    table = (('<div class="card pad-0 scroll-x reveal"><table class="tbl"><thead><tr><th>Date</th><th>Status</th><th class="r">Study</th><th class="r">Hours</th><th class="r">Exercise</th><th class="r">Subjects</th>'
              '<th class="r">Gross</th><th class="r">Penalty</th></tr></thead><tbody>' + rows + "</tbody></table></div>") if rows else empty_state("No approved days yet", "Points appear here once an admin approves a report."))
    body = (hero + stats + targets_section(ctx, s) + achievements_section(ctx, s) + performance_section(ctx, pid) + rank_timeline(ctx, pid) + extra + f'<section class="section"><div class="head"><h2 class="h2">Calendar</h2></div>{calendar_block(s)}</section>' + subj
            + f'<section class="section"><div class="head"><h2 class="h2">Daily points</h2></div>{table}</section>')
    return ctx.page(s.name, body, "participants")


def creator_stats(conn):
    """Real numbers from the database (never typed in): the 'by the numbers' strip on the Creator page."""
    r = conn.execute(
        "SELECT (SELECT COUNT(*) FROM sessions) AS sessions, (SELECT COUNT(DISTINCT participant_id) FROM session_members) AS people, "
        "(SELECT COUNT(*) FROM daily_reports WHERE status='approved') AS reports, "
        "(SELECT COALESCE(SUM(independent_minutes + school_minutes), 0) FROM daily_reports WHERE status='approved') AS minutes, "
        "(SELECT COUNT(*) FROM milestone_awards WHERE scope='session') AS milestones, (SELECT COUNT(*) FROM badges) AS badges").fetchone()
    return {k: r[k] for k in r.keys()}


_ICON = lambda p: ('<svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" '
                   f'stroke-linejoin="round" aria-hidden="true" focusable="false">{p}</svg>')
PILLAR_ICONS = {
    "Discipline": _ICON('<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="4.5"/><circle cx="12" cy="12" r="1" fill="currentColor"/>'),
    "Consistency": _ICON('<rect x="3.5" y="5" width="17" height="15" rx="3"/><path d="M3.5 10h17M8 3v4M16 3v4M8.5 15l2.3 2.3L15.5 13"/>'),
    "Focused study": _ICON('<path d="M3 6.5C6 5 9 5 12 7c3-2 6-2 9-.5v12c-3-1.5-6-1.5-9 .5-3-2-6-2-9-.5z"/><path d="M12 7v12"/>'),
    "Personal growth": _ICON('<path d="M4 18l6-6 4 4 6-8"/><path d="M15 8h5v5"/>'),
}


def page_about(ctx):
    c = config.CREATOR
    stats = creator_stats(ctx.conn)
    url = ctx.url
    tg_url = q(config.creator_telegram_url())
    pillars = "".join(f'<div class="cr-pillar reveal" style="--i:{i}">{PILLAR_ICONS[a]}<b>{a}</b><small>{b}</small></div>' for i, (a, b) in enumerate((
        ("Discipline", "show up on purpose"), ("Consistency", "day after day"), ("Focused study", "deep, undistracted work"), ("Personal growth", "a little better each day"))))
    chips = lambda items: '<div class="cr-links">' + "".join(items) + "</div>"
    link = lambda path, label: f'<a href="{q(url(path))}">{label}</a>'
    cards = (
        f'<div class="cr-card reveal"><div class="eyebrow">Telegram</div><h3>The bot</h3><p>Register, set a checklist of daily targets, submit your report and get reminders. '
        f'An admin reviews every report before it counts.</p>{chips(f'<span class="cmd">{t}</span>' for t in ("/target", "/report", "/achievements"))}</div>'
        f'<div class="cr-card reveal" style="--i:1"><div class="eyebrow">Web</div><h3>The website</h3><p>A live leaderboard, an attendance calendar, streaks, statistics and a profile for every participant.</p>'
        f'{chips([link("/leaderboard", "Leaderboard"), link("/calendar", "Calendar"), link("/streaks", "Streaks"), link("/stats", "Statistics")])}</div>'
        f'<div class="cr-card reveal" style="--i:2"><div class="eyebrow">History</div><h3>Sessions &amp; archive</h3><p>Each challenge runs as its own session. Finished sessions stay in the archive with their final standings and badges.</p>'
        f'{chips([link("/sessions", "Session archive")])}</div>'
        f'<div class="cr-card reveal" style="--i:3"><div class="eyebrow">Recognition</div><h3>Ranks &amp; badges</h3><p>Ranks from Initiate to Transcendent, milestones for study hours and streaks, Streak Freezes, '
        f'and badges that stay beside your name for good.</p>{chips([link("/ranks", "The rank ladder")])}</div>')
    numbers = stats_row([stat_item("Sessions", count(stats["sessions"])), stat_item("Participants", count(stats["people"])),
                         stat_item("Approved reports", count(stats["reports"])), stat_item("Verified study", count(stats["minutes"] / 60, 0, "<small>h</small>")),
                         stat_item("Milestones", count(stats["milestones"]), f"{stats['badges']} badges earned")])
    float_ = lambda cls, name, art: f'<div class="cr-float {cls}" data-char="{name}" aria-hidden="true"><div>{art}</div></div>'
    body = (
        wc.character_defs() +
        '<div class="cr" data-cr><canvas class="cr-fx" aria-hidden="true"></canvas>'
        '<div class="cr-gate" data-cr-gate role="dialog" aria-modal="true" aria-label="Creator page introduction"><div class="cr-gate-in">'
        '<div class="cr-sigil" aria-hidden="true"><i class="r2"></i><i class="r1"></i><i class="core"></i></div>'
        f'<div class="eyebrow">{q(c["project"])}</div><h2 class="cr-gate-title">The Creator</h2>'
        '<button type="button" class="cr-enter" data-cr-enter>Awaken the Phoenix</button>'
        '<button type="button" class="cr-skip" data-cr-skip>Skip the introduction</button></div></div>'
        f'<div class="phx-fly" data-phx-fly aria-hidden="true">{wc.phoenix("flying")}</div>'
        '<div class="cr-content">'
        '<section class="cr-hero"><div class="cr-perch" data-cr-perch><div class="cr-perched" aria-hidden="true">' + wc.phoenix("perched") + '</div></div>'
        '<div class="eyebrow">About the Creator</div>'
        f'<h1 class="name" id="creator-name" tabindex="-1">{q(c["name"])}</h1>'
        f'<a class="handle" href="{tg_url}" target="_blank" rel="noopener" aria-label="Open @{q(c["telegram_username"])} on Telegram">@{q(c["telegram_username"])}</a>'
        f'<p class="cr-lead">{q(c["project"])} is a study challenge built on a simple belief: lasting progress comes from showing up every day, not from rare bursts of effort.</p>'
        '<i class="cr-cue" aria-hidden="true"></i></section>'
        '<section class="cr-sec"><div class="cr-belief reveal">'
        '<p>Each day, participants set a target, study with focus and report honestly. An admin reviews every report before it counts, so every number on this site is earned rather than claimed.</p></div>'
        f'<div class="cr-pillars">{pillars}</div>{float_("f-owl", "owl", wc.owl())}</section>'
        f'<section class="cr-sec"><div class="head reveal"><div class="eyebrow">The project</div><h2 class="h2">What {q(c["project"])} is made of</h2></div>'
        f'<div class="cr-cards">{cards}</div>{float_("f-fox", "fox", wc.fox())}</section>'
        f'<section class="cr-sec"><div class="head reveal"><div class="eyebrow">So far</div><h2 class="h2">By the numbers</h2></div>{numbers}'
        '<p class="muted small reveal" style="margin-top:14px">Live figures from this site: only admin-verified records are counted.</p>'
        f'{float_("f-phx", "phoenix", wc.phoenix("perched"))}</section>'
        '<section class="cr-sec"><div class="cr-contact reveal">' + doctor("welcome", 104) +
        f'<p>Questions, feedback or ideas? Message <a class="accent" href="{tg_url}" target="_blank" rel="noopener">@{q(c["telegram_username"])}</a> on Telegram.</p>'
        '<button type="button" class="btn ghost cr-replay" data-cr-replay>Replay the Phoenix</button></div></section>'
        '</div></div>')
    return ctx.page("About the Creator", body, "about",
                    head_extra='<link rel="stylesheet" href="/static/creator.css?v=' + asset_version() + '">',
                    foot_extra='<script src="/static/creator.js?v=' + asset_version() + '" defer></script>')


def page_settings(ctx):
    def seg(key, options):
        return f'<div class="seg" data-setting="{key}">' + "".join(f'<button type="button" data-value="{v}" aria-pressed="false">{t}</button>' for v, t in options) + "</div>"
    gallery = "".join(f'<figure>{doctor(k, 84)}<figcaption>{k}</figcaption></figure>' for k in DOCTOR_STATES)
    body = (page_head("Settings", "Make it yours", "Preferences are saved in this browser only.")
            + '<h2 class="h2">Theme</h2><div class="skins" role="group" aria-label="Theme">'
            + "".join(f'<button type="button" class="skin" data-skin="{k}" data-pick-skin="{k}" aria-pressed="false"><b>{n}</b><span aria-hidden="true"><i></i></span><small></small></button>'
                      for k, n in (("arcane", "Arcane Night"), ("ivory", "Royal Ivory"), ("frost", "Cyber Frost"), ("emerald", "Emerald Discipline")))
            + '</div>'
            + '<div class="card reveal"><div class="setting"><div><b>Opening scene</b><div class="muted">The Study Sanctuary desk-lamp introduction.</div></div>' + seg("intro", [("first", "First visit"), ("always", "Every visit"), ("never", "Never")]) + "</div>"
            '<div class="setting"><div><b>Animations</b><div class="muted">Reduce motion across the site.</div></div>' + seg("motion", [("system", "Follow device"), ("reduce", "Reduce")]) + "</div>"
            '<div class="setting"><div><b>Characters</b><div class="muted">Floating companions around the site.</div></div>' + seg("companions", [("on", "Show"), ("off", "Hide")]) + "</div>"
            '<div class="setting"><div><b>Replay the introduction</b><div class="muted">Watch the desk-lamp scene again.</div></div><button type="button" class="btn ghost" id="replay-intro">Replay intro</button></div></div>'
            f'<section class="section"><div class="head"><h2 class="h2">Meet Dr. Arc</h2></div><p class="muted" style="margin-bottom:16px">The study assistant shows where things stand. It never gives medical advice.</p><div class="gallery reveal">{gallery}</div></section>')
    return ctx.page("Settings", body, "settings")


# ------------------------------------------------------------------ achievements (Phase 2)
def _fmt_date(iso, with_year=False):
    d = date.fromisoformat(iso)
    return f"{d.day} {d:%b %Y}" if with_year else f"{d.day} {d:%b}"


# ------------------------------------------------------------------ daily target checklists (Phase 2.5)
_CHECK = ('<svg class="ck-ico" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" '
          'stroke-linejoin="round" aria-hidden="true" focusable="false"><circle cx="12" cy="12" r="9"/><path d="M8 12.5l2.7 2.7L16 9.5"/></svg>')
_OPEN = ('<svg class="ck-ico" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true" focusable="false">'
         '<circle cx="12" cy="12" r="9"/></svg>')


def _ring(pct, size=64):
    return (f'<svg class="ring" viewBox="0 0 36 36" width="{size}" height="{size}" role="img" aria-label="{pct} percent complete">'
            f'<circle class="ring-bg" cx="18" cy="18" r="15.9155" pathLength="100"/>'
            f'<circle class="ring-fg" cx="18" cy="18" r="15.9155" pathLength="100" stroke-dasharray="{pct} 100"/>'
            f'<text x="18" y="21.2" text-anchor="middle" class="ring-t">{pct}%</text></svg>')


def _image_link(view):
    m = view["media"]
    if m is None or not m["data"]:
        return ""
    return (f'<a class="ck-img" href="/media/{q(m["token"])}.jpg" target="_blank" rel="noopener"><img src="/media/{q(m["token"])}.jpg" loading="lazy" '
            f'width="{int(m["width"])}" height="{int(m["height"])}" alt="Target image"></a>')


def checklist_card(view, title, interactive=True):
    """One day's checklist: progress ring, filter chips, tasks, optional image. Works without JavaScript (the chips are an enhancement)."""
    items = "".join(
        f'<li class="ck {"done" if i["done"] else "todo"}" data-state="{"done" if i["done"] else "todo"}">{_CHECK if i["done"] else _OPEN}<span>{q(i["text"])}</span></li>'
        for i in view["items"])
    done, total = view["done"], view["total"]
    chips = (f'<div class="ck-filter" role="group" aria-label="Filter tasks" hidden><button type="button" class="on" data-f="all">All {total}</button>'
             f'<button type="button" data-f="todo">Pending {total - done}</button><button type="button" data-f="done">Done {done}</button></div>') if interactive and total else ""
    late = '<span class="chip">Set after the deadline</span>' if view["late"] else ""
    body = (f'<ul class="ck-list">{items}</ul>' if total else '<p class="muted small">Picture only: no tasks were listed.</p>')
    return (f'<div class="card ck-card reveal" data-ck><div class="ck-head">{_ring(view["pct"])}<div class="grow"><div class="eyebrow">{q(title)}</div>'
            f'<h3 class="h2" style="margin:2px 0 4px">{done} of {total} tasks done</h3><div class="muted small">{total - done} pending {late}</div></div></div>'
            f'{chips}{body}{_image_link(view)}</div>')


def targets_section(ctx, s):
    """Today's (and tomorrow's) checklist + the history of earlier days, including old-style planned targets. Read-only: ticking happens in Telegram."""
    conn, sid, pid = ctx.conn, ctx.session["id"], s.participant_id
    cards = ""
    for d in targets.open_dates(ctx.session, datetime.combine(ctx.today, datetime.min.time(), tzinfo=config.TZ)):
        v = targets.get_view(conn, pid, sid, d)
        if v is not None:
            cards += checklist_card(v, "Today" if d == ctx.today else "Tomorrow", interactive=True)
    if not cards:
        cards = ('<div class="card soft reveal"><b>No targets set for today yet.</b><div class="muted small">Participants create their checklist in the bot with /target '
                 'and tick tasks off with /mytargets.</div></div>')
    past = [h for h in targets.history(conn, pid, sid, limit=40) if h["date"] < ctx.today][:14]
    hist = ""
    for h in past:
        v, old = h["checklist"], h["legacy"]
        if v is not None:
            tail = f"{v['done']}/{v['total']} · {v['pct']}%" if v["total"] else "picture only"
            hist += (f'<details class="card ck-hist"><summary><span>{h["date"].day} {h["date"]:%b}, {h["date"]:%a}</span><span class="muted">{q(tail)}</span></summary>'
                     f'{checklist_card(v, h["date"].strftime("%A"), interactive=False)}</details>')
        elif old is not None:
            bits = [f"study {fmt_minutes(old['planned_minutes'])}"] + [f"{lbl} {old[k]}" for lbl, k in (("Physics", "planned_physics"), ("Chemistry", "planned_chemistry"), ("Biology", "planned_biology")) if old.get(k)]
            hist += (f'<details class="card ck-hist"><summary><span>{h["date"].day} {h["date"]:%b}, {h["date"]:%a}</span><span class="muted">earlier plan</span></summary>'
                     f'<p class="muted small" style="padding:0 16px 14px">{q(" · ".join(bits))}</p></details>')
    hist = f'<h3 class="h3 muted-h" style="margin-top:22px">Earlier days</h3><div class="ck-histlist">{hist}</div>' if hist else ""
    return f'<section class="section"><div class="head"><h2 class="h2">Daily targets</h2></div><div class="ck-grid">{cards}</div>{hist}</section>'


def achievements_section(ctx, s):
    """Rank + progress, Streak Freezes, milestones (unlocked and locked) and permanent badges for one participant."""
    conn, sid = ctx.conn, ctx.session["id"]
    prog = achievements.rank_progress(ctx.ranks, s.net_points)
    cur, nxt = prog["current"], prog["next"]
    col = wb.color_of(cur["color"])
    pct = 100 if nxt is None else 100 * (s.net_points - cur["min_points"]) / max(1, nxt["min_points"] - cur["min_points"])
    nxt_line = (f'{prog["needed"]} more point{"s" if prog["needed"] != 1 else ""} to <b>{q(nxt["name"])}</b> ({nxt["min_points"]})' if nxt else "You have reached the summit. Every rank is complete." if cur["key"] == "transcendent" else "The highest rank")
    rank_card = (f'<div class="card ach-rank reveal" style="--rk:{q(col)}" data-rankup="{s.participant_id}:{sid}" data-tier="{wb.tier(cur["key"])}" data-name="{q(cur["name"])}">{wb.emblem(cur["key"], col, 88)}<div class="grow">'
                 f'<div class="eyebrow">Rank this session · {prog["index"]} of {prog["total"]}</div><h3 class="h2" style="margin-top:4px">{q(cur["name"])}</h3>'
                 f'<p class="muted small" style="margin:6px 0 12px">{q(cur["description"])}</p><dl class="rk-stats"><div><dt>Points</dt><dd>{s.net_points}</dd></div><div><dt>Next rank</dt><dd>{q(nxt["name"]) if nxt else "Complete"}</dd></div>'
                 f'<div><dt>Points needed</dt><dd>{prog["needed"]}</dd></div><div><dt>Progress</dt><dd>{int(max(0, min(100, pct)))}%</dd></div></dl>'
                 f'<div class="rk-bar{"" if nxt else " done"}" role="progressbar" aria-label="Progress to next rank" aria-valuemin="0" aria-valuemax="100" aria-valuenow="{int(max(0, min(100, pct)))}">'
                 f'<i style="width:{max(0, min(100, pct)):.1f}%"></i></div><div class="muted small" style="margin-top:8px">{nxt_line}</div></div></div>')
    every = db.get_setting(conn, "freeze_every", "7")
    protected = "".join(f'<li>{_fmt_date(d.isoformat())}</li>' for d in s.freezes_used)
    freeze_card = (f'<div class="card ach-freeze reveal"><div class="eyebrow">{wb.ICE} Streak Freezes</div>'
                   f'<h3 class="h2" style="margin-top:4px">{s.freeze_stock} available</h3>'
                   f'<p class="muted small" style="margin:6px 0">{len(s.freezes_earned)} earned · {len(s.freezes_used)} used. '
                   + (f'One is earned for every {q(every)} eligible days in a row; ' if every != "0" else "")
                   + 'a freeze saves the streak for one missed day. It never turns the day green and never removes its penalty, and it cannot cover two days in a row.</p>'
                   + (f'<div class="muted small">Protected days</div><ul class="plain-list">{protected}</ul>' if protected else "") + "</div>")
    awards = {(a["milestone_key"], a["session_id"]): a for a in achievements.awards_for(conn, s.participant_id, sid)}
    tiles = {"session": "", "lifetime": ""}
    for d in achievements.list_defs(conn, only_active=True):
        got = awards.get((d["key"], sid if d["scope"] == "session" else 0))
        label = q(d["title"])
        if got:
            extra = f'+{got["points"]} pts · ' if d["scope"] == "session" else ""
            tiles[d["scope"]] += f'<div class="ms on"><b>{label}</b><div class="small">{extra}{_fmt_date(got["unlocked_on"], True)}</div></div>'
        else:
            extra = f'+{d["bonus_points"]} pts' if d["scope"] == "session" else "badge"
            tiles[d["scope"]] += f'<div class="ms"><b>{label}</b><div class="small">Locked · {extra}</div></div>'
    off = "" if achievements.milestones_enabled(conn) else '<p class="muted small">Milestones are not switched on yet.</p>'
    ms = (f'<section class="section"><div class="head"><h2 class="h2">Milestones</h2></div>{off}<h3 class="h3 muted-h">This session (bonus points, reset every session)</h3>'
          f'<div class="ms-grid reveal">{tiles["session"]}</div><h3 class="h3 muted-h" style="margin-top:20px">Lifetime (permanent)</h3><div class="ms-grid reveal">{tiles["lifetime"]}</div></section>')
    badges = ctx.badges.get(s.participant_id, [])
    bsec = (f'<section class="section"><div class="head"><h2 class="h2">Badges</h2></div><div class="bgrid reveal">{"".join(wb.badge_card(b) for b in badges)}</div></section>'
            if badges else "")
    try:
        lock = getattr(conn, "tx_lock", None)
        with (lock if lock is not None else contextlib.nullcontext()):
            mins, best = achievements.lifetime_overview(conn, ctx.session, s, ctx.today)
        life = f'<p class="muted small" style="margin-top:14px">Lifetime: {fmt_minutes(mins)} verified study · best streak {best} days. Lifetime totals never reset.</p>'
    except Exception:  # noqa: BLE001 - a side statistic must never break the page
        log.exception("lifetime overview failed")
        life = ""
    hours = web_hours.section(study_hours.for_participant(conn, s.participant_id), s.participant_id)
    lock = getattr(conn, "tx_lock", None)
    with (lock if lock is not None else contextlib.nullcontext()):
        reached = streak_badges.for_participant(conn, ctx.session, s, ctx.today)
    streaks = web_streaks.section(reached, s.participant_id)
    return (f'<section class="section"><div class="head"><h2 class="h2">Rank &amp; streak protection</h2></div><div class="ach-grid">{rank_card}{freeze_card}</div>{life}</section>{streaks}{hours}{ms}{bsec}')


def session_status(sess, today):
    start, end = reports.session_range(sess)
    if sess["is_active"]:
        return "Active"
    if end < today:
        return "Completed"
    return "Upcoming" if start > today else "Running"


def page_ranks(ctx):
    mine = None
    cards = ""
    for r in ctx.ranks:
        col = wb.color_of(r["color"])
        cards += (f'<div class="card rank-card reveal" style="--rk:{q(col)}">{wb.emblem(r["key"], col, 72)}<div><h2 class="h2">{q(r["name"])}</h2>'
                  f'<div class="num">{r["min_points"]}+ points</div><p class="muted small">{q(r["description"])}</p></div></div>')
    head = page_head("Ranks", "The rank ladder", "Your rank comes from your points in the current session only. Everyone starts again as an Initiate in each new session.")
    note = '<p class="muted small" style="margin-top:16px">Ranks restart each session. Badges and lifetime milestones are permanent and never reset.</p>'
    return ctx.page("Ranks", f'{head}<div class="rank-ladder stagger">{cards}</div>{note}', "ranks")


def page_sessions(ctx):
    rows = ctx.conn.execute(
        "SELECT s.*, (SELECT COUNT(*) FROM session_members m WHERE m.session_id=s.id) AS n, f.finalized_at FROM sessions s "
        "LEFT JOIN session_finalized f ON f.session_id=s.id ORDER BY s.session_number DESC, s.id DESC").fetchall()
    cards = ""
    for s in rows:
        status = session_status(s, ctx.today)
        champs = [r["display_name"] for r in ctx.conn.execute(
            "SELECT p.display_name FROM session_results r JOIN participants p ON p.id=r.participant_id WHERE r.session_id=? AND r.final_rank=1 "
            "ORDER BY p.display_name COLLATE NOCASE", (s["id"],))]
        champ = (f'<div class="small">★ Champion: <b>{q(", ".join(champs))}</b></div>' if champs else
                 f'<div class="small muted">{"Final results are stored permanently" if s["finalized_at"] else ("In progress" if status in ("Active", "Running") else "Results not finalised")}</div>')
        cards += (f'<a class="card session-card reveal" href="/session?s={s["id"]}"><div class="between"><div class="eyebrow">Session {int(s["session_number"]):02d}</div>'
                  f'<span class="chip {q(status.lower())}">{status}</span></div><h2 class="h2" style="margin:6px 0">{q(s["name"])}</h2>'
                  f'<div class="muted small">{human_range(s)} · {s["n"]} participant{"s" if s["n"] != 1 else ""}</div>{champ}</a>')
    head = page_head("Archive", "Sessions", "Every challenge session stays here permanently, read-only: final results, awards and badges.")
    return ctx.page("Sessions", f'{head}<div class="grid g2 stagger">{cards}</div>', "sessions")


def page_session(ctx):
    sess, sid = ctx.session, ctx.session["id"]
    status = session_status(sess, ctx.today)
    nn = f'Session {int(sess["session_number"]):02d}'
    fin = ctx.conn.execute("SELECT * FROM session_finalized WHERE session_id=?", (sid,)).fetchone()
    links = "".join(f'<a class="btn ghost" href="{path}?s={sid}">{label}</a>' for path, label in (("/", "Dashboard"), ("/leaderboard", "Leaderboard"), ("/calendar", "Calendar"),
                                                                                           ("/streaks", "Streaks"), ("/stats", "Statistics")))
    head = page_head(nn, sess["name"], f'{human_range(sess)} · {status}')
    body = head + f'<div class="btn-row reveal" style="margin-bottom:24px">{links}</div>'
    if fin:
        t = json.loads(fin["summary"] or "{}")
        body += stats_row([stat_item("Participants", count(t.get("participants", 0))), stat_item("Study hours", count(t.get("minutes", 0) / 60, 0, "<small>h</small>")),
                           stat_item("Approved reports", count(t.get("reports", 0))),
                           stat_item("Days", count(t.get("green", 0)), f'{t.get("half", 0)} partial · {t.get("red", 0)} failed'),
                           stat_item("Milestones", count(t.get("milestones", 0)), f'{t.get("badges", 0)} badges awarded')])
        results = achievements.session_results(ctx.conn, sid)
        ranks = {r["key"]: r for r in ctx.ranks}
        rows = ""
        for r in results[:10]:
            rk = ranks.get(r["rank_key"])
            rows += (f'<tr><td class="rank"><span class="medal m{r["final_rank"] if r["final_rank"] <= 3 else 0}">{r["final_rank"]}</span></td>'
                     f'<td class="name"><a href="/participant/{r["participant_id"]}?s={sid}">{q(r["display_name"])}</a>{wb.rank_chip(rk, True) if rk else ""}</td>'
                     f'<td class="r num"><b>{r["net_points"]}</b></td><td class="r num">{fmt_hours(r["verified_minutes"])}</td><td class="r num">{r["longest_streak"]}</td></tr>')
        body += ('<section class="section"><div class="head"><h2 class="h2">Final leaderboard</h2></div>' + (
            '<div class="card pad-0 reveal"><table class="board"><thead><tr><th>#</th><th>Participant</th><th class="r">Points</th><th class="r">Hours</th><th class="r">Best streak</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div>' if rows else empty_state("No results", "Nobody was ranked in this session.")) + "</section>")
        awards = ctx.conn.execute("SELECT b.*, p.display_name, s.session_number FROM badges b JOIN participants p ON p.id=b.participant_id "
                                  "JOIN sessions s ON s.id=b.session_id WHERE b.session_id=? ORDER BY b.id", (sid,)).fetchall()
        order = {k: i for i, k in enumerate(achievements.BADGE_PRESTIGE)}
        awards = sorted(awards, key=lambda b: (order.get(b["badge_key"], 99), b["display_name"].lower()))
        cards = "".join(f'<div class="bcard k-{q(b["badge_key"])}"><span class="bsym">{wb.badge_icon(b["badge_key"], 24)}</span>'
                        f'<div><b>{q(b["title"])}</b><div class="small"><a href="/participant/{b["participant_id"]}?s={sid}">{q(b["display_name"])}</a> · <span class="muted">{q(b["detail"] or "")}</span></div></div></div>'
                        for b in awards)
        body += ('<section class="section"><div class="head"><h2 class="h2">Session achievements</h2></div>'
                 + (f'<div class="bgrid reveal">{cards}</div>' if cards else empty_state("No badges", "No badge was earned in this session.")) + "</section>")
    else:
        ranked = leaderboard.rank(ctx.summaries, "net")[:10]
        label = "Live standings" if status in ("Active", "Running") else "Standings (final results are not stored yet)"
        rows = "".join(f'<tr><td class="rank"><span class="medal m{r if r <= 3 else 0}">{r}</span></td><td class="name">{name_cell(ctx, s)}</td>'
                       f'<td class="r num"><b>{s.net_points}</b></td><td class="r num">{fmt_hours(s.verified_minutes)}</td><td class="r num">{s.longest_streak}</td></tr>' for r, s in ranked)
        body += (f'<section class="section"><div class="head"><h2 class="h2">{label}</h2></div>' + (
            '<div class="card pad-0 reveal"><table class="board"><thead><tr><th>#</th><th>Participant</th><th class="r">Points</th><th class="r">Hours</th><th class="r">Best streak</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div>' if rows else empty_state("Nothing here yet", "Results appear once participants have approved reports.")) + "</section>")
    return ctx.page(f"{nn} archive", body, "sessions")



def error_page(ctx, status, title, text):
    body = (f'<div class="empty">{doctor("error", 110)}<h1 class="h1">{q(title)}</h1><p>{q(text)}</p><div class="btn-row" style="justify-content:center"><a class="btn" href="/">Back to home</a></div></div>')
    if ctx is not None and ctx.session is not None:
        return ctx.page(title, body, "home")
    return layout(title, body, "home")


# ------------------------------------------------------------------ admin (read-only control room)
def make_token(secret: str) -> str:
    exp = str(int(time.time()) + SESSION_HOURS * 3600)
    return exp + "." + hmac.new(secret.encode(), exp.encode(), hashlib.sha256).hexdigest()


def token_ok(secret: str, token: str) -> bool:
    try:
        exp, sig = token.split(".", 1)
        good = hmac.new(secret.encode(), exp.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, good) and int(exp) > time.time()
    except (ValueError, AttributeError):
        return False


def page_login(ctx, message=""):
    enabled = bool(ctx.cfg.web_admin_password)
    note = ""
    state = "welcome"
    if not enabled:
        note, state = '<div class="notice">The admin page is switched off. Set WEB_ADMIN_PASSWORD in the hosting settings to turn it on.</div>', "rest"
    elif message:
        note, state = f'<div class="notice bad" role="alert">{q(message)}</div>', "error"
    form = ('<form class="form-row" method="post" action="/admin/login"><label class="sr-only" for="pw">Admin password</label>'
            '<input id="pw" type="password" name="password" placeholder="Admin password" autocomplete="current-password" required>'
            '<button class="btn" type="submit">Log in</button></form>') if enabled else ""
    body = f'<div class="login reveal">{doctor(state, 104)}<div class="eyebrow">Admin</div><h1 class="h1" style="margin:6px 0 20px">Welcome back</h1>{note}{form}</div>'
    return ctx.page("Admin login", body, "admin")


def db_members(conn, session_id):
    return conn.execute("SELECT p.*, m.is_active AS member_active FROM session_members m JOIN participants p ON p.id=m.participant_id "
                        "WHERE m.session_id=? ORDER BY lower(p.display_name), p.id", (session_id,)).fetchall()


def health_section(ctx):
    """Live integrity + backup report. Every check is read-only, so running them on the website's read-only connection is safe."""
    try:
        checks, _ = integrity.run_checks(ctx.conn, ctx.cfg, ctx.session, ctx.summaries)
    except Exception:  # noqa: BLE001 - the admin page must still open if monitoring itself breaks
        log.exception("health checks failed")
        return '<div class="notice bad">The health checks could not run. See the server log.</div>'
    status = integrity.overall(checks)
    word = {"ok": "All healthy", "warn": "Needs attention", "fail": "Problem detected"}[status]
    rows = "".join(f'<tr><td><span class="hl hl-{c["status"]}">{c["status"].upper()}</span></td><td>{q(c["label"])}</td><td>{q(c["detail"])}</td></tr>' for c in checks)
    last = integrity.last_run(ctx.conn)
    hist = integrity.history(ctx.conn)[:12]
    trail = "".join(f'<i class="hl-dot hl-{h["status"]}" title="{q(h["at"][5:16].replace("T", " "))}: {q(h["status"])}"></i>' for h in reversed(hist))
    note = (f'Scheduled check last ran {q(last["at"][5:16].replace("T", " "))} IST ({q(last["status"])}). ' if last else "The scheduled check has not run yet. ")
    return (f'<div class="card"><div class="hl-head"><span class="hl hl-{status}">{word}</span><span class="hl-trail" role="img" aria-label="Recent scheduled checks">{trail}</span></div>'
            f'<div class="scroll-x"><table class="tbl"><thead><tr><th>Status</th><th>Check</th><th>Result</th></tr></thead><tbody>{rows}</tbody></table></div>'
            f'<p class="muted small" style="margin-top:10px">{note}Checks run every 6 hours and on /health in the bot; admins are alerted when the set of problems changes.</p></div>')


def page_admin(ctx):
    c, sid = ctx.conn, ctx.session["id"]
    sm = ctx.summaries
    warns = "".join(f'<div class="notice">{q(w)}</div>' for w in config.deploy_warnings(ctx.cfg))
    pend = reports.pending_reports(c, sid)
    unreachable = c.execute("SELECT DISTINCT p.display_name FROM reminders_sent r JOIN participants p ON p.id=r.participant_id WHERE r.status='blocked' ORDER BY 1").fetchall()
    top = stats_row([stat_item("Pending approval", count(len(pend)), "approve in Telegram with /admin"), stat_item("Participants", count(sum(1 for s in sm if s.active))),
                     stat_item("Inactive or removed", count(sum(1 for s in sm if not s.active))), stat_item("Unreachable in Telegram", count(len(unreachable)), "have not pressed Start")])
    subnav = '<nav class="subnav" aria-label="Admin sections">' + "".join(f'<a href="#{a}">{t}</a>' for a, t in (("pending", "Pending"), ("penalties", "Penalties"), ("adjustments", "Adjustments"), ("people", "Participants"), ("activity", "Activity"), ("health", "Health"), ("storage", "Storage"))) + "</nav>"
    actions = (f'<div class="btn-row" style="margin:0 0 8px"><a class="btn" href="/admin/export.xlsx?s={sid}" data-confirm="The export contains participant names and all verified records. Download it?" '
               'data-confirm-title="Download the XLSX export?" data-confirm-label="Download">Download XLSX export</a>'
               '<form method="post" action="/admin/logout" data-noload><button class="btn ghost" type="submit" data-confirm="You will need the password to come back." data-confirm-title="Log out of admin?" data-confirm-label="Log out">Log out</button></form></div>')
    if pend:
        prow = "".join(f'<tr><td>{q(r["display_name"])}</td><td>{r["report_date"]}</td><td class="r num">{fmt_minutes(r["independent_minutes"] + r["school_minutes"])}</td><td>{q(r["submitted_at"][:16].replace("T", " "))}</td></tr>' for r in pend[:30])
        pending_html = f'<div class="card pad-0 scroll-x"><table class="tbl"><thead><tr><th>Participant</th><th>Date</th><th class="r">Study</th><th>Submitted</th></tr></thead><tbody>{prow}</tbody></table></div><p class="muted small" style="margin-top:10px">Approve, reject or request corrections in Telegram: /admin → Pending reports.</p>'
    else:
        pending_html = empty_state("Nothing is waiting", "Every submitted report has been reviewed.", "approved")
    pen = reports.list_penalties(c, sid)[:25]
    pen_html = ('<div class="card pad-0 scroll-x"><table class="tbl"><thead><tr><th>#</th><th>Participant</th><th>Date</th><th>Type</th><th class="r">Amount</th><th>Status</th><th>Reason</th></tr></thead><tbody>'
                + "".join(f'<tr><td>{p["id"]}</td><td>{q(p["display_name"])}</td><td>{p["penalty_date"]}</td><td>{q(p["kind"])}</td><td class="r num">−{p["amount"]}</td><td>{q(p["status"])}</td><td>{q(p["reason"])}</td></tr>' for p in pen)
                + "</tbody></table></div>") if pen else '<div class="card soft muted">No penalties recorded.</div>'
    adjs = adjustments.list_adjustments(c, sid, limit=25)
    adj_html = ('<div class="card pad-0 scroll-x"><table class="tbl"><thead><tr><th>#</th><th>Participant</th><th class="r">Amount</th><th>Reason</th><th>Admin ID</th><th>When (IST)</th><th>Status</th></tr></thead><tbody>'
                + "".join(f'<tr><td>{a["id"]}</td><td>{q(a["display_name"])}</td><td class="r num">{a["amount"]:+d}</td><td>{q(a["reason"])}</td><td>{a["admin_id"]}</td>'
                          f'<td>{q(a["created_at"][5:16].replace("T", " "))}</td><td>{q(a["status"])}{(" · " + q(a["reversal_reason"])) if a["status"] != "active" else ""}</td></tr>' for a in adjs)
                + "</tbody></table></div>") if adjs else '<div class="card soft muted">No manual point adjustments.</div>'
    mem = ('<div class="card pad-0 scroll-x"><table class="tbl"><thead><tr><th>ID</th><th>Name</th><th>Type</th><th>Telegram</th><th>State</th></tr></thead><tbody>' + "".join(
        f'<tr><td>{m["id"]}</td><td>{q(m["display_name"])}</td><td>{"School" if m["school_type"] == "school" else "Dummy"}</td><td>{"linked" if m["telegram_user_id"] else "admin-managed"}</td>'
        f'<td>{"active" if m["is_active"] and m["member_active"] else "inactive"}</td></tr>' for m in db_members(c, sid)) + "</tbody></table></div>")
    unreach = ('<p class="muted small" style="margin-top:12px">Cannot be messaged yet: ' + ", ".join(q(u["display_name"]) for u in unreachable) + "</p>") if unreachable else ""
    audit = c.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 25").fetchall()
    act_html = ('<div class="card pad-0 scroll-x"><table class="tbl"><thead><tr><th>When (IST)</th><th>Admin ID</th><th>Action</th><th>Entity</th><th>ID</th></tr></thead><tbody>' + "".join(
        f'<tr><td>{q(a["created_at"][5:16].replace("T", " "))}</td><td>{a["actor_id"]}</td><td>{q(a["action"])}</td><td>{q(a["entity"] or "")}</td><td>{q(a["entity_id"] or "")}</td></tr>' for a in audit) + "</tbody></table></div>")
    if db.is_remote():
        last_ok, last_err = db.get_setting(c, "offsite_backup_last_ok", ""), db.get_setting(c, "offsite_backup_last_error", "")
        where = "the private backup group" if ctx.cfg.backup_chat_id else "the admins' private chats"
        storage = (f'<div class="card"><p>Database <b>{q(db.describe_backend())}</b> · schema v{db.schema_version(c)} · shared by the bot and this website</p>'
                   f'<p class="muted" style="margin-top:6px">Last off-site backup: <b>{q(last_ok.replace("T", " ")[:16]) if last_ok else "none yet"}</b> → {where} '
                   f'(every {ctx.cfg.backup_every_hours} h, copies kept {ctx.cfg.backup_keep} days locally)</p>'
                   + (f'<p class="muted small" style="margin-top:6px">Last backup problem: {q(last_err)}</p>' if last_err else "")
                   + '<p class="muted small" style="margin-top:6px">Restore instructions: BACKUP-RESTORE.md. Send /backup to the bot for a copy right now.</p></div>')
    else:
        size = ctx.cfg.db_path.stat().st_size / 1024 if ctx.cfg.db_path.exists() else 0
        backups = sorted(ctx.cfg.backup_dir.glob("arc-*.db"), reverse=True)[:8] if ctx.cfg.backup_dir.exists() else []
        storage = (f'<div class="card"><p>Database <b>{q(ctx.cfg.db_path.name)}</b> · {size:,.0f} KB · schema v{db.schema_version(c)}</p>'
                   f'<p class="muted" style="margin-top:6px">Latest backups: {", ".join(q(b.name) for b in backups) or "none yet"}</p>'
                   '<p class="muted small" style="margin-top:6px">Backups live next to the database. Send /backup to the bot to receive a copy in Telegram.</p></div>')

    def sec(i, t, inner):
        return f'<section class="section" id="{i}"><div class="head"><h2 class="h2">{t}</h2></div>{inner}</section>'
    body = (page_head("Admin", "Control room", "A read-only view of the live database.", "pending" if pend else "approved") + warns + top + subnav + actions
            + sec("pending", "Pending approval", pending_html) + sec("penalties", "Penalty ledger", pen_html) + sec("adjustments", "Manual point adjustments (separate from penalties)", adj_html) + sec("people", "Participants", mem + unreach)
            + sec("activity", "Recent admin activity", act_html) + sec("health", "Health &amp; backups", health_section(ctx)) + sec("storage", "Storage", storage))
    return ctx.page("Admin", body, "admin")


# ------------------------------------------------------------------ HTTP layer
def read_static(name):
    """Return (bytes, gzipped_bytes, content_type) for an allow-listed static file."""
    if name not in STATIC_FILES:
        return None
    path = STATIC_DIR / name
    mtime = path.stat().st_mtime
    hit = _static_cache.get(name)
    if hit and hit[0] == mtime:
        return hit[1]
    raw = path.read_bytes()
    result = (raw, gzip.compress(raw, 6), STATIC_FILES[name])
    _static_cache[name] = (mtime, result)
    return result


def parse_multipart(content_type: str, body: bytes) -> dict:
    """Minimal, standard-library multipart/form-data reader: {field name: bytes}. Never writes to disk."""
    if not content_type.lower().startswith("multipart/form-data") or "boundary=" not in content_type:
        return {}
    msg = BytesParser(policy=email.policy.HTTP).parsebytes(b"Content-Type: " + content_type.encode("latin-1", "ignore") + b"\r\nMIME-Version: 1.0\r\n\r\n" + body)
    out = {}
    if msg.is_multipart():
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if name and name not in out:
                out[name] = part.get_payload(decode=True) or b""
    return out


def bests_panel(s, data, today):
    """Personal records. A record set in the last few days is flagged NEW."""
    items = bests.compute(s, data, today)
    if not items:
        return ""
    cards = "".join(f'<div class="best{" fresh" if b["fresh"] else ""}"><div class="eyebrow">{q(b["label"])}{" <span class=chip>NEW</span>" if b["fresh"] else ""}</div>'
                    f'<div class="best-v">{q(b["value"])}</div><div class="muted small">{q(b["detail"])}{(" · " + day_label(b["on"])) if b["on"] else ""}</div></div>' for b in items)
    return f'<h3 class="h3 muted-h" style="margin-top:22px">Personal bests</h3><div class="best-grid reveal">{cards}</div>'


def performance_section(ctx, pid, title="Performance"):
    """Personal dashboard: rank history, points vs the cohort average, weekly gains, and how far the next place is."""
    s = next((x for x in ctx.summaries if x.participant_id == pid), None)
    data = perf.build(ctx.conn, ctx.session, ctx.summaries, pid, ctx.today) if s is not None else None
    if data is None:
        return ""
    dates, n = data["dates"], data["n"]
    labels = [str(d.day) for d in dates]
    rank_tips = [f"{day_label(d)}: rank {r} of {n}" for d, r in zip(dates, data["ranks"])]
    cmp_tips = [f"{day_label(d)}: {m} pts (average {a:.0f})" for d, m, a in zip(dates, data["points"], data["avg"])]
    moved = data["moved"]
    trend = (f"▲ up {moved}" if moved > 0 else f"▼ down {-moved}" if moved < 0 else "no change") + " in the last 7 days"
    nxt = data["above"]
    pass_note = (f'<div class="card soft push-note reveal"><div class="big">+{nxt["gap"] + 1}</div><div>points to pass <a href="{q(ctx.url("/participant/" + str(nxt["pid"])))}">{q(nxt["name"])}</a> '
                 f'and move up. <span class="muted small">They are {nxt["gap"]} point{"s" if nxt["gap"] != 1 else ""} ahead.</span></div></div>') if nxt else \
        '<div class="card soft push-note reveal"><div class="big">#1</div><div>Top of the leaderboard' + (f'. {q(data["below"]["name"])} is {data["below"]["gap"]} point{"s" if data["below"]["gap"] != 1 else ""} behind.' if data["below"] else ".") + "</div></div>"
    mom = ""
    if data["prev7"] is not None:
        diff = data["last7"] - data["prev7"]
        mom = f'{data["last7"]} pts in the last 7 days ({diff:+d} vs the 7 days before)'
    else:
        mom = f'{data["last7"]} pts in the last 7 days'
    stats = stats_row([stat_item("Rank now", count(data["cur_rank"], 0, f"<small> of {n}</small>"), trend),
                       stat_item("Best rank", count(data["best_rank"], 0), f"reached {day_label(data['best_date'])}"),
                       stat_item("Vs the average", f'{data["vs_avg"]:+.0f}', "net points above/below the cohort average"),
                       stat_item("Momentum", count(data["last7"]), mom)])
    weeks = data["weeks"]
    wbars = charts.bar_chart([w["gain"] for w in weeks], [f"{w['start'].day} {w['start']:%b}" for w in weeks],
                             [f"{w['start'].day} {w['start']:%b}–{w['end'].day} {w['end']:%b}: {w['gain']:+d} pts, ended rank {w['rank']}" for w in weeks],
                             "Bar chart of net points gained in each week", fmt=lambda v: f"{v:g}")
    grid = ('<div class="grid g2">'
            + chart_card("Rank history", f"Your place among {n} each day (higher is better; gold band = podium).", charts.rank_chart(data["ranks"], labels, rank_tips, f"Line chart of rank over time, now {data['cur_rank']} of {n}", n))
            + chart_card("Points vs the average", "Cumulative net points.", charts.compare_chart(data["points"], data["avg"], labels, cmp_tips, "Line chart comparing net points with the cohort average"),
                         '<div class="legend-inline"><span><i></i>You</span><span><i class="gold"></i>Cohort average</span></div>')
            + "</div>")
    weekly = f'<div class="grid g2" style="margin-top:16px">{chart_card("Points by week", "Net points gained in each Monday to Sunday week.", wbars)}<div>{pass_note}</div></div>'
    return f'<section class="section"><div class="head"><h2 class="h2">{q(title)}</h2></div>{stats}{grid}{weekly}{bests_panel(s, data, ctx.today)}</section>'


def page_me(ctx, user, csrf, notice="", error=""):
    """The logged-in participant's own page: profile photo and today's interactive checklist. All numbers come from the same tables as the bot."""
    s = ctx.session
    member = s is not None and ppl.is_member(ctx.conn, s["id"], user["id"])
    blocks = ""
    if member:
        now = datetime.combine(ctx.today, datetime.min.time(), tzinfo=config.TZ)
        for d in targets.open_dates(s, now):
            v = targets.get_view(ctx.conn, user["id"], s["id"], d)
            can = d <= ctx.today and config.now() < reports.report_deadline(ctx.conn, d)
            note = "Tap a task to tick or untick it." if can else ("You can tick tasks from this day on." if d > ctx.today else "This day is closed.")
            blocks += web_me.checklist_block(v, "Today" if d == ctx.today else "Tomorrow", csrf, can and v is not None, note if v is not None else "")
        if not blocks:
            blocks = '<div class="card soft"><p class="muted">No open days right now.</p></div>'
    else:
        blocks = '<div class="card soft"><p class="muted">You are not enrolled in this session, so there are no targets to show.</p></div>'
    mascot = ""
    if member:
        mine = next((x for x in ctx.summaries if x.participant_id == user["id"]), None)
        today_view = targets.get_view(ctx.conn, user["id"], s["id"], ctx.today)
        mascot = talking_doctor(doctor_state_for(mine, ctx.today) if mine else "welcome", 84,
                                doctor_lines_me(user, today_view, perf.build(ctx.conn, s, ctx.summaries, user["id"], ctx.today), mine))
    body = web_me.me_body(user, csrf, photos.photo_token(ctx.conn, user["id"]), blocks, ctx.url("/participant/" + str(user["id"])), notice, error, mascot)
    if member:
        body = body.replace('<section class="section" id="targets">', performance_section(ctx, user["id"], "My performance") + rank_timeline(ctx, user["id"]) + '<section class="section" id="targets">', 1)
    return ctx.page("My space", body, "me")


class Handler(BaseHTTPRequestHandler):
    server_version = "WinterArc"
    sys_version = ""
    timeout = 10  # drop slow/stalled connections

    def log_message(self, fmt, *args):  # no query strings / cookies in logs
        log.debug("%s %s", self.address_string(), fmt % args)

    def _send(self, status, body, ctype="text/html; charset=utf-8", headers=(), head_only=False, cache=None):
        data = body.encode() if isinstance(body, str) else body
        zipped = (ctype.startswith("text/html") and len(data) > 1400
                  and not self.path.startswith(("/admin", "/me", "/login", "/logout"))
                  and "gzip" in self.headers.get("Accept-Encoding", ""))
        if zipped:
            data = gzip.compress(data, 5)
        self.send_response(status)
        if zipped:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Cache-Control", cache or ("no-store" if self.path.startswith(("/admin", "/me", "/login", "/logout")) else "public, max-age=5"))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def _media(self, cfg, token, head_only):
        """Serve one stored target picture. Unknown/hidden/replaced pictures are a plain 404; the response can never run as a page."""
        conn = None
        try:
            conn = open_ro(cfg.db_path)
            row = media.get_by_token(conn, token)
            visible = row is not None and row["data"] and conn.execute("SELECT 1 FROM target_lists WHERE media_id=? AND hidden=0", (row["id"],)).fetchone()
            if not visible:
                return self._send(404, "Not found", "text/plain", head_only=head_only)
            return self._send(200, media.decode(row), row["mime"], head_only=head_only, cache="public, max-age=3600",
                              headers=(("Content-Disposition", "inline; filename=target.jpg"), ("Cross-Origin-Resource-Policy", "same-origin")))
        except (dbconn.DatabaseUnavailable, sqlite3.Error):
            return self._send(503, "Temporarily unavailable", "text/plain", head_only=head_only)
        finally:
            if conn is not None and not db.is_remote():  # on Turso the connection is the shared one: never close it
                conn.close()

    def _secure(self):
        return self.headers.get("X-Forwarded-Proto", "") == "https"

    def _is_admin(self):
        raw = self.headers.get("Cookie", "")
        if not raw or not self.server.cfg.web_admin_password:
            return False
        try:
            jar = SimpleCookie(raw)
        except Exception:  # noqa: BLE001
            return False
        return "wa_admin" in jar and token_ok(self.server.secret, jar["wa_admin"].value)

    def _cookie(self, value, max_age):
        return ("Set-Cookie", f"wa_admin={value}; Path=/admin; HttpOnly; SameSite=Strict; Max-Age={max_age}" + ("; Secure" if self._secure() else ""))

    def _client(self):
        return self.headers.get("X-Forwarded-For", "").split(",")[0].strip() or self.client_address[0]

    # ---------------------------------------------------------- participant accounts (Phase 3)
    def _sid(self):
        raw = self.headers.get("Cookie", "")
        if not raw:
            return None
        try:
            jar = SimpleCookie(raw)
        except Exception:  # noqa: BLE001
            return None
        return jar["wa_user"].value if "wa_user" in jar else None

    def _user_cookie(self, value, max_age):
        return ("Set-Cookie", f"wa_user={value}; Path=/; HttpOnly; SameSite=Strict; Max-Age={max_age}" + ("; Secure" if self._secure() else ""))

    def _current_user(self, conn):
        sid = self._sid()
        return (sid, webauth.lookup(conn, sid)) if sid else (None, None)

    def _same_origin(self):
        """State-changing requests must come from this site (the SameSite=Strict cookie already blocks cross-site posts; this is a second layer)."""
        origin = self.headers.get("Origin")
        # Browsers send "Origin: null" for same-site form posts because every page sets Referrer-Policy: no-referrer (which keeps the login
        # token out of Referer headers). "null" is therefore accepted; the real protection is the SameSite=Strict cookie + the CSRF token.
        return not origin or origin == "null" or urlparse(origin).netloc == self.headers.get("Host", "")

    @contextlib.contextmanager
    def _write(self):
        """A writable connection for participant actions. On Turso it is the one shared connection (never closed here)."""
        conn = db.connect(self.server.cfg.db_path)
        try:
            yield conn
        finally:
            if not db.is_remote():
                conn.close()

    def _avatar(self, cfg, token, head_only):
        conn = None
        try:
            conn = open_ro(cfg.db_path)
            row = media.get_by_token(conn, token)
            if not photos.is_public_avatar(conn, row):
                return self._send(404, "Not found", "text/plain", head_only=head_only)
            return self._send(200, media.decode(row), row["mime"], head_only=head_only, cache="public, max-age=3600",
                              headers=(("Content-Disposition", "inline; filename=avatar.jpg"), ("Cross-Origin-Resource-Policy", "same-origin")))
        except (dbconn.DatabaseUnavailable, sqlite3.Error):
            return self._send(503, "Temporarily unavailable", "text/plain", head_only=head_only)
        finally:
            if conn is not None and not db.is_remote():
                conn.close()

    def _me_page(self, cfg, user, csrf, status=200, notice="", error="", query=None):
        ctx = Ctx(cfg, query or {})
        try:
            return self._send(status, page_me(ctx, user, csrf, notice, error))
        finally:
            ctx.close()

    def _post_participant(self, path):
        cfg = self.server.cfg
        if not self._same_origin():
            return self._send(403, error_page(None, 403, "Request blocked", "That request did not come from this website."))
        limit = media.MAX_UPLOAD_BYTES + 65536 if path == "/me/photo" else 4096
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > limit:
            self.close_connection = True
            return self._send(413, error_page(None, 413, "Too large", "That upload is too large. Pictures must be under 5 MB."))
        body = self.rfile.read(length)
        ctype = self.headers.get("Content-Type", "")
        if ctype.lower().startswith("multipart/form-data"):
            form = parse_multipart(ctype, body)
        else:
            form = {k: v[0].encode() for k, v in parse_qs(body.decode("utf-8", "ignore")).items()}
        field = lambda name: form.get(name, b"").decode("utf-8", "ignore").strip()  # noqa: E731
        ip, now = self._client(), time.time()
        if path == "/login":
            with _attempts_lock:  # at most 10 login attempts per IP per 5 minutes
                tries = [t for t in _attempts.get("u:" + ip, []) if now - t < 300]
                _attempts["u:" + ip] = tries
                if len(tries) >= 10:
                    return self._send(429, self._login_html(cfg, "bad", "", "Too many attempts. Please wait a few minutes."))
                tries.append(now)
            with self._write() as w:
                res = webauth.redeem(w, field("t"))
            if res is None:
                return self._send(400, self._login_html(cfg, "bad", ""))
            sid, _csrf, _pid = res
            return self._send(303, "", headers=[("Location", "/me"), self._user_cookie(sid, 14 * 86400)])
        sid = self._sid()
        conn = open_ro(cfg.db_path)
        try:
            user = webauth.lookup(conn, sid) if sid else None
        finally:
            if not db.is_remote():
                conn.close()
        if user is None:
            return self._send(401, self._login_html(cfg, "none", "", "Your session has ended. Log in again with a new link."), headers=[self._user_cookie("", 0)])
        if not webauth.csrf_ok(user["csrf"], field("csrf")):
            return self._send(403, error_page(None, 403, "Request blocked", "The form was out of date. Go back, reload the page and try again."))
        csrf = user["csrf"]
        try:
            with self._write() as w:
                if path == "/logout":
                    webauth.logout(w, sid)
                    return self._send(303, "", headers=[("Location", "/"), self._user_cookie("", 0)])
                if path == "/me/logout-all":
                    webauth.logout_everywhere(w, user["id"])
                    return self._send(303, "", headers=[("Location", "/login"), self._user_cookie("", 0)])
                if path == "/me/photo":
                    photos.set_photo(w, user, form.get("photo", b""), "website", actor_id=user["telegram_user_id"] or 0)
                    return self._send(303, "", headers=[("Location", "/me?n=photo")])
                if path == "/me/photo/remove":
                    photos.remove_photo(w, user, "website", actor_id=user["telegram_user_id"] or 0)
                    return self._send(303, "", headers=[("Location", "/me?n=photo_removed")])
                if path == "/me/tick":
                    item = field("item")
                    if not item.isdigit():
                        raise ValidationError("That task was not found.")
                    with db.transaction(w):
                        targets.toggle_item(w, user["id"], int(item))
                    return self._send(303, "", headers=[("Location", "/me?n=tick#targets")])
        except ValidationError as e:
            return self._me_page(cfg, user, csrf, 400, error=str(e))
        return self._send(404, "Not found", "text/plain")

    def _login_html(self, cfg, state, token, message=""):
        ctx = Ctx(cfg, {})
        try:
            body = web_me.login_page(state, token, message)
            return ctx.page("Log in", body, "me") if ctx.session is not None else layout("Log in", body, "me")
        finally:
            ctx.close()

    def do_HEAD(self):
        self.do_GET(head_only=True)

    def _static(self, name, head_only):
        item = read_static(name)
        if item is None:
            return self._send(404, "Not found", "text/plain", head_only=head_only)
        raw, gz, ctype = item
        if ctype == "video/mp4":  # never gzipped; iPhone and Safari only play video served in byte ranges
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
            if m and (m[1] or m[2]):
                first = int(m[1]) if m[1] else max(0, len(raw) - int(m[2]))
                last = min(int(m[2]), len(raw) - 1) if m[1] and m[2] else len(raw) - 1
                if first <= last:
                    return self._send(206, raw[first:last + 1], ctype, [("Accept-Ranges", "bytes"), ("Content-Range", f"bytes {first}-{last}/{len(raw)}")], head_only, "public, max-age=86400")
            return self._send(200, raw, ctype, [("Accept-Ranges", "bytes")], head_only, "public, max-age=86400")
        if "gzip" in self.headers.get("Accept-Encoding", ""):
            return self._send(200, gz, ctype, [("Content-Encoding", "gzip"), ("Vary", "Accept-Encoding")], head_only, "public, max-age=86400")
        return self._send(200, raw, ctype, [("Vary", "Accept-Encoding")], head_only, "public, max-age=86400")

    def do_GET(self, head_only=False):
        url = urlparse(self.path)
        query = parse_qs(url.query)
        path = url.path.rstrip("/") or "/"
        cfg = self.server.cfg
        try:
            if path == "/healthz":  # "the website process is alive" - a database outage must not make Render restart-loop the service
                try:
                    conn = open_ro(cfg.db_path)
                    conn.execute("SELECT 1 FROM sessions LIMIT 1")
                    conn.close()
                    body = "ok"
                except (dbconn.DatabaseUnavailable, sqlite3.Error):
                    body = "ok (database unavailable)"
                return self._send(200, body, "text/plain", head_only=head_only)
            if path == "/favicon.ico":
                return self._send(204, "", "image/x-icon", head_only=head_only)
            if path.startswith("/static/"):
                return self._static(path[8:], head_only)
            if path.startswith("/media/") and path.endswith(".jpg"):
                return self._media(cfg, path[7:-4], head_only)
            if path.startswith("/avatar/") and path.endswith(".jpg"):
                return self._avatar(cfg, path[8:-4], head_only)
            ctx = Ctx(cfg, query)
            try:
                if ctx.session is None:
                    return self._send(200, error_page(None, 200, "Almost ready", "No challenge session has been created yet."), head_only=head_only)
                one = lambda k, d="": (query.get(k) or [d])[0]  # noqa: E731
                num = lambda k: int(one(k)) if one(k).isdigit() else None  # noqa: E731
                if path == "/":
                    html = page_home(ctx)
                elif path == "/leaderboard":
                    html = page_leaderboard(ctx, one("kind", "net"), num("page") or 0)
                elif path == "/streaks":
                    html = page_streaks(ctx)
                elif path == "/stats":
                    html = page_stats(ctx)
                elif path == "/calendar":
                    html = page_calendar(ctx, num("p"))
                elif path == "/participants":
                    html = page_participants(ctx)
                elif path == "/sessions":
                    html = page_sessions(ctx)
                elif path == "/session":
                    html = page_session(ctx)
                elif path == "/ranks":
                    html = page_ranks(ctx)
                elif path == "/about":
                    html = page_about(ctx)
                elif path == "/settings":
                    html = page_settings(ctx)
                elif path.startswith("/participant/") and path[13:].isdigit():
                    html = page_participant(ctx, int(path[13:]))
                    if html is None:
                        return self._send(404, error_page(ctx, 404, "Participant not found", "That participant is not part of this session."), head_only=head_only)
                elif path == "/gallery":
                    user = self._current_user(ctx.conn)[1]
                    html = page_gallery(ctx, user["id"] if user else None)
                elif path == "/login":
                    tok = one("t")
                    state = "none" if not tok else ("ok" if webauth.token_state(ctx.conn, tok) == "ok" else "bad")
                    html = ctx.page("Log in", web_me.login_page(state, tok), "me")
                elif path == "/me":
                    sid, user = self._current_user(ctx.conn)
                    if user is None:
                        return self._send(302, "", headers=[("Location", "/login")], head_only=head_only)
                    html = page_me(ctx, user, user["csrf"], web_me.NOTICES.get(one("n"), ""))
                elif path == "/admin/login":
                    html = page_login(ctx)
                elif path == "/admin":
                    if not self._is_admin():
                        return self._send(302, "", headers=[("Location", "/admin/login")], head_only=head_only)
                    html = page_admin(ctx)
                elif path == "/admin/export.xlsx":
                    if not self._is_admin():
                        return self._send(302, "", headers=[("Location", "/admin/login")], head_only=head_only)
                    now = config.now()
                    data = export.build_workbook(ctx.conn, ctx.session, now, now.date())
                    self._audit("web_export", ctx.session["id"])
                    return self._send(200, data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", [
                        ("Content-Disposition", f'attachment; filename="winter_arc_s{int(ctx.session["session_number"]):02d}_{now:%Y%m%d_%H%M}.xlsx"')], head_only)
                else:
                    return self._send(404, error_page(ctx, 404, "Page not found", "We couldn't find that page."), head_only=head_only)
                return self._send(200, html, head_only=head_only)
            finally:
                ctx.close()
        except (BrokenPipeError, ConnectionResetError):
            return
        except dbconn.DatabaseUnavailable:
            return self._send(503, error_page(None, 503, "Database temporarily unavailable", "The data could not be loaded right now. "
                                              "Nothing has been lost - please try again in a minute."), headers=[("Retry-After", "30")], head_only=head_only)
        except Exception:  # noqa: BLE001
            log.exception("Web request failed: %s", url.path)
            return self._send(500, error_page(None, 500, "Something went wrong", "The page could not be loaded. Please try again in a moment."), head_only=head_only)

    def do_POST(self):
        path = urlparse(self.path).path.rstrip("/")
        cfg = self.server.cfg
        try:
            if path in ("/login", "/logout") or path.startswith("/me/"):
                return self._post_participant(path)
            length = min(int(self.headers.get("Content-Length", "0") or 0), 2048)
            form = parse_qs(self.rfile.read(length).decode("utf-8", "ignore"))
            if path == "/admin/logout":
                return self._send(302, "", headers=[("Location", "/"), self._cookie("", 0)])
            if path != "/admin/login":
                return self._send(404, "Not found", "text/plain")
            ctx = Ctx(cfg, {})
            try:
                if not cfg.web_admin_password or ctx.session is None:
                    return self._send(403, page_login(ctx) if ctx.session else "disabled")
                ip, now = self._client(), time.time()
                with _attempts_lock:  # at most 5 wrong tries per IP per 5 minutes
                    tries = [t for t in _attempts.get(ip, []) if now - t < 300]
                    _attempts[ip] = tries
                    if len(tries) >= 5:
                        return self._send(429, page_login(ctx, "Too many attempts. Please wait a few minutes."))
                given = (form.get("password") or [""])[0].encode()
                if hmac.compare_digest(given, cfg.web_admin_password.encode()):
                    with _attempts_lock:
                        _attempts.pop(ip, None)
                    return self._send(302, "", headers=[("Location", "/admin"), self._cookie(make_token(self.server.secret), SESSION_HOURS * 3600)])
                with _attempts_lock:
                    _attempts[ip].append(now)
                log.warning("Wrong web admin password from %s", ip)
                return self._send(401, page_login(ctx, "That password isn't right."))
            finally:
                ctx.close()
        except dbconn.DatabaseUnavailable:
            return self._send(503, error_page(None, 503, "Database temporarily unavailable", "Please try again in a minute."), headers=[("Retry-After", "30")])
        except Exception:  # noqa: BLE001
            log.exception("Web POST failed")
            return self._send(500, error_page(None, 500, "Something went wrong", "Please try again."))

    def _audit(self, action, entity_id):
        """The website is read-only except for this one audit line (actor 0 = web admin)."""
        try:
            rw = db.connect(self.server.cfg.db_path)
            try:
                with db.transaction(rw):
                    db.audit(rw, 0, action, "session", entity_id)
            finally:
                rw.close()
        except Exception:  # noqa: BLE001
            log.exception("Could not write web audit entry")


class WebServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, cfg):
        super().__init__(addr, Handler)
        self.cfg = cfg
        self.secret = cfg.web_secret or secrets.token_hex(32)  # without WEB_SECRET, logins end when the app restarts


def start_in_background(cfg, host="0.0.0.0", port=None) -> WebServer:
    server = WebServer((host, cfg.port if port is None else port), cfg)
    threading.Thread(target=server.serve_forever, name="web", daemon=True).start()
    log.info("Website listening on port %s", server.server_address[1])
    return server


def serve_forever(cfg):
    server = WebServer(("0.0.0.0", cfg.port), cfg)
    log.info("Website listening on port %s", cfg.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
