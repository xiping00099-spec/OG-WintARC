"""
checklist_flow.py - Telegram side of the personal daily target checklist.

/target       build a checklist task by task (or send a target image, or both) -> preview -> confirm
/mytargets    today's (and tomorrow's) checklist with tick buttons and the completion percentage
/targethistory  the last days at a glance

The conversation holds only an unconfirmed DRAFT in memory; nothing is saved until the participant confirms, and the saved list
lives in the database. All rules (deadlines, limits, validation, separation from scoring) are in targets.py / media.py.
"""
import io
import logging
from datetime import date

from telegram.ext import (CallbackQueryHandler, CommandHandler, ConversationHandler, MessageHandler, filters)

import config
import dbconn
import media
import participants as ppl
import reports
import targets
import tg
from utils import ValidationError, esc

log = logging.getLogger(__name__)

T_DATE, T_EXISTING, T_TASKS, T_PREVIEW = range(10, 14)
MY_TARGETS_BTN = ("📋 My targets", "u:mytargets")


def _P():
    import participant  # lazy: participant.py registers these handlers, so importing it at module level would be circular
    return participant


async def _answer(update, text=None, alert=False):
    if update.callback_query:
        await tg.safe_answer(update.callback_query, text, alert)


def _bar(pct, width=10):
    filled = round(width * pct / 100)
    return "▰" * filled + "▱" * (width - filled)


def _list_text(view, heading=None):
    day = view["date"].strftime("%a %d %b")
    lines = [heading or f"🎯 <b>Targets for {day}</b>"]
    for n, it in enumerate(view["items"], 1):
        lines.append(f"{'☑' if it['done'] else '☐'} {n}. {esc(it['text'])}")
    if view["total"]:
        lines.append(f"\n{_bar(view['pct'])} <b>{view['pct']}%</b> · {view['done']}/{view['total']} done")
    if view["media"] is not None:
        lines.append("🖼 Target image attached")
    if view["late"]:
        lines.append("⏰ Set after the target deadline")
    return "\n".join(lines)


# ----------------------------------------------------------------- building a checklist
def _draft(context):
    return context.user_data.get("chk")


def _draft_text(d):
    day = d["date"].strftime("%a %d %b")
    lines = [f"📝 <b>Targets for {day}</b>"]
    lines += [f"{n}. {esc(t)}" for n, t in enumerate(d["items"], 1)] or ["<i>No tasks yet</i>"]
    if d["image"] not in (None, "none"):
        lines.append("🖼 Target image attached")
    return "\n".join(lines)


def _draft_keyboard(d):
    rows = [[("➕ Add another", "tg:add"), ("✅ Finish", "tg:fin")]]
    extra = []
    if d["items"]:
        extra.append(("↩ Remove last", "tg:undo"))
    if d["image"] not in (None, "none"):
        extra.append(("🗑 Remove image", "tg:rmimg"))
    if extra:
        rows.append(extra)
    rows.append([("✖ Cancel", "tg:cancel")])
    return tg.kb(rows)


async def begin(update, context):
    await _answer(update)
    P = _P()
    if update.effective_chat.type != "private":
        name = context.bot.username
        await tg.reply(update, "🔒 Please set targets in a private chat with me." + (f"\n👉 https://t.me/{name}?start=menu" if name else ""))
        return ConversationHandler.END
    conn, session, me = P._context(update, context)
    if not me:
        await tg.reply(update, P._need_registration_text())
        return ConversationHandler.END
    if session is None or not ppl.is_member(conn, session["id"], me["id"]):
        await tg.reply(update, "You are not enrolled in the current session. Send /register.")
        return ConversationHandler.END
    days = targets.open_dates(session)
    if not days:
        await tg.reply(update, "The session isn't running on those dates.")
        return ConversationHandler.END
    context.user_data.pop("chk", None)
    today = config.today()
    buttons = [(d.strftime("%a %d %b") + (" (today)" if d == today else ""), f"tg:d:{d.isoformat()}") for d in days]
    await tg.reply(update, "🎯 <b>Daily targets</b>\nWhich day are the targets for?\n"
                           f"<i>You can edit a day's targets until {session['target_deadline']} IST on that day.</i>",
                   tg.kb([buttons, [("✖ Cancel", "tg:cancel")]]))
    return T_DATE


