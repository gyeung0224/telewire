#!/usr/bin/env python3
from __future__ import annotations
import os, asyncio, sqlite3, logging, unicodedata, argparse
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional, List, Dict, Set
from dotenv import load_dotenv
from telethon import TelegramClient, events, functions, types

from tca.db.core import ensure_schema

# ------------------------
# --- env and settings ---
# ------------------------

def load_envs():
    env_file = os.getenv("TCA_ENV_FILE")
    if env_file:
        load_dotenv(env_file)
        return
    
    local_env = Path(".env")
    if local_env.exists():
        load_dotenv(local_env)
        return
    
    fallback_env = Path("/etc/tca/tca.env")
    if fallback_env.exists():
        load_dotenv(fallback_env)

load_envs()

API_ID = int(os.getenv("API_ID", "0"))
API_HASH = os.getenv("API_HASH", "")
SESSION_NAME = os.getenv("SESSION_NAME", "tca_session")
SESSION_DIR = os.getenv("SESSION_DIR", "./data/sessions")
DB_PATH = os.getenv("DB_PATH", "./data/feed.db")
backfill_max_msg = 150

FOLDER_NAMES = [p.strip() for p in os.getenv("FOLDER_NAMES").split(",") if p.strip()] # type: ignore
INCLUDE_SUPERGROUPS = os.getenv("INCLUDE_SUPERGROUPS", "true").lower() in {"1","true","yes","on"}
BACKFILL_MIN = int(os.getenv("COLLECTOR_BACKFILL_MINUTES", "30"))
# note that below is no longer the using log because collector.py is now calling from tca-web.py, and the log is specified there.
LOG = logging.getLogger("tca.collector")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# ----------------------
# --- sqlite helpers ---
# ----------------------

def db_conn():
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn

# a helper to connect chat id and message id to make a unique message key
def make_msg_key(chat_id: int, message_id: int) -> str:
    return f"{chat_id}:{message_id}"

# a helper to create a deep link for each message
def deep_link(channel: types.Channel, message_id: int) -> str:
    if getattr(channel, "username", None):
        return f"https://t.me/{channel.username}/{message_id}"
    return f"https://t.me/c/{channel.id}/{message_id}"

# a helper to upsert a channel when a new one is added
# updated_utc is the time that the channel is updated
def upsert_channel(cur: sqlite3.Cursor, ch: types.Channel, *, folder: Optional[str]) -> None:
    cur.execute(
        """
        INSERT INTO channels (chat_id, username, title_original, updated_utc)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(chat_id) DO UPDATE SET
          username=excluded.username,
          title_original=excluded.title_original,
          updated_utc=excluded.updated_utc
        """,
        (ch.id, getattr(ch, "username", None), (ch.title or getattr(ch, "username", None) or str(ch.id)),
         datetime.now(timezone.utc).isoformat()),
    )

# ---------------------------------
# --- helpers: folder discovery ---
# ---------------------------------

# a helper to get the title of an object
# to deal with issue that some objects have title as string, and for some others
# the title is an object called TextWithEntities, which inside has two attributes, text (the title), and entities
def _title_text(obj) -> str:
    t = getattr(obj, "title", "")
    if not isinstance(t, str):
        t = getattr(t, "text", t)
        if not isinstance(t, str):
            t = str(t)
    return unicodedata.normalize("NFKC", t).strip()

# a helper to normalise characters to NFKC
def _norm(s: str) -> str:
    return unicodedata.normalize("NFKC", (s or "")).strip().casefold()

# a helper to get all dialog filters and return the list of filters objects
async def _get_dialog_filters(client: TelegramClient) -> List[types.DialogFilter]:
    try:
        resp = await client(functions.messages.GetDialogFiltersRequest())
        raw = getattr(resp, "filters", resp)
        return [f for f in (raw or [])
                if isinstance(f, (types.DialogFilter, types.DialogFilterChatlist))] # type: ignore
    except Exception:
        LOG.warning("[dbg] exception 1")
        return []

# a helper to get either the user_id or chat_id or channel_id and name it as just peer_id
# because diff types of channels/chats have different names for the id
def _peer_id(p: types.TypePeer) -> Optional[int]:
    return getattr(p, "user_id", None) or getattr(p, "chat_id", None) or getattr(p, "channel_id", None)

