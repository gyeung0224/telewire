#!/usr/bin/env python3
from __future__ import annotations
import asyncio, os, signal, sqlite3, json, csv, sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional, Dict
from fastapi import FastAPI, HTTPException, Form, Request
from fastapi.responses import HTMLResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader, select_autoescape
from dotenv import load_dotenv

from tca.web.module.translationEdit import load_translation_rows, upsert_translation_row, delete_translation_row
from tca.db.core import ensure_schema

# --------------------
# --- env / config ---
# --------------------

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

PROJECT_ROOT = Path(__file__).resolve().parents[2]

DB_PATH = os.getenv("DB_PATH", "./data/feed.db")
ensure_schema(DB_PATH)

LOG_DIR = Path(os.getenv("LOG_DIR", "./data/logs"))
FOLDERS = [x.strip() for x in (os.getenv("FOLDER_NAMES","").split(",")) if x.strip()] # all the tg folders for collection
TRANS_BIN = os.getenv("TCA_PYTHON_BIN") or sys.executable # the venv path to run translator and collector
TRANS_MOD = "tca.workers.translator"
COLLECT_BIN = TRANS_BIN
COLLECT_MOD = "tca.workers.collector"
DEFAULT_WINDOW = int(os.getenv("TCA_TRANS_DEFAULT_WINDOW", os.getenv("TRANS_WINDOW_MIN", "60")))
PID_DIR = Path(os.getenv("TCA_PID_DIR","./data/run"))
PID_DIR.mkdir(parents=True, exist_ok=True)
CURATED_CSV = os.getenv("TCA_CHANNEL_CSV", "./tca/channels.csv")
limit_after = 1000 # number of messages displayed after translation begins
folder_windows: dict[str, int] = {}

# helper for reading a name, return whether its true or false in env
def getenv_bool(name: str, default: bool=False) -> bool:
    v = os.getenv(name, str(default))
    return str(v).strip().lower() in {"1","true","yes","on"}

# ------------------
# --- templating ---
# ------------------

# Set jinja2 environment
TEMPLATES_DIR = Path(__file__).parent / "templates"
env = Environment(
    loader=FileSystemLoader(str(TEMPLATES_DIR)),
    autoescape=select_autoescape(["html", "xml"]),
)

templates = Jinja2Templates(directory=TEMPLATES_DIR)

# ---------------
# --- helpers ---
# ---------------

# A background task to auto stop the translator and collector after some hours, default to 10 hours (36000 seconds)
async def auto_stop_task(folder: str, delay_seconds: int = 36000):
    print(f"[DBG]: Auto-stop timer started for folder '{folder}' ({delay_seconds}s)")
    await asyncio.sleep(delay_seconds)
    
    print(f"[DBG]: 10 hours reached! Auto-stopping folder '{folder}'...")
    stop_translator(folder)

    if not running_folders():
        print("[DBG]: No more running folders. Auto-stopping collector...")
        stop_collector() # note that collector is global for all folders, so only stop it when there is no active folder

# connect to db
def db():
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn

# format a time string to a readable form
def fmt_iso(s: str | None) -> str | None:
    if not s:
        return None
    dt = datetime.fromisoformat(s)
    return dt.strftime("%Y-%m-%d %H:%M:%S")

# check if the folder is amoong the set folders at work, return boolean
def is_allowed_folder(folder: str) -> bool:
    return folder in FOLDERS

# input tg folder name, output path object of a pid file for the translation process of that folder
def pidfile(folder: str) -> Path:
    safe = folder.replace("/", "_")
    return PID_DIR / f"translator-{safe}.pid"

# read the content of the translator pid file (which should be the pid), return the int value
def read_pid(folder: str) -> Optional[int]:
    p = pidfile(folder)
    try:
        return int(p.read_text().strip())
    except Exception:
        return None

# input tg folder name, output path object of a pid file for the collector process (for all folders)
def collector_pidfile() -> Path:
    return PID_DIR / "collector.pid"

# read content of the collector pid file, in a way similar to read_pid
def collector_read_pid() -> Optional[int]:
    p = collector_pidfile()
    try:
        return int(p.read_text().strip())
    except Exception:
        return None