async def pick_date(update, context):
    await _answer(update)
    P = _P()
    q = update.callback_query
    conn, session, me = P._context(update, context)
    d = date.fromisoformat(q.data.split(":", 2)[2])
    if session is None or me is None or d not in targets.open_dates(session):
        await tg.safe_edit(q, "That day is not available right now.", tg.kb([[("🏠 Menu", "u:menu")]]))
        return ConversationHandler.END
    view = targets.get_view(conn, me["id"], session["id"], d, include_hidden=True)
    context.user_data["chk"] = {"date": d, "items": [], "image": None, "existing": view}
    if view is not None and view["hidden"]:
        await tg.safe_edit(q, "An admin has hidden that day's targets. Please contact an admin.", tg.kb([[("🏠 Menu", "u:menu")]]))
        return ConversationHandler.END
    if view is not None and not targets.is_editable(session, d):
        await tg.safe_edit(q, _list_text(view) + f"\n\n🔒 The target deadline ({session['target_deadline']} IST) has passed, so this list can no longer be edited.",
                           tg.kb([[MY_TARGETS_BTN, ("🏠 Menu", "u:menu")]]))
        return ConversationHandler.END
    if view is not None:
        await tg.safe_edit(q, _list_text(view) + "\n\nWhat would you like to do?",
                           tg.kb([[("✏️ Edit this list", "tg:edit"), ("🆕 Start over", "tg:fresh")], [("✖ Close", "tg:cancel")]]))
        return T_EXISTING
    return await _ask_first(q, context)


async def _ask_first(q, context):
    d = context.user_data["chk"]
    await tg.safe_edit(q, f"📝 <b>Targets for {d['date'].strftime('%a %d %b')}</b>\n\nSend your <b>first task</b> as a message (one message = one task).\n"
                          "You can also send a <b>picture</b> of your plan, instead of tasks or together with them.", tg.kb([[("✖ Cancel", "tg:cancel")]]))
    return T_TASKS


async def existing_choice(update, context):
    await _answer(update)
    q, d = update.callback_query, _draft(context)
    if d is None:
        return await timed_out(update, context)
    view = d["existing"]
    if q.data == "tg:edit":
        d["items"] = [i["text"] for i in view["items"]]
        d["image"] = "keep" if view["media"] is not None else None
    else:
        d["items"], d["image"] = [], None
    await tg.safe_edit(q, _draft_text(d) + "\n\nSend the next task, or choose below.", _draft_keyboard(d))
    return T_TASKS


async def on_task(update, context):
    d = _draft(context)
    if d is None:
        return await timed_out(update, context)
    conn = tg.conn_of(context)
    try:
        task = targets.clean_item(update.effective_message.text)
        if len(d["items"]) >= targets.max_items(conn):
            raise ValidationError(f"That's the limit of {targets.max_items(conn)} tasks for a day. Tap Finish, or remove one.")
        if task.casefold() not in {t.casefold() for t in d["items"]}:
            d["items"].append(task)
    except ValidationError as e:
        await tg.reply(update, f"⚠️ {esc(e)}")
        return T_TASKS
    await tg.reply(update, _draft_text(d) + "\n\nTask added. Send the next one, or choose:", _draft_keyboard(d))
    return T_TASKS


async def on_image(update, context):
    d = _draft(context)
    if d is None:
        return await timed_out(update, context)
    msg = update.effective_message
    try:
        if msg.photo:
            att = msg.photo[-1]
        elif msg.document and (msg.document.mime_type or "").startswith("image/"):
            att = msg.document
        else:
            raise ValidationError("Please send a JPEG, PNG or WebP picture.")
        if att.file_size and att.file_size > media.MAX_UPLOAD_BYTES:
            raise ValidationError(f"That image is too large. Please send one under {media.MAX_UPLOAD_BYTES // 1024 // 1024} MB.")
        f = await context.bot.get_file(att.file_id)
        raw = bytes(await f.download_as_bytearray())
        d["image"] = media.process_image(raw)
    except ValidationError as e:
        await tg.reply(update, f"⚠️ {esc(e)}")
        return T_TASKS
    except Exception:  # noqa: BLE001 - a failed download must never crash the conversation
        log.exception("Could not download the target image")
        await tg.reply(update, "⚠️ I couldn't download that picture. Please try again.")
        return T_TASKS
    await tg.reply(update, _draft_text(d) + "\n\nPicture received. Send more tasks, or choose:", _draft_keyboard(d))
    return T_TASKS


async def tasks_button(update, context):
    await _answer(update)
    q, d = update.callback_query, _draft(context)
    if d is None:
        return await timed_out(update, context)
    action = q.data.split(":")[1]
    if action == "add":
        await tg.safe_edit(q, _draft_text(d) + "\n\n✍️ Send the next task as a message.", _draft_keyboard(d))
        return T_TASKS
    if action == "undo" and d["items"]:
        d["items"].pop()
    elif action == "rmimg":
        d["image"] = "none" if d["image"] == "keep" else None
    elif action == "fin":
        if not d["items"] and d["image"] in (None, "none"):
            await tg.safe_edit(q, "Please add at least one task or a target image first.\n\n" + _draft_text(d), _draft_keyboard(d))
            return T_TASKS
        return await _preview(update, context)
    await tg.safe_edit(q, _draft_text(d) + "\n\nSend the next task, or choose:", _draft_keyboard(d))
    return T_TASKS


