"""MCP server over stdio (JSON-RPC 2.0), zero dependencies.

The client (OpenCode, Claude, agy, ...) spawns `python3 brain.py mcp` and speaks
newline-delimited JSON on stdin/stdout. stdout carries protocol frames only;
all logging goes to stderr.

Exposed tools are intentionally small and token-cheap: memory search/write,
checkpoints, workspace status and pipeline handoffs. `org assign` stays in the
CLI because it spends model tokens and starts background workers.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import traceback
from pathlib import Path

from . import checkpoint, config, db, governor, indexer, org, vault

SERVER_NAME = "brain"
SERVER_VERSION = "1.0.0"
PROTOCOL_VERSION = "2025-11-25"

INSTRUCTIONS = (
    "brain is this workspace's memory and multi-agent office. "
    "Search memory before building (brain_search), record reusable failures, "
    "references and decisions with brain_vault_add, and checkpoint long tasks so state "
    "cannot drift (brain_checkpoint_save). NEVER guess context usage: call brain_ctx, which "
    "MEASURES the real window from OpenCode's session database. OpenCode auto-compacts and "
    "keeps going, so a full context is not a reason to stop working. When an entry belongs "
    "to a specific project, pass its slug as 'project' so it gets tagged p:<slug> and stays "
    "routable (category 'project' = the project's identity card). "
    "Use brain_vault_show only for the "
    "specific item you need; output is capped. org_assign is CLI-only (it spawns "
    "workers and spends tokens)."
)

_CATEGORIES = ["failure", "reference", "decision", "academic", "project",
               "progress", "roadmap", "skill", "tool", "checkpoint"]
_VAULT_CATEGORIES = ["failure", "reference", "decision", "academic", "project"]

TOOLS = [
    {
        "name": "brain_init",
        "description": "Compact workspace status: root, skills/tools counts, vault counts, "
                       "RAM/governor verdict, employee states, active tasks, checkpoints.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "brain_search",
        "description": "Ranked FTS5 search across skills, tools, failures, references, "
                       "decisions, project progress logs, roadmaps and past session "
                       "checkpoints. Use before writing code and "
                       "before asking the user to repeat context; returns short snippets.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "keywords, not a sentence"},
                "category": {"type": "string", "enum": _CATEGORIES},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
            },
            "required": ["query"],
        },
    },
    {
        "name": "brain_vault_add",
        "description": "Write reusable knowledge to the vault (markdown on disk) and index it "
                       "for FTS5 immediately. One entry = one failure/reference/decision. "
                       "Category 'project' = durable identity/context card of a project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {"type": "string", "enum": _VAULT_CATEGORIES},
                "title": {"type": "string", "description": "short and specific"},
                "content": {"type": "string", "description": "symptom/cause/fix or decision + rationale"},
                "tags": {"type": "string", "description": "comma separated"},
                "project": {"type": "string",
                            "description": "project slug -> routing tag p:<slug>. "
                                           "Defaults to the active project; 'none' skips it."},
                "parent": {"type": "string", "description": "parent project slug if child of an umbrella project"},
                "subprojects": {"type": "string", "description": "comma-separated child slugs for parent project cards"},
            },
            "required": ["category", "title", "content"],
        },
    },
    {
        "name": "brain_vault_show",
        "description": "Read one knowledge item by id (full text capped at 12k chars). "
                       "Use only when the search snippet is not enough.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
    },
    {
        "name": "brain_vault_list",
        "description": "List recent vault entries (id, category, title, tags, path).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {"type": "string", "enum": _VAULT_CATEGORIES},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
            },
        },
    },
    {
        "name": "brain_ctx",
        "description": "MEASURED context-window usage of an OpenCode session (never an "
                      "estimate): used/threshold tokens, percentage and how many times it "
                      "auto-compacted. Omit session_id to read the newest session of this "
                      "project directory. A full window is NOT a wall: OpenCode compacts "
                      "automatically and keeps going.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "ses_... id (optional)"},
                "directory": {"type": "string",
                              "description": "directory whose newest session to read (optional)"},
            },
        },
    },
    {
        "name": "brain_checkpoint_save",
        "description": "Persist anti-drift state for a task: goal, done, next steps, files. "
                       "Overwrites the same task_id. If 'pct' is omitted the context "
                       "percentage is MEASURED from the OpenCode session (never guessed) and "
                       "reported back in 'context'; it is stored as null when unmeasurable.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "goal": {"type": "string"},
                "done": {"type": "string"},
                "next": {"type": "string"},
                "files": {"type": "array", "items": {"type": "string"}},
                "pct": {"type": "integer", "minimum": 0, "maximum": 100},
                "project": {"type": "string"},
            },
            "required": ["task_id", "goal"],
        },
    },
    {
        "name": "brain_checkpoint_load",
        "description": "Load the saved checkpoint for a task_id.",
        "inputSchema": {
            "type": "object",
            "properties": {"task_id": {"type": "string"}},
            "required": ["task_id"],
        },
    },
    {
        "name": "brain_checkpoint_list",
        "description": "List recent checkpoints (newest first).",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10}},
        },
    },
    {
        "name": "brain_reindex",
        "description": "Rescan skills, vault and tools/registry.json into SQLite FTS5. "
                       "Run after adding a skill, vault entry or tool by hand.",
        "inputSchema": {
            "type": "object",
            "properties": {"force": {"type": "boolean", "default": False}},
        },
    },
    {
        "name": "brain_org_status",
        "description": "Office snapshot: RAM/governor, employee states, active tasks and the "
                       "latest events. Read-only.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "brain_pipeline_status",
        "description": "Show a pipeline's steps, statuses and latest handoff summaries. "
                       "Defaults to the newest pipeline.",
        "inputSchema": {
            "type": "object",
            "properties": {"pipeline_id": {"type": "string"}},
        },
    },
    {
        "name": "brain_handoff",
        "description": "Latest handoff packet (summary, changed_files, warnings, status) for a task.",
        "inputSchema": {
            "type": "object",
            "properties": {"task_id": {"type": "string"}},
            "required": ["task_id"],
        },
    },
]


# ------------------------------------------------------------------- tool handlers

def _tool_init(_args) -> dict:
    root = config.project_root()
    conn = db.init_db(root)
    try:
        counts = db.counts_by_category(conn)
        employee_states = {row["status"]: row["n"] for row in conn.execute(
            "SELECT status, COUNT(*) AS n FROM employees GROUP BY status")}
        active = conn.execute(
            "SELECT COUNT(*) AS n FROM tasks WHERE status IN"
            " ('RUNNING','WAITING_REVIEW','QUEUED','REVISE')").fetchone()["n"]
        checkpoints = conn.execute("SELECT COUNT(*) AS n FROM checkpoints").fetchone()["n"]
        project = db.get_meta(conn, "current_project")
    finally:
        conn.close()

    skills = len(list((root / "skills").glob("*/SKILL.md")))
    try:
        tools = len(json.loads((root / "tools" / "registry.json").read_text(
            encoding="utf-8")).get("tools", []))
    except (OSError, ValueError):
        tools = 0

    snap = governor.snapshot()
    vault_text = " · ".join(f"{key} {value}" for key, value in sorted(counts.items()))
    employees_text = " · ".join(f"{key} {value}" for key, value in sorted(employee_states.items()))
    return {
        "root": str(root),
        "project": project,
        "skills": skills,
        "tools": tools,
        "vault": counts,
        "ram": {"percent": snap.get("ram_pct"), "line": governor.format_line(snap)},
        "governor": {
            "heavy_allowed": governor.can_spawn_worker("heavy")["allowed"],
            "light_allowed": governor.can_spawn_worker("light")["allowed"],
        },
        "employees": employee_states,
        "active_tasks": active,
        "checkpoints": checkpoints,
        "summary": (f"skills {skills} · tools {tools} · vault {vault_text} · "
                    f"employees {employees_text or 'none'} · active {active} · "
                    f"checkpoints {checkpoints}"),
    }


def _tool_search(args) -> list:
    query = str(args.get("query") or "").strip()
    if not query:
        raise ValueError("query is required")
    limit = max(1, min(20, int(args.get("limit") or 5)))
    category = args.get("category")
    if category and category not in _CATEGORIES:
        raise ValueError(f"category must be one of {', '.join(_CATEGORIES)}")
    conn = db.init_db(config.project_root())
    try:
        rows = db.search(conn, query, category=category, limit=limit)
    finally:
        conn.close()
    return [{
        "id": row["id"], "category": row["category"], "title": row["title"],
        "path": row["file_path"], "chunk": row["chunk"],
        "score": round(float(row["score"]), 3), "snippet": row["snippet"],
    } for row in rows]


def _tool_vault_add(args) -> dict:
    project = args.get("project")
    if project is None or str(project).strip().lower() == "auto":
        project = vault.active_project_slug()
    else:
        project = str(project)
    return vault.add(
        str(args.get("category") or ""),
        str(args.get("title") or ""),
        str(args.get("tags") or ""),
        str(args.get("content") or ""),
        root=config.project_root(),
        project=project,
        parent=args.get("parent"),
        subprojects=args.get("subprojects"),
    )


def _tool_vault_show(args) -> dict:
    item_id = str(args.get("id") or "").strip()
    if not item_id:
        raise ValueError("id is required")
    conn = db.init_db(config.project_root())
    try:
        row = db.get_item(conn, item_id)
    finally:
        conn.close()
    if not row:
        return {"found": False, "id": item_id}
    content = row["content"] or ""
    limit = 12_000
    return {
        "found": True, "id": row["id"], "category": row["category"],
        "title": row["title"], "tags": row["tags"], "path": row["file_path"],
        "content": content[:limit], "truncated": len(content) > limit,
    }


def _tool_vault_list(args) -> list:
    limit = max(1, min(50, int(args.get("limit") or 10)))
    category = args.get("category")
    if category and category not in _VAULT_CATEGORIES:
        raise ValueError(f"category must be one of {', '.join(_VAULT_CATEGORIES)}")
    return vault.list_items(config.project_root(), category=category, limit=limit)


def _tool_ctx(args) -> dict:
    """Measured context usage; never an estimate."""
    from . import contextwin

    session_id = args.get("session_id") or None
    directory = args.get("directory")
    if directory is None:
        directory = Path(config.project_root()).name
    info = contextwin.current(session_id=session_id, directory=directory)
    if not info:
        return {"error": contextwin.last_error or "no measurable OpenCode session"}
    out = {key: info.get(key) for key in
           ("session_id", "title", "used_tokens", "threshold_tokens", "pct",
            "remaining_tokens", "threshold_source", "compactions", "measured_from", "note")
           if info.get(key) is not None}
    out["hint"] = contextwin.hint(info) or "context unknown"
    out["note_compaction"] = ("OpenCode auto-compacts: a full window is not a wall, keep working.")
    return out


def _tool_checkpoint_save(args) -> dict:
    task_id = str(args.get("task_id") or "").strip()
    goal = str(args.get("goal") or "").strip()
    if not task_id or not goal:
        raise ValueError("task_id and goal are required")
    files = args.get("files") or ""
    if isinstance(files, list):
        files = ",".join(str(path) for path in files)
    pct = args.get("pct")
    measured = None
    if pct is None:
        # measure, never guess; null is the honest answer when the session is unreadable
        from . import contextwin
        measured = contextwin.current(directory=Path(config.project_root()).name)
        pct = (measured or {}).get("pct")
    record = checkpoint.save(
        task_id=task_id, goal=goal, done=str(args.get("done") or ""),
        next_steps=str(args.get("next") or ""), files=files,
        project_dir=args.get("project"), pct_context=int(pct) if pct is not None else None,
        root=config.project_root(),
    )
    out = {key: record.get(key) for key in
           ("task_id", "goal", "done", "next_steps", "files", "pct_context",
            "updated_at", "path")}
    out["context"] = contextwin.hint(measured) if measured else (
        "unknown (could not read the OpenCode session; stored no percentage)")
    return out


def _tool_checkpoint_load(args) -> dict:
    task_id = str(args.get("task_id") or "").strip()
    if not task_id:
        raise ValueError("task_id is required")
    record = checkpoint.load(task_id, root=config.project_root())
    return {"found": bool(record), **({"checkpoint": record} if record else {})}


def _tool_checkpoint_list(args) -> list:
    limit = max(1, min(50, int(args.get("limit") or 10)))
    return checkpoint.recent(limit=limit, root=config.project_root())


def _tool_reindex(args) -> dict:
    return indexer.reindex(config.project_root(), force=bool(args.get("force")))


def _tool_org_status(_args) -> dict:
    snap = org.snapshot(config.project_root())
    snap["events"] = snap.get("events", [])[:10]
    return snap


def _tool_pipeline_status(args) -> dict:
    pipeline_id = args.get("pipeline_id")
    data = org.pipeline_status(pipeline_id, root=config.project_root())
    if not data:
        return {"found": False, "pipeline_id": pipeline_id}
    steps = [{
        "task_id": step["id"], "order": step["step_order"],
        "employee": step["assigned_to"], "title": step["title"],
        "status": step["status"], "attempts": step["attempts"],
        "handoff": None if not step.get("handoff") else {
            "id": step["handoff"]["id"],
            "summary": (step["handoff"].get("summary") or "")[:400],
            "status": step["handoff"].get("status"),
        },
    } for step in data["steps"]]
    return {"found": True, "pipeline": data["pipeline"], "steps": steps}


def _tool_handoff(args) -> dict:
    task_id = str(args.get("task_id") or "").strip()
    if not task_id:
        raise ValueError("task_id is required")
    handoff = org.latest_handoff(task_id, root=config.project_root())
    return {"found": bool(handoff), **({"handoff": handoff} if handoff else {})}


HANDLERS = {
    "brain_init": _tool_init,
    "brain_search": _tool_search,
    "brain_vault_add": _tool_vault_add,
    "brain_vault_show": _tool_vault_show,
    "brain_vault_list": _tool_vault_list,
    "brain_ctx": _tool_ctx,
    "brain_checkpoint_save": _tool_checkpoint_save,
    "brain_checkpoint_load": _tool_checkpoint_load,
    "brain_checkpoint_list": _tool_checkpoint_list,
    "brain_reindex": _tool_reindex,
    "brain_org_status": _tool_org_status,
    "brain_pipeline_status": _tool_pipeline_status,
    "brain_handoff": _tool_handoff,
}


# ------------------------------------------------------------------------ protocol

class RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _text(content: str, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": content}], "isError": is_error}


def _call_tool(params: dict) -> dict:
    name = params.get("name")
    arguments = params.get("arguments")
    if not isinstance(arguments, dict):
        arguments = {}
    handler = HANDLERS.get(name)
    if handler is None:
        return _text(f"unknown tool: {name}", is_error=True)
    try:
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            result = handler(arguments)
    except ValueError as exc:
        return _text(f"invalid arguments: {exc}", is_error=True)
    except Exception as exc:  # noqa: BLE001 - report, never crash the server
        traceback.print_exc(file=sys.stderr)
        return _text(f"{type(exc).__name__}: {exc}", is_error=True)
    leaked = captured.getvalue()
    if leaked:  # keep stdout protocol-clean
        sys.stderr.write(leaked)
        sys.stderr.flush()
    text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
    return _text(text)


def _dispatch(method: str, params: dict):
    if method == "initialize":
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": INSTRUCTIONS,
        }
    if method in ("notifications/initialized", "initialized", "logging/setLevel"):
        return None
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        return _call_tool(params)
    if method == "resources/list":
        return {"resources": []}
    if method == "prompts/list":
        return {"prompts": []}
    if method == "shutdown":
        return None
    if method == "exit":
        return None
    raise RpcError(-32601, f"method not found: {method}")


def _write(stream, payload: dict) -> None:
    stream.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    stream.flush()


def serve(stdin=None, stdout=None, stderr=None) -> int:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr

    for raw in stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError as exc:
            _write(stdout, {"jsonrpc": "2.0", "id": None,
                            "error": {"code": -32700, "message": f"parse error: {exc}"}})
            continue
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            _write(stdout, {"jsonrpc": "2.0", "id": message.get("id") if isinstance(message, dict) else None,
                            "error": {"code": -32600, "message": "invalid request"}})
            continue

        method = message.get("method")
        is_notification = "id" not in message
        try:
            result = _dispatch(str(method or ""), message.get("params") or {})
        except RpcError as exc:
            if is_notification:
                continue
            _write(stdout, {"jsonrpc": "2.0", "id": message.get("id"),
                            "error": {"code": exc.code, "message": exc.message}})
            continue
        except Exception as exc:  # noqa: BLE001 - protocol must survive handler bugs
            traceback.print_exc(file=stderr)
            if is_notification:
                continue
            _write(stdout, {"jsonrpc": "2.0", "id": message.get("id"),
                            "error": {"code": -32603, "message": f"{type(exc).__name__}: {exc}"}})
            continue

        if is_notification:
            continue
        _write(stdout, {"jsonrpc": "2.0", "id": message.get("id"), "result": result})
        if method == "exit":
            return 0
    return 0
