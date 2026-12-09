# A helper module for sql applications
from __future__ import annotations
import re
from pathlib import Path
import sqlite3

DEFAULT_SQL_DIR = Path(__file__).resolve().parent / "migrations"

# a helper to connect to the db at db_path
def get_conn(db_path: str | Path) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn

# a generator to output a set of path objects marked with numbers from a path
def _iter_migrations(sql_dir: Path):
    pat = re.compile(r"^V(\d+)__.*\.sql$", re.IGNORECASE)
    migrations = []
    for p in sorted(sql_dir.glob("V*__*.sql")):
        m = pat.match(p.name)
        if m:
            migrations.append((int(m.group(1)), p))
    for ver, p in sorted(migrations, key=lambda x: x[0]):
            yield ver, p

# a helper to run the sql file
def _run_sql_file(conn: sqlite3.Connection, path: Path) -> None:
    with path.open("r", encoding="utf-8") as f:
        conn.executescript(f.read())

# a versioning manager to update db version by running the sqls if necessary
def ensure_schema(
    db_path: str | Path,
    sql_dir: str | Path = DEFAULT_SQL_DIR,
) -> None:
    sql_dir = Path(sql_dir)
    sql_dir.mkdir(parents=True, exist_ok=True)
    with get_conn(db_path) as conn:
        (current_version,) = conn.execute("PRAGMA user_version;").fetchone()
        for ver, path in _iter_migrations(sql_dir):
            if ver > current_version:
                _run_sql_file(conn, path)
                conn.execute(f"PRAGMA user_version = {ver};")
        conn.commit()