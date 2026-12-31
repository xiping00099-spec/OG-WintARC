"""participant.py - everything a normal participant sees: menu, registration, targets, reports, profile."""
import logging
from datetime import date, timedelta

from telegram import Update
from telegram.ext import (CallbackQueryHandler, CommandHandler, ContextTypes, ConversationHandler, MessageHandler,
                          filters)

import achievements
import checklist_flow
import config
import database as db
import dbconn
import participants as ppl
import reports
import scoring
import streak_badges
import study_hours
import tg
from utils import ValidationError, esc, fmt_minutes, parse_count, parse_duration, clean_text, fmt_hours

log = logging.getLogger(__name__)

PICK_DATE, STEPS, CONFIRM = range(3)
MENU_TEXT = "🏠 <b>Main menu</b>\nWhat would you like to do?"


def menu_keyboard():
    return tg.kb([
        [("🎯 Set daily targets", "u:target"), ("📋 My targets", "u:mytargets")],
        [("📝 Submit daily report", "u:report"), ("👤 My profile", "u:profile")],
        [("🧮 My daily points", "u:points"), ("📅 My history", "u:history")],
        [("🏆 Leaderboard", "lb:net:0"), ("📜 Challenge rules", "u:rules")],
    ])


# ----------------------------------------------------------------- shared lookups
def _context(update, context):
    """Returns (conn, session, participant_row_or_None) and keeps the stored username fresh."""
    conn = tg.conn_of(context)
    session = db.get_active_session(conn)
    me = ppl.refresh_username(conn, update.effective_user)
    return conn, session, me


async def _answer(update):
    if update.callback_query:
        await tg.safe_answer(update.callback_query)


def _need_registration_text():
    return "You are not registered yet. Send /register to join the challenge."


# ----------------------------------------------------------------- start / menu / register
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn, session, me = _context(update, context)
    if me:  # they can obviously be messaged privately now
        conn.execute("DELETE FROM reminders_sent WHERE participant_id=? AND status='blocked'", (me["id"],))
    title = f"<b>{esc(reports.session_title(session)).upper()}</b>\n" if session else ""
    if me is None:
        await tg.reply(update, f"👋 Welcome to {title}\nYou are not registered yet.",
                       tg.kb([[("✅ Register now", "reg:start")]]))
        return
    await tg.reply(update, f"👋 Hi {esc(me['display_name'])}!\n\n" + MENU_TEXT, menu_keyboard())


async def menu(update, context):
    await _answer(update)
    await tg.reply(update, MENU_TEXT, menu_keyboard())


async def register_cmd(update, context):
    await _answer(update)
    conn, session, me = _context(update, context)
    if session is None:
        return await tg.reply(update, "There is no active challenge session right now.")
    if me and ppl.is_member(conn, session["id"], me["id"]):
        return await tg.reply(update, "✅ You are already registered for this session.", menu_keyboard())
    await tg.reply(update, "How do you study during this challenge?",
                   tg.kb([[("🏫 School-going", "reg:school"), ("🏠 Dummy-school", "reg:dummy")]]))


async def register_choice(update, context):
    q = update.callback_query
    await tg.safe_answer(q)
    kind = q.data.split(":")[1]
    if kind == "start":
        return await register_cmd(update, context)
    conn, session, me = _context(update, context)
    if session is None:
        return await tg.safe_edit(q, "There is no active challenge session right now.")
    if not tg.limiter.allow(("reg", update.effective_user.id), 3):
        return
    user = update.effective_user
    name = (user.full_name or user.first_name or user.username or f"User {user.id}").strip()
    try:
        row = ppl.register(conn, name, kind, session["id"], telegram_user_id=user.id, username=user.username)
    except ValidationError as e:
        return await tg.safe_edit(q, f"⚠️ {esc(e)}")
    await tg.safe_edit(q, f"✅ Registered as <b>{esc(row['display_name'])}</b> "
                          f"({ppl.SCHOOL_LABELS[row['school_type']]}).\nUse /rename to change your display name.",
                       menu_keyboard())


