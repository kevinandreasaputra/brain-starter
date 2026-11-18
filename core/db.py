"""SQLite + FTS5 storage for brain.

Design notes (Celeron N4020 / 4GB friendly):
  * WAL + synchronous=NORMAL: many readers, one short writer, crash safe enough.
  * busy_timeout: concurrent agents never crash with "database is locked".
  * knowledge_fts is a standalone FTS5 table (duplicated text, trivial disk cost)
    kept in sync by triggers -- no chance of external-content corruption.
  * Upserts are explicit SELECT/UPDATE (not ON CONFLICT) so triggers always fire.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path

from . import config

SCHEMA_VERSION = "2"

_MIGRATIONS = {
    "employees": [
        ("weight", "TEXT NOT NULL DEFAULT 'heavy'"),
        ("worker_pid", "INTEGER"),
    ],
    "tasks": [
        ("session_id", "TEXT"),
        ("agent_pid", "INTEGER"),
        ("dry_run", "INTEGER NOT NULL DEFAULT 0"),
        ("attempts", "INTEGER NOT NULL DEFAULT 0"),
        ("started_at", "TEXT"),
        ("finished_at", "TEXT"),
    ],
    "handoffs": [
        ("warnings", "TEXT NOT NULL DEFAULT '[]'"),
    ],
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS knowledge_items (
    id         TEXT PRIMARY KEY,
    category   TEXT NOT NULL,
    title      TEXT NOT NULL DEFAULT '',
    tags       TEXT NOT NULL DEFAULT '',
    content    TEXT NOT NULL DEFAULT '',
    file_path  TEXT,
    updated_at TEXT NOT NULL,
    hash       TEXT,
    chunk      INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_knowledge_category ON knowledge_items(category);
CREATE INDEX IF NOT EXISTS idx_knowledge_file ON knowledge_items(file_path);

CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
    id UNINDEXED,
    category,
    title,
    tags,
    content,
    tokenize='porter unicode61'
);

CREATE TRIGGER IF NOT EXISTS knowledge_ai AFTER INSERT ON knowledge_items BEGIN
    INSERT INTO knowledge_fts(id, category, title, tags, content)
    VALUES (new.id, new.category, new.title, new.tags, new.content);
END;

CREATE TRIGGER IF NOT EXISTS knowledge_au AFTER UPDATE ON knowledge_items BEGIN
    DELETE FROM knowledge_fts WHERE id = old.id;
    INSERT INTO knowledge_fts(id, category, title, tags, content)
    VALUES (new.id, new.category, new.title, new.tags, new.content);
END;

CREATE TRIGGER IF NOT EXISTS knowledge_ad AFTER DELETE ON knowledge_items BEGIN
    DELETE FROM knowledge_fts WHERE id = old.id;
END;

CREATE TABLE IF NOT EXISTS employees (
    id                  TEXT PRIMARY KEY,
    name                TEXT NOT NULL DEFAULT '',
    role                TEXT NOT NULL DEFAULT '',
    department          TEXT NOT NULL DEFAULT '',
    allowed_skills      TEXT NOT NULL DEFAULT '[]',
    assigned_project_dir TEXT,
    status              TEXT NOT NULL DEFAULT 'IDLE',
    current_task_id     TEXT,
    active_pid          INTEGER,
    harness_session_id  TEXT,
    priority            INTEGER NOT NULL DEFAULT 3,
    weight              TEXT NOT NULL DEFAULT 'heavy',
    worker_pid          INTEGER,
    created_at          TEXT,
    updated_at          TEXT
);
CREATE INDEX IF NOT EXISTS idx_employees_status ON employees(status);

CREATE TABLE IF NOT EXISTS tasks (
    id             TEXT PRIMARY KEY,
    pipeline_id    TEXT,
    step_order     INTEGER NOT NULL DEFAULT 0,
    title          TEXT NOT NULL DEFAULT '',
    assigned_to    TEXT,
    project_dir    TEXT,
    priority       INTEGER NOT NULL DEFAULT 3,
    status         TEXT NOT NULL DEFAULT 'PENDING',
    prompt_payload TEXT,
    review_notes   TEXT,
    session_id     TEXT,
    agent_pid      INTEGER,
    dry_run        INTEGER NOT NULL DEFAULT 0,
    attempts       INTEGER NOT NULL DEFAULT 0,
    started_at     TEXT,
    finished_at    TEXT,
    created_at     TEXT,
    updated_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_pipeline ON tasks(pipeline_id, step_order);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_employee ON tasks(assigned_to);

CREATE TABLE IF NOT EXISTS pipelines (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL DEFAULT '',
    project_dir TEXT,
    status      TEXT NOT NULL DEFAULT 'RUNNING',
    created_at  TEXT,
    updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS handoffs (
    id            TEXT PRIMARY KEY,
    task_id       TEXT NOT NULL,
    from_employee TEXT,
    to_employee   TEXT,
    summary       TEXT NOT NULL DEFAULT '',
    changed_files TEXT NOT NULL DEFAULT '[]',
    warnings      TEXT NOT NULL DEFAULT '[]',
    artifacts_path TEXT,
    status        TEXT NOT NULL DEFAULT 'DONE',
    created_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_handoffs_task ON handoffs(task_id);

CREATE TABLE IF NOT EXISTS checkpoints (
    task_id     TEXT PRIMARY KEY,
    project_dir TEXT,
    goal        TEXT NOT NULL DEFAULT '',
    done        TEXT NOT NULL DEFAULT '',
    next_steps  TEXT NOT NULL DEFAULT '',
    files       TEXT NOT NULL DEFAULT '[]',
    pct_context INTEGER,
    created_at  TEXT,
    updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    kind        TEXT NOT NULL,
    employee_id TEXT,
    task_id     TEXT,
    message     TEXT,
    data        TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
"""


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def db_path(root: Path | str | None = None) -> Path:
    root = Path(root) if root else config.project_root()
    return root / "storage" / "brain_memory.db"


