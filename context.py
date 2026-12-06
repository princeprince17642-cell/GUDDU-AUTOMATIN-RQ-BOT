import asyncio
import logging
from dataclasses import dataclass, field

from .api import TelegramAPI, TelegramError
from .config import Config
from .db import AsyncDB, Database

log = logging.getLogger("tgbot")


@dataclass
class Ctx:
    cfg: Config
    api: TelegramAPI
    db: Database
    adb: AsyncDB
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    bot_username: str = ""

    async def send(self, chat_id, text, **extra):
        """sendMessage (HTML). Never raises: logs and returns None on failure."""
        params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True, **extra}
        try:
            return await self.api.call("sendMessage", params)
        except TelegramError as e:
            log.warning("sendMessage to %s failed: %s", chat_id, e)
            return None

    async def send_long(self, chat_id, text):
        chunk = ""
        for line in text.split("\n"):
            if len(chunk) + len(line) + 1 > 3800:
                await self.send(chat_id, chunk)
                chunk = ""
            chunk += line + "\n"
        if chunk.strip():
            await self.send(chat_id, chunk)

    async def edit(self, chat_id, message_id, text, keyboard=None):
        params = {"chat_id": chat_id, "message_id": message_id, "text": text, "parse_mode": "HTML"}
        if keyboard:
            params["reply_markup"] = {"inline_keyboard": keyboard}
        try:
            await self.api.call("editMessageText", params)
        except TelegramError as e:
            if "not modified" not in e.description:
                log.warning("editMessageText failed: %s", e)

    async def copy(self, to_chat, from_chat, message_id):
        return await self.api.call("copyMessage", {"chat_id": to_chat, "from_chat_id": from_chat, "message_id": message_id})

    async def notify_admin(self, text):
        await self.send(self.cfg.admin_id, text)

    async def sleep(self, seconds: float) -> None:
        """Sleep that wakes immediately on shutdown."""
        try:
            await asyncio.wait_for(self.stop.wait(), seconds)
        except asyncio.TimeoutError:
            pass
