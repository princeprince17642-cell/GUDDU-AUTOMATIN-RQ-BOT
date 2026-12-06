"""Application wiring: long-polling, dispatch, supervised workers, graceful shutdown."""
import asyncio
import logging

from .api import TelegramAPI, TelegramError
from .broadcast import BroadcastService
from .commands import Commands
from .config import Config
from .context import Ctx
from .db import AsyncDB, Database
from .welcome import WelcomeService

log = logging.getLogger("tgbot.app")
ALLOWED_UPDATES = ["message", "callback_query", "chat_join_request", "my_chat_member"]


class BotApp:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        db = Database(cfg.db_path)
        self.ctx = Ctx(cfg, TelegramAPI(cfg.bot_token, cfg.api_base, cfg.rate_per_second), db, AsyncDB(db))
        self.broadcast = BroadcastService(self.ctx)
        self.welcome = WelcomeService(self.ctx)
        self.commands = Commands(self.ctx, self.broadcast)
        self.stop = self.ctx.stop
        self._sem = asyncio.Semaphore(20)

    # ---- dispatch ---------------------------------------------------------
    async def handle_update(self, u: dict) -> None:
        try:
            if "message" in u:
                await self.commands.on_message(u["message"])
            elif "callback_query" in u:
                await self.broadcast.on_callback(u["callback_query"])
            elif "chat_join_request" in u:
                await self.welcome.on_join_request(u["chat_join_request"])
            elif "my_chat_member" in u:
                await self.welcome.on_my_chat_member(u["my_chat_member"])
        except Exception:
            log.exception("error handling update %s", u.get("update_id"))
            msg = u.get("message") or {}
            if (msg.get("from") or {}).get("id") == self.cfg.admin_id:
                await self.ctx.send(self.cfg.admin_id, "❌ Internal error while handling that. Details are in the log.")

    @staticmethod
    def _key(u: dict):
        for k in ("message", "callback_query", "chat_join_request", "my_chat_member"):
            if k in u:
                return u[k].get("from", {}).get("id", u["update_id"])
        return u["update_id"]

    async def process_batch(self, updates: list) -> None:
        """Updates from the same user run strictly in order (keeps /set order); different users run concurrently."""
        groups: dict = {}
        for u in updates:
            groups.setdefault(self._key(u), []).append(u)

        async def run(us):
            async with self._sem:
                for u in us:
                    await self.handle_update(u)
        await asyncio.gather(*(run(us) for us in groups.values()))

    # ---- loops --------------------------------------------------------------
    async def poll_loop(self) -> None:
        ctx = self.ctx
        offset = int(await ctx.adb.get_config("update_offset", 0))
        while not ctx.stop.is_set():
            try:
                updates = await ctx.api.call(
                    "getUpdates", {"offset": offset, "timeout": self.cfg.poll_timeout, "allowed_updates": ALLOWED_UPDATES},
                    timeout=self.cfg.poll_timeout + 15, max_retries=0)
            except TelegramError as e:
                log.warning("getUpdates failed: %s", e)
                await ctx.sleep(3 if e.code != 429 else (e.retry_after or 3))
                continue
            if not updates:
                continue
            await self.process_batch(updates)
            offset = max(u["update_id"] for u in updates) + 1
            await ctx.adb.set_config("update_offset", offset)   # only after the batch is fully handled

    async def monitor_loop(self) -> None:
        while not self.ctx.stop.is_set():
            await self.ctx.sleep(60)
            if self.ctx.stop.is_set():
                break
            counts = await self.ctx.adb.user_counts()
            log.info("heartbeat users=%s eligible=%s pending_welcomes=%s", counts["total"], counts["eligible"],
                     await self.ctx.adb.pending_join_count())

    async def _supervise(self, name, factory) -> None:
        while not self.ctx.stop.is_set():
            try:
                await factory()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("%s crashed; restarting in 5s", name)
                await self.ctx.sleep(5)

    async def run(self) -> None:
        ctx = self.ctx
        try:
            me = await ctx.api.call("getMe", max_retries=3)
            ctx.bot_username = me.get("username", "")
            log.info("started as @%s (admin id %s)", ctx.bot_username, self.cfg.admin_id)
            await ctx.adb.set_config("admin_id", self.cfg.admin_id)
            joins = await ctx.adb.recover_join_requests()
            interrupted = await ctx.adb.recover_broadcasts()
            if joins or interrupted:
                log.warning("recovery: %d welcome event(s) re-queued, %d broadcast delivery(ies) of unknown state marked failed",
                            joins, interrupted)
            tasks = [asyncio.create_task(self._supervise(n, f), name=n) for n, f in (
                ("poll", self.poll_loop), ("welcome", self.welcome.worker),
                ("broadcast", self.broadcast.worker), ("monitor", self.monitor_loop))]
            await ctx.stop.wait()
            log.info("shutting down…")
            _, pending = await asyncio.wait(tasks, timeout=self.cfg.shutdown_grace)
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        finally:
            ctx.db.close()
            log.info("stopped cleanly")
