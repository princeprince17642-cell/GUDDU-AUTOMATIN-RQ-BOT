"""Confirmed, queue-based broadcasting with progress, cancellation, and crash recovery."""
import asyncio
import logging
import time

from .api import TelegramError
from .util import content_type, esc

log = logging.getLogger("tgbot.broadcast")


def _summary(b: dict, cnt: dict, title: str) -> str:
    done = cnt["sent"] + cnt["failed"] + cnt["blocked"]
    return (f"📢 <b>Broadcast #{b['id']} — {title}</b>\n"
            f"Total users: <b>{b['total']}</b>\n"
            f"✅ Delivered: <b>{cnt['sent']}</b>\n"
            f"🚫 Blocked / unreachable: <b>{cnt['blocked']}</b>\n"
            f"❌ Failed: <b>{cnt['failed']}</b>\n"
            f"Processed: {done}/{b['total']}")


class BroadcastService:
    def __init__(self, ctx):
        self.ctx = ctx

    async def request(self, msg: dict) -> None:
        ctx, cid = self.ctx, msg["chat"]["id"]
        rep = msg.get("reply_to_message")
        if not rep:
            await ctx.send(cid, "❌ Reply to the message you want to broadcast with /broadcast.")
            return
        ctype = content_type(rep)
        if not ctype:
            await ctx.send(cid, "❌ That kind of message cannot be broadcast.")
            return
        counts = await ctx.adb.user_counts()
        if counts["eligible"] == 0:
            await ctx.send(cid, "❌ There are no eligible users yet (users must have interacted with the bot).")
            return
        bid = await ctx.adb.create_broadcast(msg["from"]["id"], rep["chat"]["id"], rep["message_id"], ctype)
        await ctx.send(cid, f"📢 <b>Broadcast #{bid}</b>\nContent: {ctype}\n"
                            f"Recipients: <b>{counts['eligible']}</b> eligible of {counts['total']} known users.\n\n"
                            "Send this message to all of them?",
                       reply_markup={"inline_keyboard": [[
                           {"text": "✅ Confirm", "callback_data": f"bc:confirm:{bid}"},
                           {"text": "❌ Cancel", "callback_data": f"bc:cancel:{bid}"}]]})

    async def on_callback(self, cb: dict) -> None:
        ctx = self.ctx
        answer = lambda text="", alert=False: ctx.api.call(  # noqa: E731
            "answerCallbackQuery", {"callback_query_id": cb["id"], "text": text, "show_alert": alert})
        try:
            if cb["from"]["id"] != ctx.cfg.admin_id:
                await answer("Not authorized.", True)
                return
            _, action, raw = cb["data"].split(":")
            bid = int(raw)
        except (ValueError, KeyError):
            return
        m = cb.get("message") or {}
        chat_id, mid = (m.get("chat") or {}).get("id"), m.get("message_id")

        if action == "confirm":
            total = await ctx.adb.confirm_broadcast(bid, chat_id, mid)
            if total is None:
                await answer("This broadcast was already handled.")
                return
            await answer("Queued.")
            if chat_id:
                await ctx.edit(chat_id, mid, f"⏳ Broadcast #{bid} queued for {total} users…", self._stop_kb(bid))
        elif action in ("cancel", "stop"):
            prev = await ctx.adb.cancel_broadcast(bid)
            if prev is None:
                await answer("Nothing to cancel.")
            elif prev == "running":
                await answer("Stopping…")        # worker writes the final summary
            else:
                await answer("Cancelled.")
                if chat_id:
                    await ctx.edit(chat_id, mid, f"❌ Broadcast #{bid} cancelled. Nothing was sent.")

    @staticmethod
    def _stop_kb(bid):
        return [[{"text": "⏹ Stop", "callback_data": f"bc:stop:{bid}"}]]

    async def worker(self) -> None:
        ctx = self.ctx
        while not ctx.stop.is_set():
            b = await ctx.adb.next_broadcast()
            if not b:
                await ctx.sleep(0.5)
                continue
            try:
                await self._run(b)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("broadcast %s crashed", b["id"])
                await ctx.adb.finalize_broadcast(b["id"], "failed")
                await ctx.notify_admin(f"❌ Broadcast #{b['id']} failed unexpectedly. See logs.")

    async def _run(self, b: dict) -> None:
        ctx, adb, bid = self.ctx, self.ctx.adb, b["id"]
        await adb.start_broadcast(bid)
        last_edit = 0.0
        log.info("broadcast %s started (%s recipients)", bid, b["total"])
        while True:
            batch = await adb.pending_recipients(bid, 50)
            if not batch:
                break
            for r in batch:
                if ctx.stop.is_set():
                    log.info("broadcast %s paused for shutdown; will resume on restart", bid)
                    return
                if (await adb.get_broadcast(bid))["status"] != "running":
                    break
                await self._deliver(b, r["user_id"])
                if time.monotonic() - last_edit >= 3 and b.get("control_chat_id"):
                    last_edit = time.monotonic()
                    cnt = await adb.broadcast_counts(bid)
                    done = cnt["sent"] + cnt["failed"] + cnt["blocked"]
                    pct = int(100 * done / max(b["total"], 1))
                    await ctx.edit(b["control_chat_id"], b["control_message_id"],
                                   _summary(b, cnt, f"in progress ({pct}%)"), self._stop_kb(bid))
            cur = await adb.get_broadcast(bid)
            if cur["status"] != "running":
                break
        cur = await adb.get_broadcast(bid)
        final = await adb.finalize_broadcast(bid, "completed" if cur["status"] == "running" else None)
        cnt = await adb.broadcast_counts(bid)
        title = "completed" if final["status"] == "completed" else "stopped"
        text = _summary(final, cnt, title) + (f"\nSkipped: {cnt['skipped']}" if cnt["skipped"] else "")
        if b.get("control_chat_id"):
            await ctx.edit(b["control_chat_id"], b["control_message_id"], text)
        else:
            await ctx.send(ctx.cfg.admin_id, text)
        log.info("broadcast %s %s: %s", bid, title, cnt)

    async def _deliver(self, b: dict, uid: int) -> None:
        ctx, adb, bid = self.ctx, self.ctx.adb, b["id"]
        await adb.mark_recipient(bid, uid, "sending")   # persisted BEFORE the call: crash => never re-sent
        try:
            await ctx.copy(uid, b["source_chat_id"], b["source_message_id"])
        except TelegramError as e:
            if e.blocked:
                await adb.mark_recipient(bid, uid, "blocked", str(e))
                status = "inactive" if e.cannot_initiate else ("deactivated" if e.deactivated else "blocked")
                await adb.set_user_status(uid, status, "broadcast_blocked", {"broadcast": bid, "reason": e.description})
            else:
                await adb.mark_recipient(bid, uid, "failed", str(e))
                log.warning("broadcast %s -> %s failed: %s", bid, uid, e)
        else:
            await adb.mark_recipient(bid, uid, "sent")