# a helper to get the 3 peers list of a filter
def _peers_of(filter_obj):
    include = getattr(filter_obj, "include_peers", []) or []
    pinned  = getattr(filter_obj, "pinned_peers", []) or []
    exclude = getattr(filter_obj, "exclude_peers", []) or []
    return include, pinned, exclude

# a helper to get the filter from the filter name
def _find_filter_in(filters, title: str):
    want = _norm(title)
    for f in filters or []:
        got = _norm(_title_text(f))
        if got == want:
            return f
    return None

# a helper which get a dict of sources (id, title) from a folder
async def get_sources_by_folder(client: TelegramClient, folder_names: List[str]) -> dict[int, str]:
    filters = await _get_dialog_filters(client)
    result: Dict[int, str] = {}
    for name in folder_names:
        f = _find_filter_in(filters, name)
        if not f:
            LOG.warning("Folder '%s' not found in Telegram filters; skipping.", name)
            continue
        include_peers, pinned_peers, exclude_peers = _peers_of(f)
        include_ids = {int(x) for x in (_peer_id(p) for p in include_peers) if x is not None}
        pinned_ids  = {int(x) for x in (_peer_id(p) for p in pinned_peers)  if x is not None}
        exclude_ids = {int(x) for x in (_peer_id(p) for p in exclude_peers) if x is not None}
        wanted_ids  = (include_ids | pinned_ids) - exclude_ids
        for pid in wanted_ids:
            result.setdefault(pid, name)
    return result

# -------------------------------------
# --- helpers: on demand collection ---
# -------------------------------------

def _is_alive(pid: Optional[int]) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True

# -------------------
# --- main runner ---
# -------------------