async def rename_cmd(update, context):
    conn, session, me = _context(update, context)
    if not me:
        return await tg.reply(update, _need_registration_text())
    name = " ".join(context.args).strip()
    if not name:
        return await tg.reply(update, "Use: /rename Your Name")
    try:
        ppl.update(conn, me["id"], update.effective_user.id, display_name=name)
    except ValidationError as e:
        return await tg.reply(update, f"⚠️ {esc(e)}")
    await tg.reply(update, f"✅ Your display name is now <b>{esc(name)}</b>.")


# ----------------------------------------------------------------- achievements
def _achievements_text(conn, session, me, s):
    ranks = achievements.list_ranks(conn)
    prog = achievements.rank_progress(ranks, s.net_points)
    cur, nxt = prog["current"], prog["next"]
    every = db.get_setting(conn, "freeze_every", "7")
    lines = [f"🏅 <b>{esc(me['display_name'])}</b> · {esc(reports.session_title(session))}", "",
             f"Rank: <b>{esc(cur['name'])}</b> ({prog['index']}/{prog['total']}) · <b>{s.net_points}</b> session points",
             (f"Next: <b>{esc(nxt['name'])}</b> at {nxt['min_points']} points — {prog['needed']} to go" if nxt else "You hold the highest rank. 👑"), "",
             f"🔥 Streak: current <b>{s.current_streak}</b> · longest <b>{s.longest_streak}</b> (green and half green days both count)",
             f"🧊 Streak Freezes: <b>{s.freeze_stock}</b> available · {len(s.freezes_earned)} earned · {len(s.freezes_used)} used"
             + (f"\n   protected: {', '.join(d.strftime('%d %b') for d in s.freezes_used)}" if s.freezes_used else "")
             + (f"\n   You earn one every {every} eligible days in a row. A freeze saves your streak for one missed day; it never removes the day's penalty." if every != "0" else "")]
    awards = achievements.awards_for(conn, me["id"], session["id"])
    mine = [a for a in awards if a["scope"] == "session"]
    if mine:
        lines += ["", "<b>Session milestones</b>"] + [f"• {esc(a['title'])} (+{a['points']}) — {date.fromisoformat(a['unlocked_on']).strftime('%d %b')}" for a in mine]
    life = [a for a in awards if a["scope"] == "lifetime"]
    if life:
        lines += ["", "<b>Lifetime milestones</b>"] + [f"• {esc(a['title'])} — {date.fromisoformat(a['unlocked_on']).strftime('%d %b %Y')}" for a in life]
    if not achievements.milestones_enabled(conn):
        lines += ["", "<i>Milestones are not switched on yet.</i>"]
    else:
        have = {a["milestone_key"] for a in awards}
        nxt_h = next((d for d in achievements.list_defs(conn, "session", True) if d["kind"] == "hours" and d["key"] not in have), None)
        nxt_s = next((d for d in achievements.list_defs(conn, "session", True) if d["kind"] == "streak" and d["key"] not in have), None)
        up = []
        if nxt_h:
            up.append(f"{nxt_h['threshold']} study hours (+{nxt_h['bonus_points']}) — {max(0, nxt_h['threshold'] * 60 - s.verified_minutes) // 60}h {max(0, nxt_h['threshold'] * 60 - s.verified_minutes) % 60:02d}m to go")
        if nxt_s:
            up.append(f"{nxt_s['threshold']}-day streak (+{nxt_s['bonus_points']}) — {max(0, nxt_s['threshold'] - s.current_streak)} more day(s)")
        if up:
            lines += ["", "<b>Next milestones</b>"] + [f"• {u}" for u in up]
    badges = achievements.badges_by_participant(conn, {me["id"]}).get(me["id"], [])
    if badges:
        lines += ["", "<b>Badges</b> (permanent)"] + [f"• {esc(b['title'])}" for b in badges]
    mins, best = achievements.lifetime_overview(conn, session, s)
    lines += ["", f"♾ Lifetime: {mins // 60}h {mins % 60:02d}m verified study · best streak {best} days"]
    return "\n".join(lines)


_HOUR_ICONS = ("👣", "🔥", "🌊", "⏳", "📖", "🧭", "🎓", "👑", "🚩", "🌟")
_STREAK_ICONS = ("✨", "🔁", "🛡", "⚙️", "🌙", "⚔️", "⚡", "♾", "🔱", "🏆")