# check if a process is alive (exist) by using its pid
def is_alive(pid: Optional[int]) -> bool:
    if not pid or pid <= 0:
        return False
    
    if os.name == "nt":
        import ctypes
        
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
                    
    try:
        # kill (pid,0) here doesnt really kill anything, just check if exist
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (ProcessLookupError, OSError):
        return False


# start translator, output a dict with status
async def start_translator(folder: str, window: int) -> Dict[str, str]:
    print("[DBG]: Translator start", flush=True)
    if not is_allowed_folder(folder):
        raise HTTPException(400, "Unknown folder")
    pf = pidfile(folder)
    if is_alive(read_pid(folder)):
        return {"status":"already_running"}

    # compile command of calling a translator for a specific folder
    cmd = [TRANS_BIN, "-m", TRANS_MOD, "--folder", folder, "--window", str(window)]

    # open the files to write logs and errs for translators of each TG folder
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    stdout = open(LOG_DIR / f"translator-{folder}.log", "ab", buffering=0)
    stderr = open(LOG_DIR / f"translator-{folder}.err", "ab", buffering=0)

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=stdout,
        stderr=stderr,
        start_new_session=True,
        env=os.environ.copy(),
        cwd=str(PROJECT_ROOT),
    )
    pf.write_text(str(proc.pid))
    return {"status":"started", "pid": str(proc.pid)}

# stop translator, output a dict with status
def stop_translator(folder: str) -> Dict[str, str]:
    if not is_allowed_folder(folder):
        raise HTTPException(400, "Unknown folder")
    pid = read_pid(folder)
    if not is_alive(pid):
        try:
            pidfile(folder).unlink(missing_ok=True)
        finally:
            return {"status":"not_running"}
    try:
        os.kill(pid, signal.SIGTERM) # type: ignore
    except Exception:
        pass
    return {"status":"stopping", "pid": str(pid)}

# start the single global collector; return status
async def start_collector(window: int) -> Dict[str, str]:
    print("[DBG]: Collector start", flush=True)
    pf = collector_pidfile()
    if is_alive(collector_read_pid()):
        return {"status": "already_running"}

    cmd = [COLLECT_BIN, "-m", COLLECT_MOD, "--window", str(window)]

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    stdout = open(LOG_DIR / "collector.log", "ab", buffering=0)
    stderr = open(LOG_DIR / "collector.err", "ab", buffering=0)

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=stdout,
        stderr=stderr,
        start_new_session=True,
        env=os.environ.copy(),
        cwd=str(PROJECT_ROOT),
    )
    pf.write_text(str(proc.pid))
    print("[DBG]: Collector run to end", flush=True)
    return {"status": "started", "pid": str(proc.pid)}

# stop the single global collector, return status
def stop_collector() -> Dict[str, str]:
    pid = collector_read_pid()
    if not is_alive(pid):
        try:
            collector_pidfile().unlink(missing_ok=True)
        finally:
            return {"status": "not_running"}
    try:
        os.kill(pid, signal.SIGTERM) # type:ignore
    except Exception:
        pass
    return {"status": "stopping", "pid": str(pid)}

# return a dict with folder names and time of last message
def last_seen_by_folder(conn: sqlite3.Connection) -> Dict[str, Optional[str]]:
    out: Dict[str, Optional[str]] = {}
    for f in FOLDERS:
        row = conn.execute("SELECT MAX(date_utc) AS last FROM messages WHERE folder = ?", (f,)).fetchone()
        out[f] = fmt_iso(row["last"]) if row and row["last"] else None
    return out

# ------------------------------------
# --- curated channel translations ---
# ------------------------------------

# Create two global vars as memory storing the curated channel names
_cur_by_id: dict[int, str] = {}
_cur_by_username: dict[str, str] = {}

