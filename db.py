"""SQLite persistence layer: migrations, transactions and all queries."""
import asyncio
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

MIGRATIONS_DIR = Path(__file__).parent / "migrations"

UPSERT_USER = """
INSERT INTO users (user_id, username, first_name, last_name, language_code,
    first_interaction_at, last_interaction_at, total_interactions, interacted,
    status, broadcast_eligible, created_at, updated_at)
VALUES (:uid,:username,:first,:last,:lang,:now,:now,:inc,:interacted,'active',:interacted,:now,:now)
ON CONFLICT(user_id) DO UPDATE SET
    username=excluded.username, first_name=excluded.first_name, last_name=excluded.last_name,
    language_code=COALESCE(excluded.language_code, users.language_code),
    last_interaction_at=excluded.last_interaction_at,
    total_interactions=users.total_interactions + :inc,
    interacted=MAX(users.interacted, :interacted),
    status=CASE WHEN :interacted=1 THEN 'active' ELSE users.status END,
    broadcast_eligible=CASE WHEN :interacted=1 THEN 1 ELSE users.broadcast_eligible END,
    blocked_at=CASE WHEN :interacted=1 THEN NULL ELSE users.blocked_at END,
    updated_at=excluded.updated_at
"""

ELIGIBLE = "broadcast_eligible=1 AND status='active'"   # eligible = interacted with the bot OR was reached by a welcome DM


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Database:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=FULL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=30000")
        self.migrate()

    # ---- infrastructure -------------------------------------------------
    def migrate(self) -> None:
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
            applied = {r[0] for r in self._conn.execute("SELECT version FROM schema_migrations")}
            for f in sorted(MIGRATIONS_DIR.glob("*.sql")):
                if f.stem in applied:
                    continue
                try:
                    self._conn.executescript(
                        f"BEGIN IMMEDIATE;\n{f.read_text(encoding='utf-8')}\n"
                        f"INSERT INTO schema_migrations(version, applied_at) VALUES ('{f.stem}', '{utcnow()}');\nCOMMIT;")
                except Exception:
                    try:
                        self._conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                    raise

    @contextmanager
    def tx(self):
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    def q(self, sql, params=()):
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def one(self, sql, params=()):
        rows = self.q(sql, params)
        return rows[0] if rows else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @staticmethod
    def _event(c, uid, etype, details=None):
        c.execute("INSERT INTO user_events(user_id,event_type,details,created_at) VALUES (?,?,?,?)",
                  (uid, etype, json.dumps(details, ensure_ascii=False) if details is not None else None, utcnow()))

    # ---- users ----------------------------------------------------------
    def upsert_user(self, user: dict, *, interacted: bool, event_type: str | None = None, details=None) -> dict:
        uid, now = user["id"], utcnow()
        with self.tx() as c:
            old = c.execute("SELECT username,first_name,last_name,status FROM users WHERE user_id=?", (uid,)).fetchone()
            c.execute(UPSERT_USER, dict(uid=uid, username=user.get("username"), first=user.get("first_name"),
                                         last=user.get("last_name"), lang=user.get("language_code"), now=now,
                                         inc=1 if interacted else 0, interacted=1 if interacted else 0))
            if old is None:
                self._event(c, uid, "first_seen", {"via": event_type})
            else:
                new = (user.get("username"), user.get("first_name"), user.get("last_name"))
                if tuple(old[:3]) != new:
                    self._event(c, uid, "profile_changed", {"old": list(old[:3]), "new": list(new)})
                if interacted and old["status"] != "active":
                    self._event(c, uid, "returned", {"previous_status": old["status"]})
            if event_type:
                self._event(c, uid, event_type, details)
        return {"new": old is None}

    def set_user_status(self, user_id: int, status: str, event_type: str | None = None, details=None) -> bool:
        with self.tx() as c:
            row = c.execute("SELECT interacted,welcomed,status FROM users WHERE user_id=?", (user_id,)).fetchone()
            if not row:
                return False
            eligible = 1 if (status == "active" and (row["interacted"] or row["welcomed"])) else 0
            now = utcnow()
            c.execute("UPDATE users SET status=?, broadcast_eligible=?, "
                      "blocked_at=CASE WHEN ?='active' THEN NULL ELSE COALESCE(blocked_at,?) END, updated_at=? "
                      "WHERE user_id=?", (status, eligible, status, now, now, user_id))
            if event_type and row["status"] != status:
                self._event(c, user_id, event_type, details)
        return True

    def get_user(self, user_id: int):
        return self.one("SELECT * FROM users WHERE user_id=?", (user_id,))

    def user_events(self, user_id: int):
        return self.q("SELECT * FROM user_events WHERE user_id=? ORDER BY id", (user_id,))

    def user_counts(self) -> dict:
        r = self.one(f"SELECT COUNT(*) AS total, COALESCE(SUM({ELIGIBLE}),0) AS eligible FROM users")
        return {"total": r["total"], "eligible": int(r["eligible"])}

    # ---- welcome/start messages -----------------------------------------
    def add_message(self, kind, chat_id, message_id, ctype, preview):
        """Append at the end. Returns (position, is_new). Never overwrites existing entries."""
        with self.tx() as c:
            dup = c.execute("SELECT position FROM messages WHERE kind=? AND source_chat_id=? AND source_message_id=?",
                            (kind, chat_id, message_id)).fetchone()
            if dup:
                return dup["position"], False
            pos = c.execute("SELECT COALESCE(MAX(position),0) FROM messages WHERE kind=?", (kind,)).fetchone()[0] + 1
            c.execute("INSERT INTO messages(kind,position,source_chat_id,source_message_id,content_type,preview,created_at)"
                      " VALUES (?,?,?,?,?,?,?)", (kind, pos, chat_id, message_id, ctype, preview, utcnow()))
            return pos, True

    def list_messages(self, kind):
        return self.q("SELECT * FROM messages WHERE kind=? ORDER BY position", (kind,))

    def delete_message(self, kind, position):
        """Delete by 1-based position and close the gap, atomically. Returns deleted row or None."""
        with self.tx() as c:
            row = c.execute("SELECT * FROM messages WHERE kind=? AND position=?", (kind, position)).fetchone()
            if not row:
                return None
            c.execute("DELETE FROM messages WHERE id=?", (row["id"],))
            c.execute("UPDATE messages SET position=-position WHERE kind=? AND position>?", (kind, position))
            c.execute("UPDATE messages SET position=-position-1 WHERE kind=? AND position<0", (kind,))
            return dict(row)

    def reset_messages(self, kind) -> int:
        with self.tx() as c:
            return c.execute("DELETE FROM messages WHERE kind=?", (kind,)).rowcount

    # ---- chats / join requests -------------------------------------------
    def upsert_chat(self, chat_id, title, chat_type, bot_status, can_invite):
        with self.tx() as c:
            c.execute("INSERT INTO chats(chat_id,title,chat_type,bot_status,can_invite_users,updated_at) VALUES (?,?,?,?,?,?)"
                      " ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title, chat_type=excluded.chat_type,"
                      " bot_status=excluded.bot_status, can_invite_users=excluded.can_invite_users, updated_at=excluded.updated_at",
                      (chat_id, title, chat_type, bot_status, None if can_invite is None else int(can_invite), utcnow()))

    def record_join_request(self, chat_id, user_id, user_chat_id, request_date) -> bool:
        """True if this is a new event, False if it was already recorded (duplicate)."""
        with self.tx() as c:
            return c.execute("INSERT OR IGNORE INTO join_request_events(chat_id,user_id,user_chat_id,request_date,created_at)"
                             " VALUES (?,?,?,?,?)", (chat_id, user_id, user_chat_id, request_date, utcnow())).rowcount == 1

    def claim_join_requests(self, limit=20):
        with self.tx() as c:
            rows = [dict(r) for r in c.execute(
                "SELECT * FROM join_request_events WHERE status='pending' AND next_attempt_at<=? ORDER BY id LIMIT ?",
                (time.time(), limit))]
            for r in rows:
                c.execute("UPDATE join_request_events SET status='processing', attempts=attempts+1 WHERE id=?", (r["id"],))
                r["attempts"] += 1
            return rows

    def join_progress(self, ev_id, last_message_id, sent=0, failed=0, error=None):
        with self.tx() as c:
            c.execute("UPDATE join_request_events SET last_message_id=?, sent_count=sent_count+?, failed_count=failed_count+?,"
                      " last_error=COALESCE(?,last_error) WHERE id=?", (last_message_id, sent, failed, error, ev_id))

    def defer_join(self, ev_id, delay, error):
        with self.tx() as c:
            c.execute("UPDATE join_request_events SET status='pending', next_attempt_at=?, last_error=? WHERE id=?",
                      (time.time() + delay, error, ev_id))

    def finish_join(self, ev_id, error=None, aborted=False, skipped=False) -> str:
        with self.tx() as c:
            ev = c.execute("SELECT * FROM join_request_events WHERE id=?", (ev_id,)).fetchone()
            if skipped:
                status = "skipped"
            elif ev["failed_count"] == 0 and not aborted:
                status = "delivered"
            else:
                status = "partial" if ev["sent_count"] > 0 else "failed"
            c.execute("UPDATE join_request_events SET status=?, last_error=COALESCE(?,last_error), completed_at=? WHERE id=?",
                      (status, error, utcnow(), ev_id))
            if ev["sent_count"] > 0:   # we just delivered a DM: this user is reachable for broadcasts
                c.execute("UPDATE users SET welcomed=1, status='active', broadcast_eligible=1, blocked_at=NULL, updated_at=?"
                          " WHERE user_id=?", (utcnow(), ev["user_id"]))
            if c.execute("SELECT 1 FROM users WHERE user_id=?", (ev["user_id"],)).fetchone():
                self._event(c, ev["user_id"], f"welcome_{status}",
                            {"chat_id": ev["chat_id"], "sent": ev["sent_count"], "failed": ev["failed_count"]})
            return status

    def get_join_request(self, ev_id):
        return self.one("SELECT * FROM join_request_events WHERE id=?", (ev_id,))

    def recover_join_requests(self) -> int:
        with self.tx() as c:
            return c.execute("UPDATE join_request_events SET status='pending' WHERE status='processing'").rowcount

    def pending_join_count(self) -> int:
        return self.one("SELECT COUNT(*) AS n FROM join_request_events WHERE status IN ('pending','processing')")["n"]

    # ---- broadcasts -------------------------------------------------------
    def create_broadcast(self, admin_id, chat_id, message_id, ctype) -> int:
        with self.tx() as c:
            return c.execute("INSERT INTO broadcasts(admin_id,source_chat_id,source_message_id,content_type,created_at)"
                             " VALUES (?,?,?,?,?)", (admin_id, chat_id, message_id, ctype, utcnow())).lastrowid

    def get_broadcast(self, bid):
        return self.one("SELECT * FROM broadcasts WHERE id=?", (bid,))

    def confirm_broadcast(self, bid, control_chat_id=None, control_message_id=None):
        """Atomically snapshot eligible recipients and queue. Returns total, or None if not awaiting confirmation."""
        with self.tx() as c:
            row = c.execute("SELECT status FROM broadcasts WHERE id=?", (bid,)).fetchone()
            if not row or row["status"] != "awaiting_confirmation":
                return None
            now = utcnow()
            total = c.execute(f"INSERT INTO broadcast_recipients(broadcast_id,user_id,status,updated_at)"
                              f" SELECT ?, user_id, 'pending', ? FROM users WHERE {ELIGIBLE}", (bid, now)).rowcount
            c.execute("UPDATE broadcasts SET status='queued', total=?, confirmed_at=?, control_chat_id=?, control_message_id=?"
                      " WHERE id=?", (total, now, control_chat_id, control_message_id, bid))
            return total

    def cancel_broadcast(self, bid):
        """Returns the previous status if it was cancelled, else None."""
        with self.tx() as c:
            row = c.execute("SELECT status FROM broadcasts WHERE id=?", (bid,)).fetchone()
            if not row or row["status"] not in ("awaiting_confirmation", "queued", "running"):
                return None
            c.execute("UPDATE broadcast_recipients SET status='skipped', updated_at=? WHERE broadcast_id=? AND status='pending'",
                      (utcnow(), bid))
            c.execute("UPDATE broadcasts SET status='cancelled', finished_at=? WHERE id=?", (utcnow(), bid))
            return row["status"]

    def next_broadcast(self):
        return self.one("SELECT * FROM broadcasts WHERE status IN ('queued','running') ORDER BY id LIMIT 1")

    def start_broadcast(self, bid):
        with self.tx() as c:
            c.execute("UPDATE broadcasts SET status='running', started_at=COALESCE(started_at,?) WHERE id=? AND status IN ('queued','running')",
                      (utcnow(), bid))

    def pending_recipients(self, bid, limit=50):
        return self.q("SELECT user_id FROM broadcast_recipients WHERE broadcast_id=? AND status='pending' ORDER BY user_id LIMIT ?",
                      (bid, limit))

    def mark_recipient(self, bid, uid, status, error=None):
        with self.tx() as c:
            c.execute("UPDATE broadcast_recipients SET status=?, error=?, attempts=attempts+1, updated_at=? "
                      "WHERE broadcast_id=? AND user_id=?", (status, error, utcnow(), bid, uid))

    def broadcast_counts(self, bid) -> dict:
        counts = {r["status"]: r["n"] for r in self.q(
            "SELECT status, COUNT(*) AS n FROM broadcast_recipients WHERE broadcast_id=? GROUP BY status", (bid,))}
        return {k: counts.get(k, 0) for k in ("pending", "sending", "sent", "failed", "blocked", "skipped")}

    def finalize_broadcast(self, bid, status=None):
        """Persist final counters (and status when given) into the history row."""
        cnt = self.broadcast_counts(bid)
        with self.tx() as c:
            c.execute("UPDATE broadcasts SET sent=?, failed=?, blocked=?, status=COALESCE(?,status),"
                      " finished_at=COALESCE(finished_at,?) WHERE id=?",
                      (cnt["sent"], cnt["failed"], cnt["blocked"], status, utcnow(), bid))
        return self.get_broadcast(bid)

    def recover_broadcasts(self) -> int:
        """After a crash: rows stuck in 'sending' have unknown delivery state. They are marked failed, never re-sent."""
        with self.tx() as c:
            return c.execute("UPDATE broadcast_recipients SET status='failed', error='interrupted (delivery unknown)', updated_at=?"
                             " WHERE status='sending'", (utcnow(),)).rowcount

    # ---- admin config -----------------------------------------------------
    def get_config(self, key, default=None):
        r = self.one("SELECT value FROM admin_config WHERE key=?", (key,))
        return r["value"] if r else default

    def set_config(self, key, value):
        with self.tx() as c:
            c.execute("INSERT INTO admin_config(key,value,updated_at) VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET"
                      " value=excluded.value, updated_at=excluded.updated_at", (key, str(value), utcnow()))


class AsyncDB:
    """Runs Database methods in a worker thread so the event loop never blocks on disk I/O."""
    def __init__(self, db: Database):
        self._db = db

    def __getattr__(self, name):
        fn = getattr(self._db, name)

        async def wrapper(*a, **kw):
            return await asyncio.to_thread(fn, *a, **kw)
        return wrapper