def _titles_text(conn, session, s):
    """All study-hour and streak titles (lifetime), locked and unlocked, with progress."""
    hours = study_hours.for_participant(conn, s.participant_id)
    streaks = streak_badges.for_participant(conn, session, s, config.today())
    lines = [f"⏱ <b>Study-hour titles</b> (lifetime) {hours['count']}/{len(hours['items'])}",
             "<i>Verified study hours in total, across every session.</i>"]
    for icon, m in zip(_HOUR_ICONS, hours["items"]):
        state = (f"✅ {m['unlocked_on'].strftime('%d %b %Y')}" if m["unlocked_on"]
                 else f"🔒 {m['pct']}%, {fmt_minutes(m['remaining'])} to go")
        lines.append(f"{icon} <b>{esc(m['title'])}</b>: study {m['hours']:,} h · {state}")
    lines += ["", f"🔥 <b>Streak titles</b> (lifetime) {streaks['count']}/{len(streaks['items'])}",
              f"<i>Consecutive days across sessions. Lifetime streak now {streaks['current']}, best {streaks['longest']}; "
              f"this session {streaks['session_current']}.</i>"]
    for icon, a in zip(_STREAK_ICONS, streaks["items"]):
        state = (f"✅ {a['unlocked_on'].strftime('%d %b %Y')}" if a["unlocked_on"]
                 else f"🔒 {a['pct']}%, {a['have']}/{a['days']} days")
        lines.append(f"{icon} <b>{esc(a['title'])}</b>: {a['days']} days in a row · {state}")
    if streaks["uncovered_days"]:
        lines.append("<i>Days outside any session you belong to have no record, so the streak does not carry over them.</i>")
    return "\n".join(lines)


async def achievements_cmd(update, context):
    await _answer(update)
    conn, session, me = _context(update, context)
    if not me or session is None:
        return await tg.reply(update, _need_registration_text())
    s = reports.get_summary(conn, session, me["id"], config.today())
    if s is None:
        return await tg.reply(update, "You are not enrolled in the current session. Use /register.")
    text, titles = _achievements_text(conn, session, me, s), _titles_text(conn, session, s)
    buttons = tg.kb([[("🏆 Rank ladder", "u:ranks"), ("🏠 Menu", "u:menu")]])
    if len(text) + len(titles) < 3900:  # Telegram refuses messages over 4096 characters
        return await tg.reply(update, f"{text}\n\n{titles}", buttons)
    await tg.reply(update, text)
    await tg.reply(update, titles, buttons)


async def ranks_cmd(update, context):
    await _answer(update)
    conn, session, me = _context(update, context)
    ranks = achievements.list_ranks(conn)
    mine = None
    if me and session is not None:
        s = reports.get_summary(conn, session, me["id"], config.today())
        mine = achievements.rank_for(ranks, s.net_points)["key"] if s else None
    lines = ["🏆 <b>Rank ladder</b> — based on your points in the CURRENT session\n"]
    for r in ranks:
        lines.append(f"{'▶ ' if r['key'] == mine else '• '}<b>{esc(r['name'])}</b> — {r['min_points']}+ points\n   {esc(r['description'])}")
    lines.append("\nRanks restart every session. Badges and lifetime milestones are permanent.")
    await tg.reply(update, "\n".join(lines), tg.kb([[("🏅 My achievements", "u:ach"), ("🏠 Menu", "u:menu")]]))


# ----------------------------------------------------------------- read-only views
def _status_emoji(st):
    return {"GREEN": "🟩", "HALF": "🟨", "RED": "🟥", "PENDING": "🟧", "HEALTH": "🟦", "HOLIDAY": "🩶", "EMPTY": "⬜"}[st]


