-- core tables
CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY,
  chat_id INTEGER,
  chat_title TEXT,
  -- chat_title is the human-readable name of the channel
  chat_username TEXT,
  -- chat username is the public handle. i.e. the @part
  date_utc TEXT,
  text_original TEXT,
  text_lang TEXT,
  text_translated TEXT,
  link TEXT,
  is_important INTEGER,
  translated_at TEXT,
  trans_model TEXT,
  src_lang TEXT,
  folder TEXT
);

CREATE TABLE IF NOT EXISTS channels (
  chat_id        INTEGER PRIMARY KEY,
  username       TEXT,
  title_original TEXT,
  title_display  TEXT,
  is_important   INTEGER DEFAULT 0,
  updated_utc    TEXT
);

-- Keep channel aliases for now, for future functionality for better search eg search ukraine show Zelensky etc
CREATE TABLE IF NOT EXISTS channel_aliases (
  chat_id   INTEGER,
  alias     TEXT,
  PRIMARY KEY (chat_id, alias)
);

-- === Helper tables ===
CREATE TABLE IF NOT EXISTS trans_cache (
  text_hash   TEXT PRIMARY KEY,
  src_lang    TEXT,
  output      TEXT,
  model       TEXT,
  created_utc TEXT
);

CREATE TABLE IF NOT EXISTS translation_jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  folder TEXT,
  window_minutes INTEGER,
  status TEXT,
  created_utc  TEXT,
  started_utc  TEXT,
  finished_utc TEXT,
  translated_count INTEGER DEFAULT 0,
  token_est REAL DEFAULT 0
);