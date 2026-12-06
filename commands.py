"""Private-chat handling: user tracking, /start for everyone, management commands for the admin only."""
import asyncio
import logging

from .api import TelegramError
from .util import content_type, esc, parse_command, preview

log = logging.getLogger("tgbot.commands")
KINDS = ("welcome", "start")

HELP = """<b>🤖 Admin commands</b>

<b>Save messages</b> (reply to any message you sent me):
/set welcome — add it to the join-request welcome sequence
/set start — add it to the /start sequence
Each use appends to the end; earlier ones are never overwritten.

<b>Manage</b>
/list welcome | /list start — show saved messages in order
/delete welcome N | /delete start N — delete the Nth message
/reset welcome | /reset start | /reset all — delete everything of that kind

<b>Broadcast</b>
/broadcast — reply to any message; you will be asked to confirm

/help — this text

⚠️ Saved messages are re-sent from this chat. Do not delete the original messages from this conversation."""

DEFAULT_START = "👋 Hello! Thanks for starting the bot."


class Commands:
    def __init__(self, ctx, broadcast):
        self.ctx, self.broadcast = ctx, broadcast
        self.table = {"set": self.cmd_set, "reset": self.cmd_reset, "list": self.cmd_list,
                      "delete": self.cmd_delete, "broadcast": self.cmd_broadcast, "help": self.cmd_help}

    async def on_message(self, msg: dict) -> None:
        user, chat = msg.get("from"), msg["chat"]
        if chat["type"] != "private" or not user or user.get("is_bot"):
            return
        cmd, args = parse_command(msg.get("text", ""))
        etype = "start" if cmd == "start" else ("command" if cmd else None)
        await self.ctx.adb.upsert_user(user, interacted=True, event_type=etype, details={"cmd": cmd} if cmd else None)

        if cmd == "start":
            await self.send_start(chat["id"], is_admin=user["id"] == self.ctx.cfg.admin_id)
            return
        if user["id"] != self.ctx.cfg.admin_id or not cmd:
            return                       # non-admins: silently ignored; admin plain messages are just source material
        handler = self.table.get(cmd)
        if handler:
            await handler(msg, args)
        else:
            await self.ctx.send(chat["id"], "❌ Unknown command. Send /help.")

    # ---- /start -----------------------------------------------------------
    async def send_start(self, chat_id: int, is_admin: bool = False) -> None:
        ctx = self.ctx
        msgs = await ctx.adb.list_messages("start")
        if not msgs:
            await ctx.send(chat_id, DEFAULT_START + ("\n\nAdmin: send /help for commands." if is_admin else ""))
            return
        for i, m in enumerate(msgs):
            if i:
                await asyncio.sleep(ctx.cfg.same_chat_delay)
            try:
                await ctx.copy(chat_id, m["source_chat_id"], m["source_message_id"])
            except TelegramError as e:
                log.error("start message #%d failed for %s: %s", m["position"], chat_id, e)
                if is_admin:
                    await ctx.send(chat_id, f"⚠️ Start message #{m['position']} failed: {esc(e.description)}")
                if e.blocked:
                    break

    # ---- admin commands ---------------------------------------------------
    async def _kind(self, msg, args, usage):
        if not args or args[0].lower() not in KINDS:
            await self.ctx.send(msg["chat"]["id"], f"❌ Usage: {usage}")
            return None
        return args[0].lower()

    async def cmd_help(self, msg, args):
        await self.ctx.send(msg["chat"]["id"], HELP)

    async def cmd_set(self, msg, args):
        cid = msg["chat"]["id"]
        kind = await self._kind(msg, args[:1] if len(args) == 1 else [], "/set welcome|start (as a reply to a message)")
        if not kind:
            return
        rep = msg.get("reply_to_message")
        if not rep:
            await self.ctx.send(cid, f"❌ Reply to the message you want to save with <code>/set {kind}</code>.")
            return
        ctype = content_type(rep)
        if not ctype:
            await self.ctx.send(cid, "❌ That kind of message (e.g. a service message) cannot be saved.")
            return
        pos, new = await self.ctx.adb.add_message(kind, rep["chat"]["id"], rep["message_id"], ctype, preview(rep))
        total = len(await self.ctx.adb.list_messages(kind))
        if new:
            await self.ctx.send(cid, f"✅ Saved as <b>{kind} message #{pos}</b> ({ctype}). Total: {total}.")
        else:
            await self.ctx.send(cid, f"ℹ️ That message is already saved as {kind} message #{pos}. Nothing changed.")

    async def cmd_reset(self, msg, args):
        cid = msg["chat"]["id"]
        if len(args) != 1 or args[0].lower() not in (*KINDS, "all"):
            await self.ctx.send(cid, "❌ Usage: /reset welcome | /reset start | /reset all")
            return
        what = args[0].lower()
        if what == "all":
            w = await self.ctx.adb.reset_messages("welcome")
            s = await self.ctx.adb.reset_messages("start")
            await self.ctx.send(cid, f"✅ Reset complete. Deleted {w} welcome and {s} start message(s).")
        else:
            n = await self.ctx.adb.reset_messages(what)
            await self.ctx.send(cid, f"✅ Deleted {n} {what} message(s)." if n else f"ℹ️ There were no {what} messages.")

    async def cmd_list(self, msg, args):
        cid = msg["chat"]["id"]
        kind = await self._kind(msg, args if len(args) == 1 else [], "/list welcome | /list start")
        if not kind:
            return
        rows = await self.ctx.adb.list_messages(kind)
        if not rows:
            await self.ctx.send(cid, f"ℹ️ No {kind} messages saved. Reply to a message with <code>/set {kind}</code>.")
            return
        lines = [f"<b>{kind.capitalize()} messages ({len(rows)}), in sending order:</b>"]
        for r in rows:
            p = f" — {esc(r['preview'])}" if r["preview"] else ""
            lines.append(f"{r['position']}. [{r['content_type']}]{p}")
        await self.ctx.send_long(cid, "\n".join(lines))

    async def cmd_delete(self, msg, args):
        cid = msg["chat"]["id"]
        if len(args) != 2 or args[0].lower() not in KINDS or not args[1].isdigit():
            await self.ctx.send(cid, "❌ Usage: /delete welcome N | /delete start N")
            return
        kind, n = args[0].lower(), int(args[1])
        row = await self.ctx.adb.delete_message(kind, n)
        if row:
            left = len(await self.ctx.adb.list_messages(kind))
            await self.ctx.send(cid, f"✅ Deleted {kind} message #{n}. {left} left; later ones moved up.")
        else:
            await self.ctx.send(cid, f"❌ There is no {kind} message #{n}. Use /list {kind}.")

    async def cmd_broadcast(self, msg, args):
        await self.broadcast.request(msg)

