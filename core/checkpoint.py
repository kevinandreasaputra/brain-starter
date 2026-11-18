"""Anti-context-drift checkpoints.

At 40-50% context usage an agent saves goal / done / next / files. Any later
session (or a fresh model) can resume from a ~120 token summary instead of
re-reading the whole conversation. Mirrored to JSON for recovery without SQLite.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import config, db, indexer


def _safe(task_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", task_id)[:80] or "task"


def _split_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        items = [str(v) for v in value]
    else:
        items = re.split(r"[,\n;]+", str(value))
    return [i.strip() for i in items if i and i.strip()]


def json_path(task_id: str, root: Path | str | None = None) -> Path:
    base = (Path(root) if root else config.project_root()) / "storage" / "checkpoints"
    return base / f"{_safe(task_id)}.json"


def save(task_id: str, goal: str, done: str = "", next_steps: str = "",
         files="", project_dir: str | None = None, pct_context: int | None = None,
         root: Path | str | None = None) -> dict:
    root = Path(root) if root else config.project_root()
    task_id = (task_id or "").strip()
    if not task_id:
        raise ValueError("task_id is required")

    record = {
        "task_id": task_id,
        "project_dir": project_dir or str(config.project_root()),
        "goal": (goal or "").strip(),
        "done": (done or "").strip(),
        "next_steps": (next_steps or "").strip(),
        "files": _split_list(files),
        "pct_context": int(pct_context) if pct_context is not None else None,
        "updated_at": db.now_iso(),
    }

    conn = db.init_db(root)
    try:
        row = conn.execute("SELECT created_at FROM checkpoints WHERE task_id = ?", (task_id,)).fetchone()
        created_at = row["created_at"] if row else record["updated_at"]
        with conn:
            conn.execute(
                "INSERT INTO checkpoints(task_id, project_dir, goal, done, next_steps, files,"
                " pct_context, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(task_id) DO UPDATE SET project_dir=excluded.project_dir,"
                " goal=excluded.goal, done=excluded.done, next_steps=excluded.next_steps,"
                " files=excluded.files, pct_context=excluded.pct_context,"
                " updated_at=excluded.updated_at",
                (task_id, record["project_dir"], record["goal"], record["done"],
                 record["next_steps"], json.dumps(record["files"], ensure_ascii=False),
                 record["pct_context"], created_at, record["updated_at"]),
            )
        db.log_event(conn, "checkpoint_saved", record["goal"][:200], task_id=task_id)
    finally:
        conn.close()

    record["created_at"] = created_at
    path = json_path(task_id, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    record["path"] = str(path)
    # Mirror into FTS5 so a fresh session can find this memory with `brain search`.
    # Indexing must never make a checkpoint fail, hence the broad guard.
    try:
        indexer.index_checkpoint(task_id, root)
    except Exception:  # noqa: BLE001 - best effort mirror
        pass
    return record


def _from_row(row) -> dict:
    data = dict(row)
    try:
        data["files"] = json.loads(data.get("files") or "[]")
    except ValueError:
        data["files"] = _split_list(data.get("files"))
    return data


def load(task_id: str, root: Path | str | None = None) -> dict | None:
    root = Path(root) if root else config.project_root()
    conn = db.init_db(root)
    try:
        row = conn.execute("SELECT * FROM checkpoints WHERE task_id = ?", (task_id,)).fetchone()
    finally:
        conn.close()
    if row:
        return _from_row(row)
    path = json_path(task_id, root)
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
    return None


def latest(root: Path | str | None = None, project_dir: str | None = None) -> dict | None:
    conn = db.init_db(root)
    try:
        if project_dir:
            row = conn.execute(
                "SELECT * FROM checkpoints WHERE project_dir LIKE ? "
                "ORDER BY updated_at DESC LIMIT 1",
                (f"%{project_dir.rstrip('/')}",),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM checkpoints ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
    finally:
        conn.close()
    return _from_row(row) if row else None


def recent(limit: int = 10, root: Path | str | None = None) -> list[dict]:
    conn = db.init_db(root)
    try:
        rows = conn.execute(
            "SELECT * FROM checkpoints ORDER BY updated_at DESC LIMIT ?", (max(1, int(limit)),)
        ).fetchall()
    finally:
        conn.close()
    return [_from_row(r) for r in rows]