async def profile(update, context):
    await _answer(update)
    conn, session, me = _context(update, context)
    if not me:
        return await tg.reply(update, _need_registration_text())
    if session is None:
        return await tg.reply(update, "No active session.")
    s = reports.get_summary(conn, session, me["id"], config.today())
    if s is None:
        return await tg.reply(update, "You are not enrolled in the current session. Use /register.")
    text = (f"👤 <b>{esc(me['display_name'])}</b> ({ppl.SCHOOL_LABELS[me['school_type']]})\n"
            f"{esc(reports.session_title(session))} · {reports.date_range_label(session)}\n\n"
            f"Rank: <b>{achievements.rank_for(achievements.list_ranks(conn), s.net_points)['name']}</b> · "
            f"Net points: <b>{s.net_points}</b>  (gross {s.gross_points} + milestones {s.bonus_points}{f" + admin adjustments {s.adjustment_total:+d}" if s.adjustment_total else ""} − penalties {s.penalty_total})\n"
            f"Verified study: <b>{fmt_minutes(s.verified_minutes)}</b> · avg {fmt_hours(s.avg_minutes)}/day\n"
            f"Streak: current <b>{s.current_streak}</b> · longest <b>{s.longest_streak}</b> · 🧊 freezes <b>{s.freeze_stock}</b>\n"
            f"Days: 🟩 {s.success_days} full · 🟨 {s.partial_days} partial · 🟥 {s.unsuccessful_days} failed · "
            f"🟦 {s.health_days} health\n"
            f"Reports: ✅ {s.approved_reports} approved · ⏳ {s.pending_reports} pending · "
            f"✏️ {s.correction_requests} need correction · ❓ {s.missing_reports} missing\n"
            f"Questions: Physics {s.physics_total} · Chemistry {s.chemistry_total} · Biology {s.biology_total}\n"
            f"Exercise: {s.exercise_total} sessions on {s.exercise_days} days")
    await tg.reply(update, text, tg.kb([[("🧮 Daily points", "u:points"), ("📅 History", "u:history")],
                                        [("🏅 Achievements", "u:ach"), ("🏠 Menu", "u:menu")]]))


async def points(update, context):
    await _answer(update)
    conn, session, me = _context(update, context)
    if not me or session is None:
        return await tg.reply(update, _need_registration_text())
    s = reports.get_summary(conn, session, me["id"], config.today())
    if s is None:
        return await tg.reply(update, "You are not enrolled in the current session.")
    rows = [(d, r) for d, r in sorted(s.days.items(), reverse=True) if r.points is not None or r.penalty]
    if not rows:
        return await tg.reply(update, "No approved days yet. Points appear after an admin approves your report.")
    out = ["🧮 <b>Your verified daily points</b> (latest first)\n"]
    for d, r in rows[:10]:
        p = r.points
        if p:
            out.append(f"<b>{d.strftime('%d %b')}</b>  {fmt_minutes(p.raw_minutes)} → study {p.study_points} + "
                       f"exercise {p.exercise_points} + subjects {p.subject_points} = <b>{p.gross}</b>"
                       + (f"  −{r.penalty} penalty" if r.penalty else ""))
        else:
            out.append(f"<b>{d.strftime('%d %b')}</b>  penalty −{r.penalty}")
    out.append(f"\nTotal: gross {s.gross_points} + milestone bonus {s.bonus_points}"
               + (f" {s.adjustment_total:+d} admin adjustments" if s.adjustment_total else "")
               + f" − penalties {s.penalty_total} = <b>{s.net_points}</b> net")
    await tg.reply(update, "\n".join(out), tg.kb([[("🏠 Menu", "u:menu")]]))


async def history(update, context):
    await _answer(update)
    conn, session, me = _context(update, context)
    if not me or session is None:
        return await tg.reply(update, _need_registration_text())
    s = reports.get_summary(conn, session, me["id"], config.today())
    if s is None:
        return await tg.reply(update, "You are not enrolled in the current session.")
    start, end = reports.session_range(session)
    last = min(end, config.today())
    cells = ["🧊" if s.days[d].frozen else _status_emoji(s.days[d].status) for d in scoring.daterange(start, last)]
    rows = ["".join(cells[i:i + 10]) for i in range(0, len(cells), 10)]
    text = ("📅 <b>Your history</b>\n" + "\n".join(f"Day {i * 10 + 1}-{min((i + 1) * 10, len(cells))}: {r}"
                                                  for i, r in enumerate(rows)) +
            "\n\n🟩 full  🟨 partial  🟥 failed  🟧 pending  🟦 health  🩶 holiday  ⬜ no record  🧊 streak frozen (the day itself still counts as missed)")
    await tg.reply(update, text, tg.kb([[("🏠 Menu", "u:menu")]]))


