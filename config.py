"""Configuration, read only from environment variables (or a .env file). No secrets in code."""
import os
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(Exception):
    pass


def load_dotenv(path: str = ".env") -> None:
    p = Path(path)
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


@dataclass(frozen=True)
class Config:
    bot_token: str = field(repr=False)          # never printed/logged
    admin_id: int
    db_path: str = "data/bot.db"
    api_base: str = "https://api.telegram.org"
    log_level: str = "INFO"
    log_file: str | None = "data/bot.log"
    poll_timeout: int = 20
    rate_per_second: float = 25.0               # global send rate (Telegram limit ~30/s)
    same_chat_delay: float = 0.5                # pause between messages to the same chat
    welcome_chat_ids: frozenset = frozenset()   # empty = any channel the bot administers
    shutdown_grace: float = 30.0

    @classmethod
    def from_env(cls) -> "Config":
        env = os.environ
        token = env.get("BOT_TOKEN", "").strip()
        if not token:
            raise ConfigError("BOT_TOKEN is not set")
        try:
            admin_id = int(env.get("ADMIN_ID", "").strip())
        except ValueError:
            raise ConfigError("ADMIN_ID is missing or not a number") from None
        ids = frozenset(
            int(x) for x in env.get("WELCOME_CHAT_IDS", "").replace(" ", "").split(",") if x
        )
        return cls(
            bot_token=token,
            admin_id=admin_id,
            db_path=env.get("DATABASE_PATH", "data/bot.db"),
            api_base=env.get("TELEGRAM_API_BASE", "https://api.telegram.org").rstrip("/"),
            log_level=env.get("LOG_LEVEL", "INFO").upper(),
            log_file=env.get("LOG_FILE", "data/bot.log") or None,
            poll_timeout=int(env.get("POLL_TIMEOUT", "20")),
            rate_per_second=float(env.get("RATE_PER_SECOND", "25")),
            same_chat_delay=float(env.get("SAME_CHAT_DELAY", "0.5")),
            welcome_chat_ids=ids,
            shutdown_grace=float(env.get("SHUTDOWN_GRACE", "30")),
        )