# Load curated channel names from CSV into memory
def _load_curated_csv() -> None:
    global _cur_by_id, _cur_by_username
    _cur_by_id = {}
    _cur_by_username = {}

    p = Path(CURATED_CSV)
    if not p.exists():
        return

    with p.open("r", encoding="utf-8", newline="") as f:
        # filter out comment lines and blank lines
        filtered = (line for line in f if line.strip() and not line.lstrip().startswith("#"))
        reader = csv.DictReader(filtered)

        for row in reader:
            if not row:
                continue

            raw_id = (row.get("chat_id") or "").strip()
            raw_user = (row.get("username") or "").strip()
            title = (row.get("title_display") or "").strip()

            if not title:
                continue

            if raw_id:
                try:
                    cid = int(raw_id)
                    _cur_by_id[cid] = title
                except ValueError:
                    pass

            if raw_user:
                _cur_by_username[raw_user.lower()] = title

# load once when code start
_load_curated_csv()

# Input chat id or username, return curated title
def curated_title(chat_id: int | None, username: str | None, fallback: str) -> str:
    if chat_id is not None and chat_id in _cur_by_id:
        return _cur_by_id[chat_id]
    if username:
        key = username.strip().lower()
        if key in _cur_by_username:
            return _cur_by_username[key]
    return fallback

# -------------------
# --- FastAPI app ---
# -------------------

app = FastAPI()

# connect to static folder
static_dir = Path(__file__).parent / "static"
static_dir.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

# to initialise the home page
@app.get("/", response_class=HTMLResponse)
async def home():
    with db() as conn:
        last_map = last_seen_by_folder(conn)
        statuses = {}
        for f in FOLDERS:
            statuses[f] = "running" if is_alive(read_pid(f)) else "stopped"
    tpl = env.get_template("react_stream.html")
    return tpl.render(
        folders=FOLDERS,
        statuses=statuses,
        last_seen=last_map,
        default_window=DEFAULT_WINDOW,
        react_enabled=True,
    )

# set up translation page
@app.get("/translation", response_class=HTMLResponse)
def translation_index(request: Request):
    rows = load_translation_rows()
    tpl = env.get_template("translation.html")
    return tpl.render(
        request=request,
        rows=rows,
        flash=None,
        error=None,
    )
    
# translation - add
@app.post("/translation/add", response_class=HTMLResponse)
def translation_add(request: Request,
                    id: str = Form(""),
                    handle: str = Form(""),
                    translation: str = Form(""),           
                    importance: str = Form("0")):
    
    id = (id or "").strip()
    handle = (handle or "").strip()
    translation = (translation or "").strip()
    importance = (importance or "0").strip()
    
    if not (id or handle or translation):
        rows = load_translation_rows()
        return templates.TemplateResponse(request, "translation.html", {
            "rows": rows,
            "flash": None,
            "error": "All fields cannot be empty"
        })

    changed = upsert_translation_row(id, handle, translation, importance)

    rows = load_translation_rows()
    return templates.TemplateResponse(request, "translation.html", {
        "rows": rows,
        "flash": "Saved" if changed else "No change",
        "error": None
    })

# translation - delete
@app.post("/translation/delete", response_class=HTMLResponse)
def translation_delete(request: Request,
                       handle: str = Form("")):
    handle = (handle or "").strip()
    ok = delete_translation_row(handle)
    rows = load_translation_rows()
    return templates.TemplateResponse(request, "translation.html", {
        "rows": rows,
        "flash": "Deleted" if ok else "Nothing deleted",
        "error": None
    })

# start the translator and the collector if not started already
@app.post("/start", response_class=HTMLResponse)
async def start(folder: str = Form(...), window: int = Form(DEFAULT_WINDOW)):
    folder_windows[folder] = window
    
    res_t = await start_translator(folder, window)
    print ("[dbg] strated translator")

    if not is_alive(collector_read_pid()):
        await start_collector(window)
        print ("[dbg] strated collector")

    if res_t.get("status") == "started":
        asyncio.create_task(auto_stop_task(folder, delay_seconds=36000))

    with db() as conn:
        last_map = last_seen_by_folder(conn)
    tpl = env.get_template("_controls.html")
    return tpl.render(
        folder=folder,
        status="running" if is_alive(read_pid(folder)) else "stopped",
        last_seen_val=last_map.get(folder),
        default_window=window,
    )

