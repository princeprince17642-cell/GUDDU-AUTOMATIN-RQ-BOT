"""Join-request welcome flow: durable queue + worker, and chat-membership tracking."""
import asyncio
import logging

from .api import TelegramError

log = logging.getLogger("tgbot.welcome")
MAX_ATTEMPTS = 4


class WelcomeService:
    def __init__(self, ctx):
        self.ctx = ctx

    async def on_join_request(self, jr: dict) -> None:
        ctx, chat, user = self.ctx, jr["chat"], jr["from"]
        if ctx.cfg.welcome_chat_ids and chat["id"] not in ctx.cfg.welcome_chat_ids:
            log.info("join request in non-configured chat %s ignored", chat["id"])
            return
        await ctx.adb.upsert_user(user, interacted=False, event_type="join_request",
                                  details={"chat_id": chat["id"], "title": chat.get("title")})
        new = await ctx.adb.record_join_request(chat["id"], user["id"], jr.get("user_chat_id", user["id"]), jr["date"])
        log.info("join request chat=%s user=%s %s", chat["id"], user["id"], "queued" if new else "duplicate ignored")

    async def on_my_chat_member(self, upd: dict) -> None:
        ctx, chat, new = self.ctx, upd["chat"], upd["new_chat_member"]
        if chat["type"] == "private":
            uid = upd["from"]["id"]
            if new["status"] == "kicked":
                await ctx.adb.set_user_status(uid, "blocked", "blocked_bot")
            elif new["status"] == "member":
                await ctx.adb.set_user_status(uid, "active", "unblocked_bot")
            return
        status, can_invite = new["status"], new.get("can_invite_users")
        await ctx.adb.upsert_chat(chat["id"], chat.get("title"), chat["type"], status,
                                  can_invite if status == "administrator" else None)
        title = chat.get("title") or chat["id"]
        if status == "administrator" and not can_invite:
            await ctx.notify_admin(f"⚠️ I'm an admin in <b>{title}</b> but lack the <b>Invite Users via Link</b> permission, "
                                   "so I won't receive join requests. Please enable it.")
        elif status == "member" and chat["type"] == "channel":
            await ctx.notify_admin(f"⚠️ I was added to <b>{title}</b> without admin rights. Make me an administrator "
                                   "(with Invite Users via Link) to receive join requests.")
        elif status == "administrator":
            log.info("bot is admin with invite permission in %s", chat["id"])

    async def worker(self) -> None:
        ctx = self.ctx
        sem = asyncio.Semaphore(5)

        async def one(ev):
            async with sem:
                try:
                    await self._process(ev)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # never leave an event stuck in 'processing'
                    log.exception("welcome processing crashed for event %s", ev["id"])
                    await ctx.adb.defer_join(ev["id"], 30, f"internal error: {e!r}")

        while not ctx.stop.is_set():
            events = await ctx.adb.claim_join_requests(20)
            if not events:
                await ctx.sleep(0.3)
                continue
            await asyncio.gather(*(one(e) for e in events))

    async def _process(self, ev: dict) -> None:
        ctx, adb = self.ctx, self.ctx.adb
        msgs = await adb.list_messages("welcome")
        todo = [m for m in msgs if m["id"] > ev["last_message_id"]]
        if not msgs:
            await adb.finish_join(ev["id"], "no welcome messages configured", skipped=True)
            return
        for i, m in enumerate(todo):
            if i:
                await asyncio.sleep(ctx.cfg.same_chat_delay)
            try:
                await ctx.copy(ev["user_chat_id"], m["source_chat_id"], m["source_message_id"])
            except TelegramError as e:
                if e.blocked:   # user can't be messaged at all: remaining messages would fail too
                    log.warning("welcome event %s: user unreachable (%s)", ev["id"], e)
                    await adb.finish_join(ev["id"], str(e), aborted=True)
                    return
                if e.retryable:  # temporary problem: keep progress, retry later
                    if ev["attempts"] >= MAX_ATTEMPTS:
                        await adb.finish_join(ev["id"], f"gave up: {e}", aborted=True)
                    else:
                        await adb.defer_join(ev["id"], 5 * 3 ** (ev["attempts"] - 1), str(e))
                    return
                # permanent error tied to this one message (e.g. source deleted): record it, continue with the rest
                log.error("welcome event %s: message #%d failed: %s", ev["id"], m["position"], e)
                await adb.join_progress(ev["id"], m["id"], failed=1, error=f"message #{m['position']}: {e}")
            else:
                await adb.join_progress(ev["id"], m["id"], sent=1)
        status = await adb.finish_join(ev["id"])
        log.info("welcome event %s finished: %s", ev["id"], status)
