-- Users the bot has successfully messaged via the join-request welcome flow can be reached by broadcasts
-- even if they never pressed /start (Telegram lets a bot open the chat with a join-requester).
ALTER TABLE users ADD COLUMN welcomed INTEGER NOT NULL DEFAULT 0;
UPDATE users SET welcomed=1, broadcast_eligible=1
 WHERE status='active' AND user_id IN (SELECT user_id FROM join_request_events WHERE sent_count>0);
