# Telegram Bot Management System

Welcome messages for channel join requests, `/start` messages, queue-based broadcasts and a permanent user
database — all controlled from Telegram by one admin. Pure Python 3.11+ standard library (no `pip install`),
SQLite storage.

## Quick start
```bash
cp .env.example .env        # set BOT_TOKEN (from @BotFather); ADMIN_ID is already 8343576029
python3 -m tgbot
```
Then send `/help` to your bot from the admin account.

**Channel setup (required for welcome messages):** add the bot to your channel as an **administrator** with the
**Invite Users via Link** permission, and enable *Request Admin Approval* on the invite link. The bot warns you in a
private message if it is added without the right permissions.

## Commands (admin only — everyone else is silently ignored, except `/start`)
| Command | What it does |
|---|---|
| reply to a message with `/set welcome` | append that message to the welcome sequence |
| reply to a message with `/set start` | append that message to the `/start` sequence |
| `/list welcome` · `/list start` | show saved messages in sending order |
| `/delete welcome N` · `/delete start N` | delete the Nth message; later ones move up |
| `/reset welcome` · `/reset start` · `/reset all` | delete all of that kind |
| reply to a message with `/broadcast` | ask for confirmation (✅ Confirm / ❌ Cancel), then send to all eligible users |
| `/help` | command reference |

Every command answers with a ✅ / ❌ / ℹ️ confirmation.

## How it works
- **Messages are re-sent with `copyMessage`** from the chat where you saved them, so every type (text, photo, video,
  document, GIF, sticker, voice, poll, …) keeps its formatting, entities and captions.
  **Do not delete the original messages from your chat with the bot** — Telegram would then be unable to copy them.
  Albums are separate messages: save each item one by one.
- **Welcome flow:** a `chat_join_request` is stored in `join_request_events` (unique per chat+user+request time, so
  duplicates are ignored). A worker sends the saved messages in order and records progress after each one, so a crash
  or retry resumes exactly where it stopped and never repeats a delivered message. A message that fails permanently
  (e.g. its source was deleted) is logged and skipped while the rest are still sent; a blocked/unreachable user stops
  that user's sequence; temporary errors (429, 5xx, network) are retried with backoff. Flood-waits (`retry_after`) are
  honoured and pause all sending. The bot does **not** approve/decline the join request itself.
  Telegram only allows messaging a join-requester for about 5 minutes (retries stay inside that window).
- **Broadcasts:** confirmation snapshots the eligible users into `broadcast_recipients`; a single worker sends at
  ≤ `RATE_PER_SECOND`, shows progress (edited every 3 s, with a ⏹ Stop button) and a final report (total / delivered /
  blocked / failed). Only users who messaged/started the bot are eligible; people who merely sent a join request are
  not. Blocked and deactivated users are marked and excluded from future broadcasts.
  A recipient is marked `sending` *before* the API call. If the bot crashes at that exact moment, that one delivery is
  marked failed ("interrupted") and is **not** re-sent — duplicates are avoided over completeness. Everything else resumes.
- **Users:** one row per Telegram ID, updated on every interaction (counters, dates, name changes logged in
  `user_events`). `/start` after a block automatically makes the user active again.
- **Security:** admin ID is compared on every update and on every inline-button press; token and DB path come only
  from the environment; the token is never logged.
- **Shutdown:** SIGINT/SIGTERM finish the current work (a running broadcast pauses and resumes after restart).
  Stopping can take up to `POLL_TIMEOUT` seconds.

Run **one instance only** (long polling does not support two).

## Database
`tgbot/migrations/001_initial.sql` defines: `users`, `user_events`, `messages` (welcome + start, with `position`),
`chats`, `join_request_events`, `broadcasts`, `broadcast_recipients`, `admin_config`. Migrations in that folder are
applied automatically at startup (tracked in `schema_migrations`); add `002_*.sql` for future changes.
SQLite runs in WAL mode with full fsync. **Back up the `data/` folder** (or the volume) — it holds everything.

## Environment variables
See `.env.example`. Required: `BOT_TOKEN`, `ADMIN_ID`.

## Deployment
- **Any VPS:** copy the folder to `/opt/tgbot`, create `.env`, `sudo cp deploy/tgbot.service /etc/systemd/system/`,
  `sudo systemctl enable --now tgbot`. Logs: `journalctl -u tgbot -f` and `data/bot.log`.
- **Railway:** upload the folder contents to GitHub, create a project from the repo (it uses the Dockerfile), add variables `BOT_TOKEN` and `ADMIN_ID`, add a Volume mounted at `/data`.
- **Docker:** `docker build -t tgbot .` then
  `docker run -d --restart always --env-file .env -v tgbot-data:/data tgbot`
- **PaaS (Railway/Render/…):** start command `python -m tgbot`, set the env vars, and attach a **persistent volume**
  mounted at the folder of `DATABASE_PATH` — without one, the database is lost on every redeploy.

## Tests
`python3 -m unittest discover -s tests -t . -v` — 18 tests run the real bot over real HTTP against a local fake of the
Telegram Bot API (`tests/fake_telegram.py`).
