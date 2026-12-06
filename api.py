"""Minimal Telegram Bot API client (stdlib only) with rate limiting and retry/flood-wait handling."""
import asyncio
import json
import logging
import time
import urllib.error
import urllib.request

log = logging.getLogger("tgbot.api")


class TelegramError(Exception):
    def __init__(self, code: int, description: str, retry_after: float | None = None):
        super().__init__(f"[{code}] {description}")
        self.code = code
        self.description = description
        self.retry_after = retry_after

    @property
    def blocked(self) -> bool:
        """User blocked the bot / deactivated their account / can't be messaged."""
        d = self.description.lower()
        return self.code == 403 or (
            self.code == 400 and any(s in d for s in ("chat not found", "user not found", "peer_id_invalid"))
        )

    @property
    def cannot_initiate(self) -> bool:
        """The user never started the bot and no join-request window is open."""
        return "can't initiate" in self.description.lower()

    @property
    def deactivated(self) -> bool:
        return "deactivated" in self.description.lower()

    @property
    def retryable(self) -> bool:
        return self.code in (0, 429) or self.code >= 500


class TelegramAPI:
    def __init__(self, token: str, base: str = "https://api.telegram.org", rate_per_second: float = 25.0):
        self._url = f"{base}/bot{token}/"
        self._interval = 1.0 / max(rate_per_second, 0.1)
        self._next = 0.0
        self._lock: asyncio.Lock | None = None

    def _request(self, method: str, params: dict, timeout: float):
        req = urllib.request.Request(
            self._url + method,
            data=json.dumps(params).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read())
            except Exception:
                body = {"ok": False, "error_code": e.code, "description": f"HTTP {e.code}"}
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise TelegramError(0, f"network error: {type(e).__name__}") from None
        if body.get("ok"):
            return body["result"]
        raise TelegramError(
            body.get("error_code", 0),
            body.get("description", "unknown error"),
            (body.get("parameters") or {}).get("retry_after"),
        )

    async def _throttle(self) -> None:
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            now = time.monotonic()
            wait = self._next - now
            if wait > 0:
                await asyncio.sleep(wait)
                now = time.monotonic()
            self._next = max(now, self._next) + self._interval

    async def call(self, method: str, params: dict | None = None, *, timeout: float = 30.0, max_retries: int = 4):
        """Call a Bot API method. Retries flood-waits (429), 5xx and network errors."""
        attempt = 0
        while True:
            await self._throttle()
            try:
                return await asyncio.to_thread(self._request, method, params or {}, timeout)
            except TelegramError as e:
                if not e.retryable or attempt >= max_retries:
                    raise
                delay = max(e.retry_after, 0.05) if e.retry_after is not None else min(2 ** attempt, 30)
                if e.code == 429:  # pause every sender, not just this call
                    self._next = max(self._next, time.monotonic() + delay)
                log.warning("%s failed (%s); retry %d/%d in %.1fs", method, e, attempt + 1, max_retries, delay)
                await asyncio.sleep(delay)
                attempt += 1