async def rules(update, context):
    await _answer(update)
    conn, session, _ = _context(update, context)
    if session is None:
        return await tg.reply(update, "No active session.")
    r = reports.rules_for_date(conn, session, config.today())
    policy = ("Hours count in full; a leftover within "
              f"{r.tolerance_minutes} min of the next hour counts as that hour."
              if r.rounding_policy == scoring.ROUND_TOLERANCE else "Only complete hours count (no tolerance).")
    text = (f"📜 <b>{esc(reports.session_title(session)).upper()} — Rules</b>\n\n"
            f"<b>Points per day</b>\n• {r.points_per_hour} point per study hour. {policy}\n"
            f"• Exercise: 1 point per session, max {r.max_exercise_points}/day\n"
            f"• {r.subject_point_value} point each for ≥{r.subject_min_questions} Physics / Chemistry / Biology questions\n\n"
            f"<b>Full green</b> (today's target): {r.full_green_minutes // 60}h"
            f"{' (with ' + str(r.tolerance_minutes) + ' min tolerance)' if r.tolerance_minutes and r.rounding_policy == scoring.ROUND_TOLERANCE else ''}\n\n"
            f"<b>Penalties</b>\n• Wasted day: −{r.penalty_wasted}\n"
            f"• Partial day (below threshold): " + (f"−{r.penalty_partial}" if r.apply_partial_penalty else "off") + "\n"
            f"• Health day: " + (f"−{r.penalty_health}" if r.health_penalty_confirmed else "recorded separately, no deduction") +
            f"\n• Missing report: the day is marked RED automatically (−{r.penalty_wasted}). A rejected report is also RED (−{r.penalty_wasted}), never doubled.\n"
            f"\n<b>Reports</b> for a day are accepted until <b>{reports.report_deadline_time(conn).strftime('%H:%M')} IST on the next day</b>. "
            "<b>Half green</b> days keep your streak alive; a red or missing day breaks it. Health-excused days and declared holidays never break it (and do not add to it).\n"
            "<b>Holidays</b> show grey and carry no penalty; approved reports still earn points.\n"
            f"\n<b>Streak Freeze</b>: every {db.get_setting(conn, 'freeze_every', '7')} eligible days in a row earns one. A freeze automatically saves your streak "
            "for ONE missed day; it never turns that day green, never removes its penalty, and cannot cover two days in a row. See /achievements.\n"
            "<b>Milestones</b> give bonus points for total study hours and streaks (they restart every session); lifetime milestones and badges are permanent. "
            "<b>Ranks</b> (/ranks) follow your points in the current session.\n"
            f"\n<b>Targets</b> are due by {session['target_deadline']} IST on the day they apply to.\n"
            "<b>Only admin-approved reports</b> count towards points and the leaderboard.")
    await tg.reply(update, text, tg.kb([[("🏠 Menu", "u:menu")]]))


# ----------------------------------------------------------------- step engine (targets + reports)
def _dur_parser(label):
    return lambda t, d: parse_duration(t)


def _count(label, maximum):
    return lambda t, d: parse_count(t, maximum, label)


def _text_opt(label, n):
    def parse(t, d):
        return "" if t.strip().lower() in ("-", "skip", "none", "no") else clean_text(t, n, label)
    return parse