# stop a translator
@app.post("/stop", response_class=HTMLResponse)
async def stop(folder: str = Form(...)):
    res_t = stop_translator(folder)

    if not running_folders():
        res_c = stop_collector()
    else:
        res_c = {"status": "still_needed"}

    with db() as conn:
        last_map = last_seen_by_folder(conn)
    tpl = env.get_template("_controls.html")
    return tpl.render(
        folder=folder,
        status="running" if is_alive(read_pid(folder)) else "stopped",
        last_seen_val=last_map.get(folder),
        default_window=DEFAULT_WINDOW,
    )

# Restart endpoint
# The restart endpoint here is for closing the app
# When it's run as a service the service will auto restart the app
@app.post("/restart")
async def restart_app(request: Request):
    
    # Check if origin of request not from host, deny request
    origin = request.headers.get("origin")
    host = request.headers.get("host")
    
    if origin and host and origin not in {
        f"http://{host}",
        f"https://{host}",
    }:
        raise HTTPException(status_code=403, detail="Invalid origin")
    
    # stop translators and collectors
    active_folders = running_folders()
    translator_results = {}
    
    for folder in active_folders:
        translator_results[folder] = stop_translator(folder)
        
    collector_result = stop_collector()
    
    async def wait_for_workers_to_stop(
        folders: list[str],
        timeout_seconds: float = 5.0,
    ) -> None:
        loop = asyncio.get_running_loop()
        
        # deadline is current time + timeout seconds
        deadline = loop.time() + timeout_seconds
        
        while loop.time() < deadline:
            translators_alive = any(
                is_alive(read_pid(folder))
                for folder in folders
            )
            
            collector_alive = is_alive(collector_read_pid())
            
            if not translators_alive and not collector_alive:
                return
            await asyncio.sleep(0.2)
    
    async def shutdown_after_response():
        # give workers time to close
        await wait_for_workers_to_stop(
            active_folders,
            timeout_seconds=5.0,
        )
        
        for folder in active_folders:
            pidfile(folder).unlink(missing_ok=True)
        
        collector_pidfile().unlink(missing_ok=True)
        
        os.kill(os.getpid(), signal.SIGTERM)
    
    asyncio.create_task(shutdown_after_response())
    
    return JSONResponse({
        "status": "restarting",
        "message": "Workers stopped. TCA web app is restarting",
        "translators": translator_results,
        "collector": collector_result,
    })

# -------------------------------------
# --- Multiple folders view helpers ---
# -------------------------------------

# return a list of folders that is actively translating
def running_folders() -> list[str]:
    # uses read_pid/is_alive already present
    return [f for f in FOLDERS if is_alive(read_pid(f))]

# fetch all rows before starting translation; for initial display when the stream started
def rows_recent_multi(conn: sqlite3.Connection, folders: list[str], limit: int, minutes_back: int | None) -> list[dict]:
    if not folders:
        return []
    
    params: list[str | int]= list(folders)
    time_clause = ""
    
    if minutes_back is not None:
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=minutes_back)).isoformat(timespec="seconds")
        time_clause = "AND date_utc > ?"
        params.append(cutoff)

    params.append(limit)
    qs = ",".join("?" for _ in folders)
    
    rows = conn.execute(
        f"""SELECT id,
                     chat_id,
                     chat_username,
                     date_utc,
                     chat_title,
                     text_original,
                     text_translated,
                     link,
                     folder
              FROM messages
              WHERE folder IN ({qs})
                {time_clause}
              ORDER BY date_utc DESC
              LIMIT ?""",
            tuple(params),
    ).fetchall()

    out: list[dict] = []
    for r in rows:
        d = dict(r)
        d["chat_title"] = curated_title(
            d.get("chat_id"),
            d.get("chat_username"),
            d.get("chat_title"), # type:ignore
        )
        out.append(d)
    return out