async def _preview(update, context):
    q, d = update.callback_query, _draft(context)
    conn = tg.conn_of(context)
    if isinstance(d["image"], media.Processed):
        await context.bot.send_photo(q.message.chat_id, photo=io.BytesIO(d["image"].data), caption="🖼 Your target image")
    elif d["image"] == "keep" and d["existing"] is not None and d["existing"]["media"] is not None:
        await context.bot.send_photo(q.message.chat_id, photo=io.BytesIO(media.decode(d["existing"]["media"])), caption="🖼 Your target image")
    await tg.safe_edit(q, "👀 <b>Preview</b>\n\n" + _draft_text(d) + "\n\nSave these targets?",
                       tg.kb([[("✅ Confirm", "tg:ok"), ("✏️ Keep editing", "tg:more")], [("✖ Cancel", "tg:cancel")]]))
    return T_PREVIEW


async def preview_button(update, context):
    await _answer(update)
    P = _P()
    q, d = update.callback_query, _draft(context)
    if d is None:
        return await timed_out(update, context)
    if q.data == "tg:more":
        await tg.safe_edit(q, _draft_text(d) + "\n\nSend the next task, or choose:", _draft_keyboard(d))
        return T_TASKS
    conn, session, me = P._context(update, context)
    try:
        image = targets.KEEP if d["image"] == "keep" else (None if d["image"] in (None, "none") else d["image"])
        view = targets.save_list(conn, me, session, d["date"], d["items"], image=image)
        context.user_data.pop("chk", None)
        await tg.safe_edit(q, _list_text(view, f"✅ <b>Targets saved for {d['date'].strftime('%a %d %b')}</b>")
                           + f"\n\nYou can edit them until {session['target_deadline']} IST on that day. Tick tasks off as you go with /mytargets.",
                           tg.kb([[MY_TARGETS_BTN, ("🏠 Menu", "u:menu")]]))
    except ValidationError as e:
        context.user_data.pop("chk", None)
        await tg.safe_edit(q, f"⚠️ {esc(e)}", tg.kb([[("🏠 Menu", "u:menu")]]))
    except dbconn.DatabaseUnavailable:
        log.warning("Database unavailable while saving targets")
        await tg.safe_edit(q, "⚠️ The database is temporarily unreachable, so I couldn't save your targets. Your draft is kept: tap Confirm again in a moment.",
                           tg.kb([[("✅ Confirm", "tg:ok"), ("✖ Cancel", "tg:cancel")]]))
        return T_PREVIEW
    return ConversationHandler.END


async def cancel(update, context):
    await _answer(update)
    context.user_data.pop("chk", None)
    text = "❌ Cancelled. Nothing was saved."
    if update.callback_query:
        await tg.safe_edit(update.callback_query, text, tg.kb([[("🏠 Menu", "u:menu")]]))
    else:
        await tg.reply(update, text, tg.kb([[("🏠 Menu", "u:menu")]]))
    return ConversationHandler.END


async def timed_out(update, context):
    context.user_data.pop("chk", None)
    text = "⌛ That took too long, so I closed the draft. Send /target to start again."
    if update.callback_query:
        await tg.safe_answer(update.callback_query)
        await tg.safe_edit(update.callback_query, text, tg.kb([[("🏠 Menu", "u:menu")]]))
    elif update.effective_message:
        await tg.reply(update, text)
    return ConversationHandler.END


# ----------------------------------------------------------------- ticking tasks, history
def _checklist_message(conn, session, me, now=None):
    today = (now or config.now()).date()
    parts, rows = [], []
    for d in targets.open_dates(session, now):
        v = targets.get_view(conn, me["id"], session["id"], d)
        if v is None:
            continue
        tomorrow = d > today
        parts.append(_list_text(v, f"📋 <b>{'Tomorrow (you can tick tasks from that day)' if tomorrow else 'Today'}</b>"))
        for n, it in enumerate(v["items"], 1):
            if not tomorrow:
                rows.append([(f"{'☑' if it['done'] else '☐'} {n}. {it['text'][:34]}", f"tt:{it['id']}")])
        if v["media"] is not None:
            rows.append([("🖼 View target image", f"tv:{v['list']['id']}")])
    if not parts:
        return ("You haven't set any targets for today. Send /target to create your checklist.", tg.kb([[("🎯 Set targets", "u:target"), ("🏠 Menu", "u:menu")]]))
    rows.append([("🏠 Menu", "u:menu")])
    return "\n\n".join(parts) + "\n\n<i>Tap a task to tick it off or undo it. This is just for you: it doesn't change points or streaks.</i>", tg.kb(rows)