REPORT_STEPS = [
    ("independent_minutes", "⏱ <b>Independent study time</b> today?\nExamples: 6:30, 6h30m, 6.5h, 390m (or 0)", _dur_parser("")),
    ("school_minutes", "🏫 <b>Actual school study time</b> today? (e.g. 2h, 90m or 0)", _dur_parser(""),
     lambda d: d["school_type"] != "school"),
    ("exercise_count", f"💪 How many <b>exercise sessions</b> did you do? (0-{scoring.MAX_EXERCISE_COUNT})",
     _count("Exercise count", scoring.MAX_EXERCISE_COUNT)),
    ("exercise_names", "💪 Which exercises? (e.g. pushups, running) or - to skip", _text_opt("Exercise names", 200),
     lambda d: d.get("exercise_count", 0) == 0),
    ("physics_q", "⚛️ <b>Physics</b> questions completed? (number)", _count("Physics questions", scoring.MAX_QUESTIONS)),
    ("chemistry_q", "🧪 <b>Chemistry</b> questions completed? (number)", _count("Chemistry questions", scoring.MAX_QUESTIONS)),
    ("biology_q", "🧬 <b>Biology</b> questions completed? (number)", _count("Biology questions", scoring.MAX_QUESTIONS)),
    ("notes", "📝 Any notes for the admins? (or - to skip)", _text_opt("Notes", 500)),
]
FLOWS = {"report": REPORT_STEPS}  # daily targets are a personal checklist now: see checklist_flow.py
CANCEL_KB = lambda: tg.kb([[("❌ Cancel", "flow:cancel")]])  # noqa: E731


def _next_index(flow, data, i):
    steps = FLOWS[flow]
    while i < len(steps) and len(steps[i]) > 3 and steps[i][3](data):
        data.setdefault(steps[i][0], 0 if steps[i][0] != "exercise_names" else "")
        i += 1
    return i


async def _ask(update, context):
    ud = context.user_data["flow"]
    key, prompt = FLOWS[ud["kind"]][ud["i"]][:2]
    await tg.reply(update, f"{prompt}\n<i>Step {ud['i'] + 1}/{len(FLOWS[ud['kind']])} · /cancel to stop</i>", CANCEL_KB())


async def _begin(update, context, kind):
    await _answer(update)
    if update.effective_chat.type != "private":
        name = context.bot.username
        await tg.reply(update, "🔒 Please use targets and reports in a private chat with me."
                       + (f"\n👉 https://t.me/{name}?start=menu" if name else ""))
        return ConversationHandler.END
    conn, session, me = _context(update, context)
    if not me:
        await tg.reply(update, _need_registration_text())
        return ConversationHandler.END
    if session is None or not ppl.is_member(conn, session["id"], me["id"]):
        await tg.reply(update, "You are not enrolled in the current session. Send /register.")
        return ConversationHandler.END
    today = config.today()
    start, end = reports.session_range(session)
    days = reports.open_report_dates(conn, session, participant_id=me["id"])  # today, yesterday until the deadline, + reports returned for correction
    word = "report"
    days = [d for d in days if start <= d <= end]
    if not days:
        await tg.reply(update, "There is no date open for reports right now (the deadline for yesterday's report has passed).")
        return ConversationHandler.END
    context.user_data["flow"] = {"kind": kind, "data": {"school_type": me["school_type"]}, "i": 0}
    buttons = [(d.strftime("%a %d %b") + (" (today)" if d == today else ""), f"fd:{d.isoformat()}") for d in days]
    if kind == "report":  # mark dates that are only open because an admin returned the report
        returned = {r["report_date"] for r in conn.execute("SELECT report_date FROM daily_reports WHERE participant_id=? AND session_id=? AND status='correction_requested'", (me["id"], session["id"]))}
        buttons = [(label + " ✏️ correction", cb) if cb[3:] in returned else (label, cb) for label, cb in buttons]
    await tg.reply(update, f"Which date is this {word} for?", tg.kb([buttons, [("❌ Cancel", "flow:cancel")]]))
    return PICK_DATE


async def begin_report(update, context):
    return await _begin(update, context, "report")


async def pick_date(update, context):
    q = update.callback_query
    await tg.safe_answer(q)
    ud = context.user_data.get("flow")
    if not ud:
        return ConversationHandler.END
    try:
        ud["date"] = reports.parse_date(q.data.split(":", 1)[1])
    except ValidationError:
        return PICK_DATE
    ud["i"] = _next_index(ud["kind"], ud["data"], 0)
    await tg.safe_edit(q, f"📅 Date: <b>{ud['date'].strftime('%A %d %b %Y')}</b>")
    await _ask(update, context)
    return STEPS