# fetch all rows in specific folders since specific time; for catching new messages when the stream started
def rows_since_multi(conn: sqlite3.Connection, folders: list[str], since_iso: str, limit: int = 200) -> list[dict]:
    if not folders:
        return []
    qs = ",".join("?" for _ in folders)
    rows = conn.execute(
        f"""SELECT id,
                     chat_id,
                     chat_username,
                     date_utc,
                     chat_title,
                     text_original,
                     text_translated,
                     link,
                     folder,
                     COALESCE(translated_at, date_utc) AS fresh_ts
              FROM messages
              WHERE folder IN ({qs})
                AND COALESCE(translated_at, date_utc) > ?
              ORDER BY fresh_ts ASC
              LIMIT ?
              """,
        (*folders, since_iso, limit),
    ).fetchall()

    out: list[dict] = []
    for r in rows:
        d = dict(r)
        d["chat_title"] = curated_title(
            d.get("chat_id"),
            d.get("chat_username"),
            d.get("chat_title"), # type:ignore
        )
        out.append(d)
    return out

# React helper for converting (serialise) an object to frontend friendly structure
# basically it's removing all those unwanted bits in the input dict and just get the wanted bits
def serialise_row(d: dict) -> dict:
    return {
        "id": d.get("id"),
        "folder": d.get("folder"),
        "date_utc": d.get("date_utc"),
        "fresh_ts": d.get("fresh_ts"),
        "chat_id": d.get("chat_id"),
        "chat_username": d.get("chat_username"),
        "chat_title":d.get("chat_title"),
        "text_original":d.get("text_original"),
        "text_translated":d.get("text_translated"),
        "link":d.get("link"),
    }

# -------------------------------------
# --- Multiple folders view endpoints ---
# -------------------------------------

# react initial rows
@app.get("/rows.json")
async def rows_json(limit:int = 1000):
    with db() as conn:
        rows = []
        active = running_folders()
        if active:
            for f in active:
                custom_window = folder_windows.get(f, DEFAULT_WINDOW)
                rows.extend(rows_recent_multi(conn, [f], limit=limit, minutes_back=custom_window))

            rows.sort(key=lambda r: r.get("date_utc") or "", reverse=True)
            rows=rows[:limit]
    
    return JSONResponse({"rows":rows}) # return those rows as a json

# react SSE endpoint
@app.get("/stream.json")
async def stream_json():
    async def event_stream():
        cursor = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat(timespec="seconds")
        last_sent = datetime.now(timezone.utc)
        
        previous_active = set(running_folders())

        yield "retry: 2000\n\n"

        while True:
            await asyncio.sleep(2.0)
            now = datetime.now(timezone.utc)

            current_active = set(running_folders())
            fresh: list[dict] = []
            
            newly_started = list(current_active - previous_active)
            if newly_started:
                with db() as conn:
                    for f in newly_started:
                        custom_window = folder_windows.get(f, DEFAULT_WINDOW)
                        fresh.extend(rows_recent_multi(conn, [f], limit=limit_after, minutes_back=custom_window))
            
            previous_active = current_active
            
            if current_active:
                with db() as conn:
                    live_rows = rows_since_multi(conn, list(current_active), cursor, limit=limit_after)
                    if live_rows:
                        fresh.extend(live_rows)
                        last_live = live_rows[-1]
                        cursor = last_live.get("fresh_ts") or last_live.get("date_utc") or cursor

            if fresh:
                # turn the row data to one optimised for frontend showing. Payload rows is a list of dict
                serialised_rows = [serialise_row(r) for r in fresh]
                payload = {"rows": serialised_rows, "cursor": cursor}
                yield f"event: rows\ndata: {json.dumps(payload)}\n\n"
                last_sent = now
                continue

            # heartbeat
            if (now - last_sent).total_seconds() > 20:
                yield ": heartbeat\n\n"
                last_sent = now

    resp = StreamingResponse(event_stream(), media_type="text/event-stream")
    resp.headers["X-Accel-Buffering"] = "no" # do not buffer this so new events appear instantly
    resp.headers["Content-Type"] = "text/event-stream; charset=utf-8"
    resp.headers["Connection"] = "keep-alive"
    resp.headers["Cache-Control"] = "no-cache, no-transform" # just for proxy friendly

    return resp