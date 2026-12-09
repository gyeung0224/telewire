# note that this code is not auto-run
# Below are not yet implemented:
# translation auto stop in 10 hours or if budget exceed certain amount

from __future__ import annotations
import os, asyncio, sqlite3, hashlib, time, math, logging
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional, List, Tuple
from dotenv import load_dotenv
from openai import OpenAI

LOG = logging.getLogger("tca.translator")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# ---------------
# --- get env ---
# ---------------

# helper to get the boolean value of an env
def getenv_bool(name: str, default=False) -> bool:
    return str(os.getenv(name, str(default))).strip().lower() in {"1","true","yes","on"}

# load the env file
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

# show time now
def now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

# --------------
# --- sqlite ---
# --------------

# get db connection
def db_conn(db_path: str):
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn

# ----------------------
# --- token and cost ---
# ======================

# rough token estimation
def rough_token_est(s: str) -> int:
    # approx ~4 chars / token
    return max(1, math.ceil(len((s or "").strip()) / 4))

# rough cost calculation
# calculation not include prompt input cost, and lowered cost for cached input
def cost_est_tokens(tokens_in: int, tokens_out: int, price_in: float, price_out: float) -> float:
    return (tokens_in / 1000.0) * price_in + (tokens_out / 1000.0) * price_out # prices are per 1K tokens

# -------------
# --- cache ---
# -------------

# do sha256 hash
def sha256_text(s: str) -> str:
    return hashlib.sha256((s or "").encode("utf-8")).hexdigest()

# if a text is already translated get the translated message
def get_cached(conn: sqlite3.Connection, text: str) -> Optional[Tuple[str,str,str]]:
    th = sha256_text(text)
    cur = conn.execute("SELECT output, model, src_lang FROM trans_cache WHERE text_hash=?", (th,))
    row = cur.fetchone()
    if row:
        return row["output"], row["model"], row["src_lang"]
    return None

# add translation 
def put_cache(conn: sqlite3.Connection, text: str, output: str, model: str, src_lang: Optional[str]):
    th = sha256_text(text)
    conn.execute(
        "INSERT OR REPLACE INTO trans_cache (text_hash, src_lang, output, model, created_utc) VALUES (?,?,?,?,?)",
        (th, src_lang, output, model, now_utc_iso()),
    )

# --------------
# --- OpenAI ---
# --------------

# make client
def make_client(api_key: str) -> OpenAI:
    return OpenAI(api_key=api_key, timeout=60.0, max_retries=2)

# translate text
async def translate_text(client: OpenAI, model: str, text: str) -> str:
    try:
        rsp = await asyncio.to_thread(
            client.responses.create,
            model=model,
            input= f"Translate to concise British English: {text}. Only return the translated text without any extra explanation or questions.",
        )
        out = getattr(rsp, "output_text", None)
        if isinstance(out, str) and out.strip():
            return out.strip()
        for seg in getattr(rsp, "output", []) or []:
            if getattr(seg, "type", None) == "message":
                for part in getattr(seg, "content", []) or []:
                    if getattr(part, "type", None) in ("text","output_text"):
                        t = getattr(part, "text", None)
                        if isinstance(t, str) and t.strip():
                            return t.strip()
    except Exception:
        pass
    # fallback
    rsp = await asyncio.to_thread(
        client.chat.completions.create,
        model=model,
        messages=[
            {"role":"system","content":"Translate to concise British English."},
            {"role":"user","content":text},
        ],
    )
    return (rsp.choices[0].message.content or "").strip()

# -----------------
# --- selection ---
# -----------------

# return a list of rows pending to be translated
# window_minute = the backfill time
def rows_to_translate(conn: sqlite3.Connection, folder: str, window_minutes: int, limit: int) -> List[sqlite3.Row]:
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=window_minutes)).isoformat()
    cur = conn.execute(
        """
        SELECT id, chat_id, chat_title, date_utc, text_original, text_lang, text_translated
        FROM messages
        WHERE folder = ?
          AND IFNULL(text_original,'') <> ''
          AND (text_translated IS NULL OR text_translated = '')
          AND date_utc >= ?
        ORDER BY date_utc ASC
        LIMIT ?
        """,
        (folder, cutoff, limit),
    )
    return cur.fetchall()

# add translated text to the db
def update_translation(conn: sqlite3.Connection, msg_id: str, translated: str, model: str, src_lang: Optional[str]):
    conn.execute(
        """UPDATE messages
           SET text_translated=?, translated_at=?, trans_model=?, src_lang=COALESCE(src_lang,?)
           WHERE id=?""",
        (translated, now_utc_iso(), model, src_lang, msg_id),
    )

# -----------------------
# --- language detect ---
# -----------------------

# detect lang by checking if there is non ENG char
def detect_lang(text: str) -> Optional[str]:
    try:
        text = (text or "").strip()
        if not text:
            return None
        if all(ord(c) < 128 for c in text):
            return "en"
    except Exception:
        pass
    return None