async def on_step(update, context):
    ud = context.user_data.get("flow")
    if not ud:
        return ConversationHandler.END
    steps = FLOWS[ud["kind"]]
    key, _, parser = steps[ud["i"]][:3]
    try:
        value = parser(update.effective_message.text or "", ud["data"])
    except ValidationError as e:
        await tg.reply(update, f"⚠️ {esc(e)}\nPlease try again.", CANCEL_KB())
        return STEPS
    ud["data"][key] = value
    ud["i"] = _next_index(ud["kind"], ud["data"], ud["i"] + 1)
    if ud["i"] < len(steps):
        await _ask(update, context)
        return STEPS
    await tg.reply(update, _summary(ud, provisional=False), tg.kb([[("✅ Submit", "flow:ok"), ("❌ Cancel", "flow:cancel")]]))
    return CONFIRM


def _summary(ud, provisional=True):
    d, day = ud["data"], ud["date"].strftime("%a %d %b %Y")
    return (f"📝 <b>Report for {day}</b>\nIndependent: {fmt_minutes(d['independent_minutes'])}"
            + (f" · School: {fmt_minutes(d['school_minutes'])}" if d["school_type"] == "school" else "") +
            f"\nExercise: {d['exercise_count']}" + (f" ({esc(d['exercise_names'])})" if d.get("exercise_names") else "") +
            f"\nPhysics {d['physics_q']} · Chemistry {d['chemistry_q']} · Biology {d['biology_q']}"
            + (f"\nNotes: {esc(d['notes'])}" if d.get("notes") else "") + "\n\nSubmit?")


def _saved_report_matches(conn, me, session, ud, data):
    """After a database failure: True = the report IS stored exactly as entered, False = it is not, None = cannot tell."""
    try:
        clean = reports.validate_report_fields(data, me)
        row = reports.get_report(conn, me["id"], session["id"], ud["date"])
    except (dbconn.DatabaseUnavailable, ValidationError):
        return None
    if row is None:
        return False
    same = all(row[k] == clean[k] for k in ("independent_minutes", "school_minutes", "exercise_count", "exercise_names", "physics_q",
                                            "chemistry_q", "biology_q", "notes"))
    return same and row["status"] in ("pending", "approved")


def _outage_message(kind, day, verdict):
    what = "report" if kind == "report" else "targets"
    cmd = "/report" if kind == "report" else "/target"
    when = day.strftime("%d %b")
    if verdict is True:
        return (f"✅ <b>Saved.</b> The database was slow to answer, but your {what} for {when} <b>is stored</b>. "
                "You do not need to send it again.")
    if verdict is False:
        return (f"❌ <b>NOT saved.</b> The database was unavailable, so your {what} for {when} was <b>not stored</b>. "
                f"Press <b>Try again</b> (or send {cmd} later). Sending it again is safe — it never creates a duplicate.")
    return (f"⚠️ <b>Could not confirm.</b> The database stopped answering, so I can't tell whether your {what} for {when} was saved. "
            f"Open /history to check. If it is not there, press <b>Try again</b>. Sending it again is safe — it never creates a duplicate.")


async def confirm(update, context):
    q = update.callback_query
    await tg.safe_answer(q)
    ud = context.user_data.pop("flow", None)
    if not ud:
        await tg.safe_edit(q, "This form has expired. Start again from /menu.")
        return ConversationHandler.END
    if not tg.limiter.allow(("submit", update.effective_user.id), 2):  # double-tap protection: ignore the press but KEEP the form
        context.user_data["flow"] = ud
        return CONFIRM
    conn = tg.conn_of(context)
    session = me = None
    uid = update.effective_user.id
    data = {k: v for k, v in ud["data"].items() if k != "school_type"}
    try:
        _, session, me = _context(update, context)
        if session is None or me is None:
            raise ValidationError("You are not registered for an active session.")
        if ud["kind"] == "report":
            rep = reports.submit_report(conn, me, session, ud["date"], data, uid)  # identity re-checked server-side
            pts = reports.provisional_points(rep, session)
            await tg.safe_edit(q, (
                f"✅ <b>Report received</b> for {ud['date'].strftime('%d %b')}.\n\n{esc(pts.breakdown())}\n\n"
                "⏳ These points are <b>provisional</b> — the score stays pending until an admin approves your report."),
                tg.kb([[("🏠 Menu", "u:menu")]]))
    except ValidationError as e:
        await tg.safe_edit(q, f"⚠️ {esc(e)}", tg.kb([[("🏠 Menu", "u:menu")]]))
    except dbconn.DatabaseUnavailable as e:
        log.warning("Database unavailable while saving a %s: %s", ud["kind"], e)
        verdict = None
        if me is not None and session is not None:
            verdict = _saved_report_matches(conn, me, session, ud, data)  # asks the database again: was it saved after all?
        text = _outage_message(ud["kind"], ud["date"], verdict)
        if verdict is True:
            await tg.safe_edit(q, text, tg.kb([[("🏠 Menu", "u:menu")]]))
        else:
            context.user_data["flow"] = ud  # keep the answers so "Try again" needs no re-typing
            tg.limiter.reset(("submit", update.effective_user.id))  # a failed save must not block the immediate retry
            await tg.safe_edit(q, text, tg.kb([[("🔁 Try again", "flow:ok"), ("❌ Cancel", "flow:cancel")]]))
            return CONFIRM
    return ConversationHandler.END