def connect(root: Path | str | None = None) -> sqlite3.Connection:
    """Open a connection with WAL, sane pragmas and dict-like rows."""
    path = db_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA temp_store=MEMORY")
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Additive, idempotent migrations for workspaces created by older phases."""
    for table, columns in _MIGRATIONS.items():
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, declaration in columns:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")
    conn.commit()


def init_db(root: Path | str | None = None) -> sqlite3.Connection:
    conn = connect(root)
    try:
        conn.executescript(SCHEMA)
    except sqlite3.OperationalError as exc:  # pragma: no cover - build without FTS5
        raise RuntimeError(
            "SQLite build has no FTS5 support; install a python3 with FTS5 "
            f"(Debian/Ubuntu: apt install libsqlite3-dev). Original error: {exc}"
        ) from exc
    _migrate(conn)
    with conn:
        conn.execute(
            "INSERT INTO meta(key, value) VALUES('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (SCHEMA_VERSION,),
        )
    return conn


# --------------------------------------------------------------------------- meta

def get_meta(conn: sqlite3.Connection, key: str, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn: sqlite3.Connection, key: str, value) -> None:
    with conn:
        conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )


def log_event(conn, kind: str, message: str = "", employee_id=None, task_id=None, data=None) -> None:
    with conn:
        conn.execute(
            "INSERT INTO events(ts, kind, employee_id, task_id, message, data) "
            "VALUES(?,?,?,?,?,?)",
            (now_iso(), kind, employee_id, task_id, message,
             json.dumps(data, ensure_ascii=False) if data is not None else None),
        )


# ---------------------------------------------------------------------- knowledge

def get_item(conn, item_id: str):
    return conn.execute("SELECT * FROM knowledge_items WHERE id = ?", (item_id,)).fetchone()


def upsert_item(conn, *, item_id: str, category: str, title: str, tags: str,
                content: str, file_path: str | None, hash_: str | None,
                chunk: int = 0) -> str:
    """Insert or update one knowledge row; triggers keep FTS5 in sync."""
    ts = now_iso()
    existing = get_item(conn, item_id)
    with conn:
        if existing is None:
            conn.execute(
                "INSERT INTO knowledge_items(id, category, title, tags, content, file_path,"
                " updated_at, hash, chunk) VALUES(?,?,?,?,?,?,?,?,?)",
                (item_id, category, title, tags, content, file_path, ts, hash_, chunk),
            )
            return "inserted"
        conn.execute(
            "UPDATE knowledge_items SET category=?, title=?, tags=?, content=?, file_path=?,"
            " updated_at=?, hash=?, chunk=? WHERE id=?",
            (category, title, tags, content, file_path, ts, hash_, chunk, item_id),
        )
    return "updated"


def delete_item(conn, item_id: str) -> None:
    with conn:
        conn.execute("DELETE FROM knowledge_items WHERE id = ?", (item_id,))


def counts_by_category(conn) -> dict:
    rows = conn.execute(
        "SELECT category, COUNT(*) AS n FROM knowledge_items GROUP BY category ORDER BY category"
    ).fetchall()
    return {r["category"]: r["n"] for r in rows}


_TOKEN_RE = re.compile(r"[\w]+", re.UNICODE)


def build_match(query: str, mode: str = "AND") -> str:
    """Turn arbitrary user text into a safe FTS5 MATCH expression."""
    tokens = _TOKEN_RE.findall(query or "")
    if not tokens:
        return ""
    parts = ['"{}"*'.format(t.replace('"', '""')) for t in tokens[:12]]
    return (" %s " % mode).join(parts)


def search(conn, query: str, category: str | None = None, limit: int = 5):
    """Ranked FTS5 search. Returns list[dict]; empty list when nothing found."""
    match = build_match(query, "AND")
    if not match:
        return []
    rows = _run_search(conn, match, category, limit)
    if not rows:
        alt = build_match(query, "OR")
        if alt and alt != match:
            rows = _run_search(conn, alt, category, limit)
    return rows


def _run_search(conn, match: str, category: str | None, limit: int):
    sql = (
        "SELECT k.id, k.category, k.title, k.tags, k.file_path, k.chunk,"
        "       bm25(knowledge_fts) AS score,"
        "       snippet(knowledge_fts, 4, '\u27e6', '\u27e7', '\u2026', 16) AS snippet"
        "  FROM knowledge_fts JOIN knowledge_items k ON k.id = knowledge_fts.id"
        " WHERE knowledge_fts MATCH ?"
    )
    params: list = [match]
    if category:
        sql += " AND k.category = ?"
        params.append(category)
    sql += " ORDER BY score LIMIT ?"
    params.append(max(1, int(limit)))
    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError:
        return []
    out = []
    for r in rows:
        out.append({
            "id": r["id"],
            "category": r["category"],
            "title": r["title"],
            "tags": r["tags"],
            "file_path": r["file_path"],
            "chunk": r["chunk"],
            "score": round(-float(r["score"]), 4),
            "snippet": re.sub(r"\s+", " ", r["snippet"] or "").strip(),
        })
    return out
