-- indexes split out so we can tweak later without touching V1
CREATE INDEX IF NOT EXISTS idx_messages_chat_id      ON messages(chat_id);
CREATE INDEX IF NOT EXISTS idx_messages_date         ON messages(date_utc);
CREATE INDEX IF NOT EXISTS idx_messages_folder_date  ON messages(folder, date_utc);
CREATE INDEX IF NOT EXISTS idx_messages_is_important ON messages(is_important);
CREATE INDEX IF NOT EXISTS idx_messages_text_trans   ON messages(text_translated);
CREATE INDEX IF NOT EXISTS idx_channels_username     ON channels(username);