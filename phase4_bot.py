"""phase4_bot.py - admin /health: run the integrity and backup checks now, see the result, accept a new data baseline."""
from telegram.ext import CommandHandler

import config
import integrity
import tg
from utils import esc

ICON = {"ok": "🟢", "warn": "🟡", "fail": "🔴"}


def render(checks, status, at) -> str:
    lines = [f"{ICON[c['status']]} <b>{esc(c['label'])}</b>\n    {esc(c['detail'])}" for c in checks]
    return f"🩺 <b>Health: {ICON[status]} {status.upper()}</b> · {esc(at)}\n\n" + "\n".join(lines)


async def health_cmd(update, context):
    user, chat = update.effective_user, update.effective_chat
    if user is None or not tg.is_admin(context, user.id):
        if chat is not None and chat.type == "private":
            await tg.reply(update, "⛔ This command is for admins only.")
        return
    if chat.type != "private":
        return await tg.reply(update, "🔒 Please use /health in a private chat with me.")
    conn, cfg = tg.conn_of(context), tg.cfg_of(context)
    if context.args and context.args[0].lower() == "ack":
        integrity.ack(conn, user.id)
        return await tg.reply(update, "✅ Today's record counts are now the baseline for the data-loss watch.")
    checks, new_counts = integrity.run_checks(conn, cfg)
    status = integrity.overall(checks)
    integrity.record_run(conn, checks, new_counts if all(c["status"] == "ok" for c in checks if c["key"] == "data_loss") else None)
    hist = integrity.history(conn)[1:6]
    trail = ("\n\nEarlier runs: " + " · ".join(f"{ICON[h['status']]} {h['at'][5:16].replace('T', ' ')}" for h in hist)) if hist else ""
    await tg.reply(update, render(checks, status, config.now().strftime("%Y-%m-%d %H:%M IST")) + trail + "\n\n/health ack — accept today's record counts as normal")


def handlers():
    return [CommandHandler("health", health_cmd)]
