-- Users: one row per Telegram user ID (primary key = no duplicates, ever).
CREATE TABLE users (
    user_id              INTEGER PRIMARY KEY,
    username             TEXT,
    first_name           TEXT,
    last_name            TEXT,
    language_code        TEXT,
    first_interaction_at TEXT NOT NULL,
    last_interaction_at  TEXT NOT NULL,
    total_interactions   INTEGER NOT NULL DEFAULT 0,
    interacted           INTEGER NOT NULL DEFAULT 0 CHECK (interacted IN (0,1)),
    status               TEXT NOT NULL DEFAULT 'active'
                         CHECK (status IN ('active','blocked','deactivated','inactive')),
    broadcast_eligible   INTEGER NOT NULL DEFAULT 0 CHECK (broadcast_eligible IN (0,1)),
    blocked_at           TEXT,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);
CREATE INDEX idx_users_broadcast ON users (broadcast_eligible, status);

-- Per-user event history (first_seen, start, command, join_request, blocked_bot, ...).
CREATE TABLE user_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(user_id),
    event_type TEXT NOT NULL,
    details    TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_user_events_user ON user_events (user_id, id);
CREATE INDEX idx_user_events_type ON user_events (event_type, id);

-- Welcome + start messages. `position` is the permanent order (1..N, gapless).
-- The saved message is re-sent with copyMessage(from source_chat_id/source_message_id).
CREATE TABLE messages (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    kind              TEXT NOT NULL CHECK (kind IN ('welcome','start')),
    position          INTEGER NOT NULL,
    source_chat_id    INTEGER NOT NULL,
    source_message_id INTEGER NOT NULL,
    content_type      TEXT NOT NULL,
    preview           TEXT,
    created_at        TEXT NOT NULL,
    UNIQUE (kind, position),
    UNIQUE (kind, source_chat_id, source_message_id)
);

-- Channels/groups the bot is a member/admin of (for permission checks).
CREATE TABLE chats (
    chat_id          INTEGER PRIMARY KEY,
    title            TEXT,
    chat_type        TEXT,
    bot_status       TEXT,
    can_invite_users INTEGER,
    updated_at       TEXT NOT NULL
);

-- One row per join-request event; also the durable welcome delivery queue.
-- UNIQUE(chat_id,user_id,request_date) = duplicate-event protection.
-- last_message_id = progress marker so a crash/retry never re-sends delivered messages.
CREATE TABLE join_request_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id         INTEGER NOT NULL,
    user_id         INTEGER NOT NULL,
    user_chat_id    INTEGER NOT NULL,
    request_date    INTEGER NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending','processing','delivered','partial','failed','skipped')),
    last_message_id INTEGER NOT NULL DEFAULT 0,
    sent_count      INTEGER NOT NULL DEFAULT 0,
    failed_count    INTEGER NOT NULL DEFAULT 0,
    attempts        INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    completed_at    TEXT,
    UNIQUE (chat_id, user_id, request_date)
);
CREATE INDEX idx_join_status ON join_request_events (status, next_attempt_at);

-- Broadcast history.
CREATE TABLE broadcasts (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    admin_id            INTEGER NOT NULL,
    source_chat_id      INTEGER NOT NULL,
    source_message_id   INTEGER NOT NULL,
    content_type        TEXT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'awaiting_confirmation'
                        CHECK (status IN ('awaiting_confirmation','queued','running','completed','cancelled','failed')),
    total               INTEGER NOT NULL DEFAULT 0,
    sent                INTEGER NOT NULL DEFAULT 0,
    failed              INTEGER NOT NULL DEFAULT 0,
    blocked             INTEGER NOT NULL DEFAULT 0,
    control_chat_id     INTEGER,
    control_message_id  INTEGER,
    created_at          TEXT NOT NULL,
    confirmed_at        TEXT,
    started_at          TEXT,
    finished_at         TEXT
);
CREATE INDEX idx_broadcasts_status ON broadcasts (status, id);

-- Snapshot of recipients per broadcast. PRIMARY KEY = no duplicate delivery per broadcast.
CREATE TABLE broadcast_recipients (
    broadcast_id INTEGER NOT NULL REFERENCES broadcasts(id),
    user_id      INTEGER NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending','sending','sent','failed','blocked','skipped')),
    error        TEXT,
    attempts     INTEGER NOT NULL DEFAULT 0,
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (broadcast_id, user_id)
) WITHOUT ROWID;
CREATE INDEX idx_bcast_rcpt_status ON broadcast_recipients (broadcast_id, status);

-- Key/value admin configuration + runtime state (admin id, Telegram update offset).
CREATE TABLE admin_config (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