async def mytargets(update, context):
    await _answer(update)
    P = _P()
    conn, session, me = P._context(update, context)
    if not me or session is None or not ppl.is_member(conn, session["id"], me["id"]):
        return await tg.reply(update, P._need_registration_text())
    text, kb = _checklist_message(conn, session, me)
    if update.callback_query:
        await tg.safe_edit(update.callback_query, text, kb)
    else:
        await tg.reply(update, text, kb)


async def toggle(update, context):
    P = _P()
    conn, session, me = P._context(update, context)
    q = update.callback_query
    try:
        if not me or session is None:
            raise ValidationError("You are not registered in this session.")
        targets.toggle_item(conn, me["id"], int(q.data.split(":")[1]))
    except ValidationError as e:
        await tg.safe_answer(q, str(e), True)
        return
    await tg.safe_answer(q)
    text, kb = _checklist_message(conn, session, me)
    await tg.safe_edit(q, text, kb)


async def view_image(update, context):
    P = _P()
    conn, session, me = P._context(update, context)
    q = update.callback_query
    row = conn.execute("SELECT * FROM target_lists WHERE id=?", (int(q.data.split(":")[1]),)).fetchone()
    m = media.get_by_id(conn, row["media_id"]) if row else None
    if not me or row is None or row["participant_id"] != me["id"] or m is None:
        return await tg.safe_answer(q, "Image not found.", True)
    await tg.safe_answer(q)
    await context.bot.send_photo(q.message.chat_id, photo=io.BytesIO(media.decode(m)), caption=f"🖼 Target image for {date.fromisoformat(row['target_date']):%d %b}")


async def targethistory(update, context):
    await _answer(update)
    P = _P()
    conn, session, me = P._context(update, context)
    if not me or session is None:
        return await tg.reply(update, P._need_registration_text())
    hist = targets.history(conn, me["id"], session["id"], limit=10)
    if not hist:
        return await tg.reply(update, "No targets yet. Send /target to set today's.", tg.kb([[("🎯 Set targets", "u:target")]]))
    lines = ["📚 <b>Your recent targets</b>\n"]
    for h in hist:
        v, old = h["checklist"], h["legacy"]
        if v is not None:
            tail = f"{v['done']}/{v['total']} done ({v['pct']}%)" if v["total"] else "picture only"
            lines.append(f"• {h['date']:%a %d %b} — {tail}" + (" 🖼" if v["media"] is not None else ""))
        elif old is not None:
            lines.append(f"• {h['date']:%a %d %b} — earlier plan: study {old['planned_minutes'] // 60}h{old['planned_minutes'] % 60:02d}m")
    await tg.reply(update, "\n".join(lines) + "\n\nThe website shows the full lists on your profile.", tg.kb([[MY_TARGETS_BTN, ("🏠 Menu", "u:menu")]]))


def handlers():
    private_text = filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE
    private_image = (filters.PHOTO | filters.Document.IMAGE) & filters.ChatType.PRIVATE
    conv = ConversationHandler(
        entry_points=[CommandHandler("target", begin), CallbackQueryHandler(begin, pattern=r"^u:target$")],
        states={
            T_DATE: [CallbackQueryHandler(pick_date, pattern=r"^tg:d:\d{4}-\d{2}-\d{2}$")],
            T_EXISTING: [CallbackQueryHandler(existing_choice, pattern=r"^tg:(edit|fresh)$")],
            T_TASKS: [MessageHandler(private_text, on_task), MessageHandler(private_image, on_image),
                      CallbackQueryHandler(tasks_button, pattern=r"^tg:(add|fin|undo|rmimg)$")],
            T_PREVIEW: [CallbackQueryHandler(preview_button, pattern=r"^tg:(ok|more)$")],
            ConversationHandler.TIMEOUT: [MessageHandler(filters.ALL, timed_out), CallbackQueryHandler(timed_out)],
        },
        fallbacks=[CommandHandler("cancel", cancel), CallbackQueryHandler(cancel, pattern=r"^tg:cancel$"), CommandHandler(["start", "menu"], cancel)],
        conversation_timeout=1800, allow_reentry=True, name="target_checklist", persistent=False)
    return [conv, CommandHandler("mytargets", mytargets), CommandHandler("targethistory", targethistory),
            CallbackQueryHandler(mytargets, pattern=r"^u:mytargets$"), CallbackQueryHandler(toggle, pattern=r"^tt:\d+$"),
            CallbackQueryHandler(view_image, pattern=r"^tv:\d+$")]