async def run(
    folder_name: Optional[List[str]] = None,
    backfill_min: Optional[int] = None,
    parent_pid: Optional[int] = None,
):
    print("[DBG] run start")
    if folder_name is None:
        folder_name = FOLDER_NAMES
    if backfill_min is None:
        backfill_min = BACKFILL_MIN

    if not API_ID or not API_HASH:
        print ("[DBG] no api id or api hash for collector")
        raise SystemExit("API_ID/API_HASH missing. Set them in .env or environment variables.")

    BASE_DIR = Path(__file__).resolve().parents[1]
    SQL_DIR = BASE_DIR / "db" / "migrations"
    ensure_schema(DB_PATH, SQL_DIR)

    session_stem = str(Path(SESSION_DIR) / SESSION_NAME)
    client = TelegramClient(session_stem, API_ID, API_HASH)
    await client.connect()

    if not await client.is_user_authorized():
        print ("[DBG] no tg session")
        raise SystemExit("No Telegram session. Run tca_init_session.py first.")

    chat_folder: Dict[int, str] = await get_sources_by_folder(client, folder_name)
    allowed_ids: Set[int] = set(chat_folder.keys())
    if not allowed_ids:
        print ("[DBG] no sources resolved from folders")
        LOG.error("No sources resolved from folders: %s", ", ".join(folder_name))
        await client.disconnect() # type: ignore
        return

    LOG.info("Collector watching %d sources across: %s", len(allowed_ids), ", ".join(sorted(set(chat_folder.values()))))

    async def watch_parent():
        if not parent_pid:
            return

        LOG.info("Watching parent PID=%s", parent_pid)
        while True:
            await asyncio.sleep(5.0)
            if not _is_alive(parent_pid):
                LOG.info("Parent PID %s gone, disconnecting collector.", parent_pid)
                try:
                    await client.disconnect() # type: ignore
                except Exception:
                    pass
                break

    # insert message to db
    async def insert_message(
        msg: types.Message,
        ch: types.Channel,
        folder: str,
        override_text: Optional[str] = None,
    ):
        if getattr(msg, "grouped_id", None):
            key = f"album:{ch.id}:{msg.grouped_id}"
        else:
            key = f"msg:{ch.id}:{msg.id}"
        
        raw_text = override_text if override_text is not None else (msg.message or "")
        text = raw_text.strip()
        if not text:
            text = "[non-text message]"

        link = deep_link(ch, msg.id)
        when = (msg.date.replace(tzinfo=timezone.utc) if msg.date else datetime.now(timezone.utc)).isoformat()

        row = (
            key, ch.id, (ch.title or getattr(ch, "username", None) or str(ch.id)), getattr(ch, "username", None),
            when, text, None, None, link, 0, None, None, None, folder
        )
        
        # when a new message comes, and if there is conflict, text original is updated to the new one
        # text_lang and text_translated set to null as they need to be re-evaluated and re-translated
        upsert_query = """
            INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                text_original = excluded.text_original,
                text_lang = NULL,
                text_translated = NULL                
            WHERE messages.text_original = '[non-text message]'
            AND excluded.text_original != '[non-text message]'
        """

        with db_conn() as c:
            cur = c.cursor()
            cur.execute(upsert_query, row)
            upsert_channel(cur, ch, folder=folder)
            c.commit()
    
    # if a new message comes in, call insert_message
    async def on_new_or_edited_message(event: events.NewMessage.Event):
        is_edit = isinstance(event, events.MessageEdited.Event)

        # If it's an album, return and let on_album do the job
        # But if it's an album, with a new edited caption, it should continue
        if getattr(event.message, "grouped_id", None) and not is_edit:
            return
        
        ch = await event.get_chat()
        if not isinstance(ch, types.Channel) or ch.id not in allowed_ids:
            return
        folder = chat_folder.get(ch.id) or ""
        await insert_message(event.message, ch, folder)
        
    async def on_album(event: events.Album.Event):
        ch = await event.get_chat()
        if not isinstance (ch, types.Channel) or ch.id not in allowed_ids:
            return
        folder = chat_folder.get(ch.id) or ""
        first_msg = event.messages[0]
        await insert_message(first_msg, ch, folder, override_text=event.text)
    
    client.add_event_handler(on_new_or_edited_message, events.NewMessage(chats=list(allowed_ids)))
    client.add_event_handler(on_new_or_edited_message, events.MessageEdited(chats=list(allowed_ids)))
    client.add_event_handler(on_album, events.Album(chats=list(allowed_ids)))

    if backfill_min > 0:
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=backfill_min)
        LOG.info("Backfilling ~%d minutes…", backfill_min)
        for cid in allowed_ids:
            try:
                ent = await client.get_entity(types.PeerChannel(cid))
            except Exception:
                continue
            last_grouped_id = None
            async for m in client.iter_messages(ent, limit=backfill_max_msg): # type: ignore
                if not m or not m.date:
                    break
                msg_time = m.date.replace(tzinfo=timezone.utc)                
                if msg_time < cutoff and (not m.grouped_id or m.grouped_id != last_grouped_id):
                    break
                last_grouped_id = m.grouped_id
                await insert_message(m, ent, chat_folder.get(cid) or "") # type: ignore
        LOG.info("Backfill complete.")

    asyncio.create_task(watch_parent())

    LOG.info("Collector running. Waiting for messages…")
    try:
        await client.run_until_disconnected() # type: ignore
    finally:
        await client.disconnect() # type: ignore

def parse_args():
    ap = argparse.ArgumentParser(description="TCA collector")
    ap.add_argument("--folder", help="Telegram folder name")
    ap.add_argument("--window", type=int, help="Backfill window minutes")
    ap.add_argument("--parent-pid", type=int, help="PID of translator process to watch")
    return ap.parse_args()

def main():
    print("[DBG] Collector worker running")
    try:
        args = parse_args()
        print("[DBG] Args = parse_args")
    except SystemExit:
        raise

    folder_names = None
    backfill_min = None
    parent_pid = None

    if getattr(args, "folder", None):
        folder_names = [args.folder]
    if getattr(args, "window", None) is not None:
        backfill_min = args.window
    if getattr(args, "parent_pid", None) is not None:
        parent_pid = args.parent_pid

    try:
        print("[DBG] folder_names:", folder_names)
        print("[DBG] backfill_min:", backfill_min)
        print("[DBG] parent_pid:", parent_pid)
        asyncio.run(
            run(
                folder_name=folder_names,
                backfill_min=backfill_min,
                parent_pid=parent_pid,
            )
        )
        print("[DBG] asyncio.run success")
    except KeyboardInterrupt:
        LOG.info("Collector stopped.")

if __name__ == "__main__":
    main()