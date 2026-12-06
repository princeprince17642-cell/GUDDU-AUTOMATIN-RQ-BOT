import asyncio
import logging
import logging.handlers
import signal
import sys
from pathlib import Path

from .app import BotApp
from .config import Config, ConfigError, load_dotenv


def setup_logging(cfg: Config) -> None:
    handlers = [logging.StreamHandler(sys.stdout)]
    if cfg.log_file:
        Path(cfg.log_file).parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.handlers.RotatingFileHandler(cfg.log_file, maxBytes=5_000_000, backupCount=5, encoding="utf-8"))
    logging.basicConfig(level=cfg.log_level, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


async def amain(cfg: Config) -> None:
    app = BotApp(cfg)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, app.stop.set)
        except NotImplementedError:   # Windows
            pass
    await app.run()


def main() -> int:
    load_dotenv()
    try:
        cfg = Config.from_env()
    except ConfigError as e:
        print(f"Configuration error: {e}", file=sys.stderr)
        return 2
    setup_logging(cfg)
    try:
        asyncio.run(amain(cfg))
    except KeyboardInterrupt:
        pass
    except Exception:
        logging.getLogger("tgbot").exception("fatal error")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
