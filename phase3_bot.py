"""
phase3_bot.py - Telegram side of Phase 3: profile photos (/photo, /removephoto) and the admin /announce command.

Photo safety: a photo only becomes a profile picture right after the person sent /photo (a 5-minute window). A picture sent at any
other time - for instance during the /target checklist flow - is never treated as an avatar.
"""
import io
import logging
import time
from datetime import date

from telegram.ext import CommandHandler, MessageHandler, filters

import announcements as ann
import config
import database as db
import media
import participants as ppl
import photos
import reports
import tg
import webauth
from utils import ValidationError, esc

log = logging.getLogger("winter_arc")
WINDOW_SECONDS = 300
KEY = "await_avatar_until"


def _me(update, context):
    conn = tg.conn_of(context)
    return conn, ppl.refresh_username(conn, update.effective_user)


# ------------------------------------------------------------------ participant: photo
async def photo_cmd(update, context):
    if update.effective_chat.type != "private":
        return await tg.reply(update, "Please send /photo to me in a private chat.")
    conn, me = _me(update, context)
    if me is None:
        return await tg.reply(update, "You are not registered yet. Send /register first.")
    context.user_data[KEY] = time.time() + WINDOW_SECONDS
    has = photos.current(conn, me["id"]) is not None
    await tg.reply(update, "📸 <b>Profile photo</b>\nSend me ONE picture now (as a photo, or as a file for full quality) within 5 minutes.\n"
                           "It is cropped to a square and shown on the website and in group announcements."
                   + ("\nYou already have a photo; a new one replaces it. /removephoto deletes it." if has else "")
                   + "\n\nChanged your mind? Just ignore this; the request expires by itself.")


async def on_image(update, context):
    until = context.user_data.get(KEY)
    if not until:
        return                                  # not waiting for a profile photo: leave the picture to other handlers
    if time.time() > until:
        context.user_data.pop(KEY, None)
        return await tg.reply(update, "⌛ That took too long. Send /photo again, then the picture.")
    conn, me = _me(update, context)
    msg = update.effective_message
    try:
        if me is None:
            raise ValidationError("You are not registered yet.")
        att = msg.photo[-1] if msg.photo else msg.document
        if att.file_size and att.file_size > media.MAX_UPLOAD_BYTES:
            raise ValidationError(f"That image is too large. Please send one under {media.MAX_UPLOAD_BYTES // 1024 // 1024} MB.")
        f = await context.bot.get_file(att.file_id)
        raw = bytes(await f.download_as_bytearray())
        photos.set_photo(conn, me, raw, "telegram", actor_id=update.effective_user.id)
    except ValidationError as e:
        return await tg.reply(update, f"⚠️ {esc(e)}\nSend another picture within the 5 minutes, or send /photo again.")
    except Exception:  # noqa: BLE001 - a failed download or save must never crash the bot
        log.exception("Could not save the profile photo")
        return await tg.reply(update, "⚠️ I couldn't save that picture. Please try again.")
    context.user_data.pop(KEY, None)
    await tg.reply(update, "✅ Profile photo updated. It now appears on the website and in announcements.")


async def removephoto_cmd(update, context):
    conn, me = _me(update, context)
    target, actor = me, update.effective_user.id
    if context.args and tg.is_admin(context, actor):          # an admin can remove somebody's photo: /removephoto <participant id>
        target = ppl.get(conn, int(context.args[0])) if context.args[0].isdigit() else None
        if target is None:
            return await tg.reply(update, "No participant with that ID.")
    if target is None:
        return await tg.reply(update, "You are not registered yet.")
    done = photos.remove_photo(conn, target, "admin" if target is not me else "telegram", actor)
    await tg.reply(update, "🗑 Photo removed." if done else "There is no profile photo to remove.")