# -------------------
# --- main worker ---
# -------------------

async def run(folder: str, window_minutes: int):
    load_envs()
    db_path = os.getenv("DB_PATH", "./data/feed.db")    
    api_key = os.getenv("OPENAI_API_KEY", "")
    model = os.getenv("TRANSLATE_MODEL", "gpt-5-nano")

    concurrency = int(os.getenv("TRANS_CONCURRENCY", "3"))
    rpm = int(os.getenv("TRANS_REQUESTS_PER_MIN", "60"))
    price_in = float(os.getenv("TRANS_PRICE_IN_PER_1K", "0.000038")) # calculated from gpt5 nano actual cost
    price_out = float(os.getenv("TRANS_PRICE_OUT_PER_1K", "0.0003")) # calculated from gpt5 nano actual cost
    budget_max = float(os.getenv("TRANS_MAX_BUDGET_GBP", "10.00"))  # per run; so no time reset

    if not api_key:
        raise SystemExit("OPENAI_API_KEY missing in env")

    client = make_client(api_key)
    conn = db_conn(db_path)

    sem = asyncio.Semaphore(concurrency)
    last_requests: List[float] = []

    spent_gbp = 0.0
    translated_count = 0

    # allow up to a preset number of requests per minutes, if over, return a sleep time
    def rpm_gate():
        now = time.time()
        while last_requests and now - last_requests[0] > 60:
            last_requests.pop(0)
        if len(last_requests) >= rpm:
            sleep_for = 60 - (now - last_requests[0])
            return max(0.0, sleep_for)
        return 0.0

    # get a row, if need translate then translate, otherwise return
    async def process_row(row: sqlite3.Row):
        nonlocal spent_gbp, translated_count
        msg_id = row["id"]
        text = row["text_original"] or ""
        src = row["text_lang"] or detect_lang(text)
        if (src or "").lower().startswith("en"):
            update_translation(conn, msg_id, text, model, src or "en")
            conn.commit()
            LOG.info("skip-en %s", msg_id)
            return

        cached = get_cached(conn, text)
        if cached:
            out, cached_model, cached_src = cached
            update_translation(conn, msg_id, out, cached_model or model, cached_src)
            conn.commit()
            LOG.info("cache %s", msg_id)
            translated_count += 1
            return

        # token in and token out calculation
        tin = rough_token_est(text)
        # tout is a rough guess only, so trans can stop before the outcome actually comes out
        # tout will be re-calculated with rough_token_est later in async with sem
        tout = max(16, min(tin, 400))
        add_cost = cost_est_tokens(tin, tout, price_in, price_out)
        if spent_gbp + add_cost > budget_max:
            LOG.warning("budget-stop: would exceed budget (spent=%.2f, +%.2f > %.2f)", spent_gbp, add_cost, budget_max)
            raise RuntimeError("Budget exceeded")

        sleep_for = rpm_gate()
        if sleep_for > 0:
            await asyncio.sleep(sleep_for)

        async with sem:
            last_requests.append(time.time())
            try:
                out = await translate_text(client, model, text)
            except Exception as e:
                LOG.error("translate-fail %s: %r", msg_id, e)
                return
            tout = rough_token_est(out)
            add_cost = cost_est_tokens(tin, tout, price_in, price_out)
            spent_gbp += add_cost

            put_cache(conn, text, out, model, src)
            update_translation(conn, msg_id, out, model, src)
            conn.commit()
            LOG.info("ok %s (%.2f GBP est; total %.2f)", msg_id, add_cost, spent_gbp)
            translated_count += 1

    LOG.info("translator start folder=%s window=%d model=%s budget=£%.2f", folder, window_minutes, model, budget_max)

    # backfill loop
    batch = rows_to_translate(conn, folder, window_minutes, limit=200)
    if batch:
        await asyncio.gather(*(process_row(r) for r in batch))

    # live tail: poll every 3 seconds
    try:
        while True:
            batch = rows_to_translate(conn, folder, window_minutes, limit=50)
            if batch:
                await asyncio.gather(*(process_row(r) for r in batch))
            await asyncio.sleep(3.0)
    except RuntimeError as e:
        LOG.warning("stopped: %s", e)
    except asyncio.CancelledError:
        pass
    finally:
        LOG.info("translator done: %d messages, est spend £%.2f", translated_count, spent_gbp)
        conn.close()

# Note that it's one folder at a time now. run accept folder as string not list
def parse_args():
    import argparse
    ap = argparse.ArgumentParser(description="TCA translator")
    ap.add_argument("--folder", required=True, help="Folder to be translated")
    ap.add_argument("--window", type=int, default=int(os.getenv("TRANS_WINDOW_MIN","45")), help="Backfill window minutes")
    return ap.parse_args()

def main():
    args = parse_args()
    asyncio.run(run(args.folder, args.window))

if __name__ == "__main__":
    main()