async def cancel(update, context):
    context.user_data.pop("flow", None)
    if update.callback_query:
        await tg.safe_answer(update.callback_query, "Cancelled")
        await tg.safe_edit(update.callback_query, "❌ Cancelled.", tg.kb([[("🏠 Menu", "u:menu")]]))
    else:
        await tg.reply(update, "❌ Cancelled.", tg.kb([[("🏠 Menu", "u:menu")]]))
    return ConversationHandler.END


async def timed_out(update, context):
    context.user_data.pop("flow", None)
    try:
        await tg.reply(update, "⌛ That form timed out. Start again from /menu.")
    except Exception:  # noqa: BLE001 - the timeout notice is best effort
        pass
    return ConversationHandler.END


async def stale_button(update, context):
    """A form/button from an old message: tell the user instead of failing silently."""
    await tg.safe_answer(update.callback_query, "This button has expired. Open /menu again.", show_alert=True)


def build_handlers():
    private_text = filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE
    conv = ConversationHandler(
        entry_points=[CommandHandler("report", begin_report), CallbackQueryHandler(begin_report, pattern=r"^u:report$")],
        states={
            PICK_DATE: [CallbackQueryHandler(pick_date, pattern=r"^fd:\d{4}-\d{2}-\d{2}$")],
            STEPS: [MessageHandler(private_text, on_step)],
            CONFIRM: [CallbackQueryHandler(confirm, pattern=r"^flow:ok$")],
            ConversationHandler.TIMEOUT: [MessageHandler(filters.ALL, timed_out), CallbackQueryHandler(timed_out)],
        },
        fallbacks=[CommandHandler("cancel", cancel), CallbackQueryHandler(cancel, pattern=r"^flow:cancel$"),
                   CommandHandler(["start", "menu"], cancel)],
        conversation_timeout=900, allow_reentry=True, name="forms", persistent=False)
    return [
        *checklist_flow.handlers(),
        conv,
        CommandHandler("start", start), CommandHandler("menu", menu), CommandHandler("register", register_cmd),
        CommandHandler("rename", rename_cmd), CommandHandler("profile", profile), CommandHandler("points", points),
        CommandHandler("history", history), CommandHandler("rules", rules),
        CommandHandler("achievements", achievements_cmd), CommandHandler("ranks", ranks_cmd),
        CallbackQueryHandler(achievements_cmd, pattern=r"^u:ach$"), CallbackQueryHandler(ranks_cmd, pattern=r"^u:ranks$"),
        CallbackQueryHandler(menu, pattern=r"^u:menu$"), CallbackQueryHandler(profile, pattern=r"^u:profile$"),
        CallbackQueryHandler(points, pattern=r"^u:points$"), CallbackQueryHandler(history, pattern=r"^u:history$"),
        CallbackQueryHandler(rules, pattern=r"^u:rules$"), CallbackQueryHandler(register_choice, pattern=r"^reg:"),
        CallbackQueryHandler(stale_button, pattern=r"^(fd|flow):"),
    ]
