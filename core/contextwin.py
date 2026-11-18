"""Real context-window measurement for the running OpenCode session.

Why this module exists: agents kept *guessing* how full their context was and then
stopped working for a reason that does not exist. OpenCode auto-compacts, so a full
window is not a wall - but a wrong number is still a lie in the memory file.

So measure it instead of estimating it. OpenCode stores every message in
`~/.local/share/opencode/opencode.db`. For each assistant message it records the real
prompt size (`tokens.cache.read + tokens.input`), and it inserts a `compaction` row
whenever it summarises history. That gives two hard facts per session:

* how big the context is right now (last assistant message)
* where the ceiling sits (the prompt size just before each compaction)

Stdlib only, read-only, and never fatal: if the DB is missing or unreadable this
returns None so callers can say "unknown" instead of inventing a percentage.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

# Fallback ceiling only used when the database has no compaction history to learn from.
ASSUMED_THRESHOLD = 170_000
# Above this share of the ceiling a checkpoint is worth refreshing (drift insurance).
CHECKPOINT_HINT_PCT = 60

# Why the last `current()` call could not measure (None when it succeeded).
last_error: str | None = None


def db_path() -> Path | None:
    # BRAIN_OPENCODE_DB lets a caller (selftest, or a machine with a custom data dir)
    # point at a specific OpenCode database.
    override = os.environ.get("BRAIN_OPENCODE_DB")
    if override:
        path = Path(override).expanduser()
        return path if path.is_file() else None
    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base) if base else Path.home() / ".local" / "share"
    path = root / "opencode" / "opencode.db"
    return path if path.is_file() else None


def _connect(path: Path) -> sqlite3.Connection:
    """Read-only handle on OpenCode's DB, retried: the live server holds the WAL lock.

    A read-only open still needs the `-shm` file, so it can fail transiently while the
    harness is mid-write. One failed probe must not be reported as "no data", so retry
    a couple of times before giving up.
    """
    last: sqlite3.Error | None = None
    for attempt in range(3):
        try:
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=8)
            conn.row_factory = sqlite3.Row
            return conn
        except sqlite3.Error as exc:  # busy / cannot open the -shm
            last = exc
            time.sleep(0.25 * (attempt + 1))
    raise last if last else sqlite3.Error("unable to open opencode.db")


def _used_tokens(data: str) -> int | None:
    """Real prompt size of one assistant message: cache_read + new input."""
    try:
        payload = json.loads(data)
    except (TypeError, ValueError):
        return None
    tokens = payload.get("tokens") or {}
    cache = (tokens.get("cache") or {}).get("read") or 0
    inp = tokens.get("input") or 0
    total = int(cache) + int(inp)
    return total or None


def observed_threshold(conn: sqlite3.Connection, session_id: str | None = None) -> tuple[int, str]:
    """Learn the real ceiling from where past compactions actually triggered.

    Returns (tokens, source). Committed history beats a constant: the number is what
    the harness really did, not what a doc said it would do.
    """
    sql = ("SELECT session_id, seq, type, data FROM session_message WHERE type IN "
           "('assistant','compaction')" + (" AND session_id = ?" if session_id else "")
           + " ORDER BY session_id, seq")
    params = (session_id,) if session_id else ()
    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.Error:
        rows = []
    last_used: dict[str, int] = {}
    marks: list[int] = []
    for row in rows:
        sid = row["session_id"]
        if row["type"] == "assistant":
            used = _used_tokens(row["data"])
            if used:
                last_used[sid] = used
        else:
            used = last_used.get(sid)
            if used:
                marks.append(used)
    if marks:
        return max(marks), f"observed over {len(marks)} compaction(s)"
    return ASSUMED_THRESHOLD, "assumed (no compaction history yet)"


ENV_SESSION_KEYS = ("OPENCODE_SESSION_ID", "BRAIN_SESSION_ID")


def env_session() -> str | None:
    """The session id of the caller, when the harness puts it in the environment.

    OpenCode exports `OPENCODE_SESSION_ID` to everything it spawns (the shell tool at
    least), which is exact - far better than guessing "newest session in this folder".
    """
    for key in ENV_SESSION_KEYS:
        value = (os.environ.get(key) or "").strip()
        if value.startswith("ses"):
            return value
    return None


def _newest_session(conn: sqlite3.Connection, directory: str | None) -> sqlite3.Row | None:
    """Newest session in `directory`, ranked by real message activity.

    `session_v2.time_updated` moves for reasons other than a new turn, so rank by the
    newest message timestamp and fall back to time_updated for quiet sessions.
    """
    sql = ("SELECT v.id, v.title, v.directory FROM session_v2 v"
           + (" WHERE v.directory LIKE ?" if directory else "")
           + " ORDER BY COALESCE((SELECT max(m.time_created) FROM session_message m"
           " WHERE m.session_id = v.id), v.time_updated) DESC LIMIT 1")
    params = (f"%{directory}%",) if directory else ()
    return conn.execute(sql, params).fetchone()


def current(session_id: str | None = None, directory: str | None = None) -> dict | None:
    """Measured context usage of one session (default: the calling session).

    Resolution order: explicit `session_id` -> `OPENCODE_SESSION_ID` from the
    environment -> newest session of `directory` (by real message activity).

    Returns None (never a guess) when the DB cannot be read; `last_error` then says why.
    """
    global last_error
    last_error = None
    path = db_path()
    if not path:
        last_error = (f"no OpenCode database at {os.environ.get('BRAIN_OPENCODE_DB')}"
                      if os.environ.get("BRAIN_OPENCODE_DB") else
                      f"opencode.db not found ({db_path()})")
        return None
    try:
        conn = _connect(path)
    except sqlite3.Error as exc:
        last_error = f"opencode.db unreadable: {exc}"
        return None
    try:
        wanted = (session_id or "").strip() or env_session()
        source_of_session = "argument" if (session_id or "").strip() else (
            f"env {ENV_SESSION_KEYS[0]}" if env_session() else "newest in directory")
        row = None
        if wanted:
            row = conn.execute(
                "SELECT id, title, directory FROM session_v2 WHERE id = ?", (wanted,)
            ).fetchone()
            if row is None:  # stale env (old session id): fall back instead of failing
                last_error = f"session {wanted} not in opencode.db; used newest in directory"
                row = _newest_session(conn, directory)
                source_of_session = "newest in directory (stale session hint)"
        else:
            row = _newest_session(conn, directory)
        if not row:
            last_error = f"no session found (directory={directory!r}, session={session_id!r})"
            return None
        sid = row["id"]
        # the newest assistant turn may still be streaming (no token counts yet), so walk
        # back until a completed turn with real usage shows up
        used = None
        for msg in conn.execute(
                "SELECT data FROM session_message WHERE session_id = ? AND type = 'assistant'"
                " ORDER BY seq DESC LIMIT 5", (sid,)).fetchall():
            used = _used_tokens(msg["data"])
            if used:
                break
        compactions = conn.execute(
            "SELECT count(*) AS n FROM session_message WHERE session_id = ? AND type = 'compaction'",
            (sid,)
        ).fetchone()["n"]
        threshold, source = observed_threshold(conn, sid)
        if not used:
            # no completed turn yet in this session: fall back to the learned ceiling only
            return {"session_id": sid, "title": row["title"], "used_tokens": None,
                    "threshold_tokens": threshold, "pct": None,
                    "threshold_source": source, "compactions": compactions,
                    "session_source": source_of_session,
                    "note": "no completed assistant turn in this session yet"}
        return {
            "session_id": sid,
            "title": row["title"],
            "used_tokens": used,
            "threshold_tokens": threshold,
            "pct": round(used / threshold * 100) if threshold else None,
            "remaining_tokens": max(0, threshold - used),
            "threshold_source": source,
            "compactions": compactions,
            "session_source": source_of_session,
            "measured_from": "opencode.db (tokens.cache.read + tokens.input of the last turn)",
        }
    except sqlite3.Error as exc:
        last_error = f"opencode.db query failed: {exc}"
        return None
    finally:
        conn.close()


def hint(info: dict | None) -> str | None:
    """One honest line for agents that must not guess."""
    if not info or info.get("pct") is None:
        return None
    pct = info["pct"]
    return (f"context {pct}% ({info['used_tokens']:,}/{info['threshold_tokens']:,} tokens, "
            f"{info['compactions']} auto-compaction(s) so far - measured)")
