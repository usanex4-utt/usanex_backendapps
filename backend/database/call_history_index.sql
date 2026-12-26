-- Speeds up call history (Node getCallHistory), which otherwise reads every
-- message of the user to find call events.
-- Run each statement on its own: CONCURRENTLY cannot run inside a transaction.
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_chat_call_events_sender
    ON chat_messages (sender_id, created_at DESC)
    WHERE is_deleted = 0 AND content LIKE '{"type":"call_event"%';

CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_chat_call_events_receiver
    ON chat_messages (receiver_id, created_at DESC)
    WHERE is_deleted = 0 AND content LIKE '{"type":"call_event"%';