async def weblogin_cmd(update, context):
    """Private chat only: a one-time link that logs the participant in to the website (see webauth.py for the security rules)."""
    if update.effective_chat.type != "private":
        return await tg.reply(update, "For your safety, ask for the login link in a private chat with me.")
    conn, me = _me(update, context)
    if me is None or not me["is_active"]:
        return await tg.reply(update, "You are not registered yet. Send /register first.")
    base = (tg.cfg_of(context).public_url or "").rstrip("/")
    if not base:
        return await tg.reply(update, "The website address is not configured yet (PUBLIC_URL), so I can't create a login link. Please tell an admin.")
    try:
        raw = webauth.create_login_token(conn, me["id"])
    except ValidationError as e:
        return await tg.reply(update, f"⚠️ {esc(e)}")
    minutes = db.get_setting(conn, "web_login_minutes", "10")
    await tg.reply(update, f"🔐 <b>Your login link</b>\n{base}/login?t={raw}\n\nIt works <b>once</b> and expires in {esc(minutes)} minutes. "
                           "Do not forward it: anyone who opens it can act as you on the website. Opening it shows a Log in button.")


# ------------------------------------------------------------------ admin: /announce
HELP = ("📣 <b>Announcements</b>\n"
        "/announce status — what is on, where, what is queued\n"
        "/announce here — use THIS group for announcements (send it inside the group)\n"
        "/announce on | off — switch automatic announcements\n"
        "/announce preview daily|weekly|session|achievements — send the picture to you only\n"
        "/announce redo daily|weekly|session|achievements [YYYY-MM-DD] — regenerate with current data and post again\n"
        "/announce retry — requeue announcements that failed\n"
        "/announce set daily|weekly|session|achievements on|off — choose which kinds are posted\n"
        "/announce time daily|weekly HH:MM — when they are posted (IST; never before the report deadline)")
KIND_WORDS = {"daily": "daily_top5", "weekly": "weekly_top5", "session": "session_report", "achievements": "achievements"}
FLAG_KEYS = {"daily": "announce_daily_enabled", "weekly": "announce_weekly_enabled", "session": "announce_session_enabled",
             "achievements": "announce_achievements_enabled"}


def _status_text(conn) -> str:
    st = ann.status(conn)
    counts = ", ".join(f"{v} {k}" for k, v in sorted(st["counts"].items())) or "nothing yet"
    kinds = " · ".join(f"{w} {'✅' if db.get_setting(conn, k, '1') == '1' else '⏸'}" for w, k in FLAG_KEYS.items())
    lines = [f"📣 <b>Announcements are {'ON' if st['enabled'] else 'OFF'}</b>",
             f"Group: <code>{st['chat_id']}</code>" if st["chat_id"] else "Group: <b>not set</b> — send /announce here inside the group",
             f"Posts: {kinds}",
             f"Times (IST): daily {db.get_setting(conn, 'announce_daily_time')} · weekly {db.get_setting(conn, 'announce_weekly_time')}",
             f"Only results from {st['from']} onward are announced.", f"Queue: {counts}"]
    if st["last_sent"]:
        lines.append(f"Last sent: {esc(st['last_sent']['title'])} ({st['last_sent']['sent_at']})")
    for p in st["problems"]:
        lines.append(f"⚠️ {esc(p['title'])}: attempt {p['attempts']} — <code>{esc((p['last_error'] or '')[:120])}</code>")
    return "\n".join(lines)


