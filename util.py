import html
import re

# Order matters: animation messages also contain `document`, venue also contains `location`.
_TYPES = ("animation", "photo", "video", "video_note", "voice", "audio", "sticker", "document",
          "contact", "venue", "location", "poll", "dice", "game", "text")


def content_type(msg: dict) -> str | None:
    for t in _TYPES:
        if t in msg:
            return t
    return None  # service message or something copyMessage can't handle


def preview(msg: dict, limit: int = 40) -> str:
    text = msg.get("text") or msg.get("caption") or ""
    if not text and msg.get("sticker"):
        text = msg["sticker"].get("emoji", "")
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def parse_command(text: str):
    """'/set@MyBot welcome' -> ('set', ['welcome']); non-command -> (None, [])."""
    if not text or not text.startswith("/"):
        return None, []
    parts = text.split()
    return parts[0][1:].split("@", 1)[0].lower(), parts[1:]


def esc(s) -> str:
    return html.escape(str(s if s is not None else ""), quote=False)