async def announce_cmd(update, context):
    user, chat = update.effective_user, update.effective_chat
    if user is None or not tg.is_admin(context, user.id):
        if chat is not None and chat.type == "private":
            await tg.reply(update, "⛔ This command is for admins only.")
        return                                                  # silent in groups
    conn = tg.conn_of(context)
    args = [a.lower() for a in (context.args or [])]
    if args[:1] == ["here"]:
        if chat.type == "private":
            return await tg.reply(update, "Send <code>/announce here</code> inside the group that should receive the announcements "
                                          "(the bot must be a member and allowed to post).")
        ann.set_chat(conn, chat.id, user.id)
        return await tg.reply(update, f"✅ This group (<code>{chat.id}</code>) will receive announcements once they are switched on.\n"
                                      "Continue in a private chat with me: /announce status")
    if chat.type != "private":
        return await tg.reply(update, "🔒 Please use the other /announce commands in a private chat with me.")
    session = db.get_active_session(conn)
    if not args or args[0] == "status":
        return await tg.reply(update, _status_text(conn) + "\n\n/announce help")
    cmd = args[0]
    if cmd == "help":
        return await tg.reply(update, HELP)
    if cmd in ("on", "off"):
        if cmd == "on" and ann.chat_id(conn) is None:
            return await tg.reply(update, "Choose the group first: send <code>/announce here</code> inside it.")
        ann.set_enabled(conn, cmd == "on", user.id)
        note = f"\nOnly results from {ann.announce_from(conn)} onward are announced; nothing older is ever posted." if cmd == "on" else ""
        return await tg.reply(update, f"📣 Announcements are now <b>{cmd.upper()}</b>.{note}")
    if cmd == "retry":
        return await tg.reply(update, f"🔁 {ann.retry_failed(conn, user.id)} failed announcement(s) queued again.")
    if cmd == "set" and len(args) == 3 and args[1] in FLAG_KEYS and args[2] in ("on", "off"):
        with db.transaction(conn):
            db.set_setting(conn, FLAG_KEYS[args[1]], "1" if args[2] == "on" else "0")
            db.audit(conn, user.id, "announce_set", "settings", FLAG_KEYS[args[1]], {"value": args[2]})
        return await tg.reply(update, f"✅ {args[1]} announcements {args[2].upper()}.")
    if cmd == "time" and len(args) == 3 and args[1] in ("daily", "weekly"):
        try:
            hh, mm = (int(x) for x in args[2].split(":"))
            assert 0 <= hh < 24 and 0 <= mm < 60
        except (ValueError, AssertionError):
            return await tg.reply(update, "Time must look like 10:15 (24-hour, IST).")
        deadline = reports.report_deadline_time(conn)
        if (hh, mm) < (deadline.hour, deadline.minute):
            return await tg.reply(update, f"Announcements must not be earlier than the report deadline ({deadline:%H:%M}), "
                                          "or late approvals would be missing from the standings.")
        with db.transaction(conn):
            db.set_setting(conn, f"announce_{args[1]}_time", f"{hh:02d}:{mm:02d}")
            db.audit(conn, user.id, "announce_time", "settings", args[1], {"value": f"{hh:02d}:{mm:02d}"})
        return await tg.reply(update, f"✅ {args[1].capitalize()} announcements are posted at {hh:02d}:{mm:02d} IST.")
    if cmd in ("preview", "redo") and len(args) >= 2 and args[1] in KIND_WORDS:
        if session is None:
            return await tg.reply(update, "There is no active session.")
        kind = KIND_WORDS[args[1]]
        period = args[2] if len(args) > 2 else None
        try:
            if period:
                date.fromisoformat(period)
            if cmd == "redo":
                key = ann.redo(conn, session, kind, period, user.id)
                return await tg.reply(update, f"🔁 {args[1]} announcement for <code>{key}</code> regenerated and queued. It is posted within a minute "
                                              "if announcements are ON and a group is set.")
            title, caption, payload, key = ann.build_for(conn, session, kind, period)
            import announce_images
            buf = io.BytesIO(announce_images.render(conn, kind, payload))
            buf.name = "preview.png"
            return await update.effective_message.reply_photo(buf, caption=f"👁 Preview only (not posted)\n\n{caption}"[:1024], parse_mode="HTML")
        except ValueError:
            return await tg.reply(update, "Use a date like 2026-11-09.")
        except ValidationError as e:
            return await tg.reply(update, f"⚠️ {esc(e)}")
    await tg.reply(update, HELP)


def handlers():
    private_image = (filters.PHOTO | filters.Document.IMAGE) & filters.ChatType.PRIVATE
    group0 = [CommandHandler("photo", photo_cmd), CommandHandler("removephoto", removephoto_cmd), CommandHandler("weblogin", weblogin_cmd), CommandHandler("announce", announce_cmd)]
    group1 = [MessageHandler(private_image, on_image)]
    return group0, group1
