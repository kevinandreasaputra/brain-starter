"""Multi-agent organization: roster, stateful harness dispatcher, pipeline handoff.

Design
------
* `brain org assign` only *creates* the task and spawns a tiny detached worker
  (`brain.py org _worker <task_id>`), then exits. Nothing heavy stays in memory.
* The worker builds a lean contextual prompt (role + skill paths + top FTS5 hits
  + inbound handoff packet), runs the harness with a fixed session id, streams
  output to a log file, parses the handoff block and writes it to SQLite.
* One turn = one process. The session id persists, so review/revision/chat can
  resume the exact same context without keeping RAM allocated.
* The governor gate runs before every spawn. URGENT work may preempt lower
  priority workers with SIGSTOP; they are resumed with SIGCONT.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

from . import config, db, governor

BRAIN_PY = Path(__file__).resolve().parent.parent / "brain.py"

IDLE = "IDLE"
WORKING = "WORKING"
PAUSED = "PAUSED_RAM"
WAITING = "WAITING_REVIEW"
ERROR = "ERROR"

TASK_STATES = ("PENDING", "QUEUED", "RUNNING", "WAITING_REVIEW", "REVISE", "APPROVED", "ERROR")

SEED_ROSTER = [
    {"id": "lead_pm", "name": "Lead PM", "role": "Lead Architect / Product Manager",
     "department": "lead", "skills": ["lead_orchestrator"], "weight": "light", "priority": 2},
    {"id": "fs_coder_1", "name": "Coder One", "role": "Full-Stack Engineer #1",
     "department": "engineering", "skills": ["fullstack_dev"], "weight": "heavy", "priority": 3},
    {"id": "fs_coder_2", "name": "Coder Two", "role": "Full-Stack Engineer #2",
     "department": "engineering", "skills": ["fullstack_dev"], "weight": "heavy", "priority": 3},
    {"id": "sec_auditor", "name": "Auditor", "role": "Security & QA Auditor",
     "department": "quality", "skills": ["security_auditor"], "weight": "heavy", "priority": 3},
    {"id": "motion_editor", "name": "Pixel", "role": "Motion Video & Audio Editor",
     "department": "media", "skills": ["motion_editor", "hyperframes", "motion_html_video", "audio_maker"],
     "weight": "heavy", "priority": 3},
    {"id": "mkt_publisher", "name": "Marketer", "role": "Marketing & Content Publisher",
     "department": "growth", "skills": ["content_publisher"], "weight": "light", "priority": 4},
    {"id": "ops_scraper", "name": "Scout", "role": "Deep Research & Repo Ingestor",
     "department": "ops", "skills": ["cdp_scraper_research", "repo_to_tool"],
     "weight": "light", "priority": 4},
]


# ---------------------------------------------------------------------- helpers

def _new_id(prefix: str, n: int = 8) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:n]}"


def _new_session() -> str:
    return "ses_" + uuid.uuid4().hex


def _now() -> str:
    return db.now_iso()


def _detached_kwargs() -> dict:
    if os.name == "nt":  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        return {"creationflags": 0x00000008 | 0x00000200}
    return {"start_new_session": True}


def _pid_alive(pid) -> bool:
    return governor.proc_alive(pid)


def _kill_tree(pid: int) -> None:
    if not pid:
        return
    if os.name != "nt":
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
            return
        except (OSError, ProcessLookupError):
            pass
    governor.terminate_employee(pid)


# ------------------------------------------------------------------------ roster

def ensure_seeded(root: Path | str | None = None) -> None:
    conn = db.init_db(root)
    try:
        if db.get_meta(conn, "employees_seeded") == "1":
            return
        with conn:
            for emp in SEED_ROSTER:
                conn.execute(
                    "INSERT OR IGNORE INTO employees(id, name, role, department, allowed_skills,"
                    " status, priority, weight, created_at, updated_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (emp["id"], emp["name"], emp["role"], emp["department"],
                     json.dumps(emp["skills"]), IDLE, emp["priority"], emp["weight"],
                     _now(), _now()),
                )
        db.set_meta(conn, "employees_seeded", "1")
        db.log_event(conn, "roster_seeded", f"{len(SEED_ROSTER)} employees")
    finally:
        conn.close()


def list_employees(root: Path | str | None = None) -> list[dict]:
    ensure_seeded(root)
    conn = db.init_db(root)
    try:
        rows = conn.execute("SELECT * FROM employees ORDER BY department, id").fetchall()
        return [_employee_dict(r) for r in rows]
    finally:
        conn.close()


def _employee_dict(row) -> dict:
    data = dict(row)
    try:
        data["allowed_skills"] = json.loads(data.get("allowed_skills") or "[]")
    except ValueError:
        data["allowed_skills"] = []
    return data


def get_employee(emp_id: str, root: Path | str | None = None) -> dict | None:
    ensure_seeded(root)
    conn = db.init_db(root)
    try:
        row = conn.execute("SELECT * FROM employees WHERE id = ?", (emp_id,)).fetchone()
        return _employee_dict(row) if row else None
    finally:
        conn.close()


def hire(emp_id: str, name: str, role: str, department: str = "engineering",
         skills="", weight: str = "heavy", project: str | None = None,
         root: Path | str | None = None) -> dict:
    ensure_seeded(root)
    emp_id = (emp_id or "").strip()
    if not re.fullmatch(r"[a-z][a-z0-9_]{2,31}", emp_id):
        raise ValueError("employee id must be lowercase letters/digits/underscore (3-32 chars)")
    if weight not in ("light", "heavy"):
        raise ValueError("weight must be light or heavy")
    conn = db.init_db(root)
    try:
        if conn.execute("SELECT 1 FROM employees WHERE id = ?", (emp_id,)).fetchone():
            raise ValueError(f"employee {emp_id} already exists")
        skill_list = [s.strip() for s in re.split(r"[,\s]+", skills or "") if s.strip()]
        with conn:
            conn.execute(
                "INSERT INTO employees(id, name, role, department, allowed_skills,"
                " assigned_project_dir, status, priority, weight, created_at, updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (emp_id, name or emp_id.replace("_", " ").title(), role or "Specialist",
                 department, json.dumps(skill_list),
                 str(Path(project).expanduser().resolve()) if project else None,
                 IDLE, 3, weight, _now(), _now()),
            )
        db.log_event(conn, "hire", f"{emp_id} ({weight})", employee_id=emp_id)
        row = conn.execute("SELECT * FROM employees WHERE id = ?", (emp_id,)).fetchone()
        return _employee_dict(row)
    finally:
        conn.close()


# ------------------------------------------------------------------- task plumbing

def get_task(task_id: str, root: Path | str | None = None) -> dict | None:
    conn = db.init_db(root)
    try:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def list_tasks(root: Path | str | None = None, pipeline_id: str | None = None,
               status: str | None = None, limit: int = 20) -> list[dict]:
    conn = db.init_db(root)
    try:
        sql = "SELECT * FROM tasks WHERE 1=1"
        params: list = []
        if pipeline_id:
            sql += " AND pipeline_id = ?"
            params.append(pipeline_id)
        if status:
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def latest_handoff(task_id: str, root: Path | str | None = None) -> dict | None:
    conn = db.init_db(root)
    try:
        row = conn.execute(
            "SELECT * FROM handoffs WHERE task_id = ? ORDER BY created_at DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        if not row:
            return None
        data = dict(row)
        for key in ("changed_files", "warnings"):
            try:
                data[key] = json.loads(data.get(key) or "[]")
            except ValueError:
                data[key] = []
        return data
    finally:
        conn.close()


def _inbound_handoff(conn, task) -> dict | None:
    if not task["pipeline_id"]:
        return None
    row = conn.execute(
        "SELECT h.*, t.assigned_to AS author, t.step_order AS step"
        "  FROM handoffs h JOIN tasks t ON t.id = h.task_id"
        " WHERE t.pipeline_id = ? AND t.step_order < ?"
        " ORDER BY t.step_order DESC, h.created_at DESC LIMIT 1",
        (task["pipeline_id"], task["step_order"]),
    ).fetchone()
    if not row:
        return None
    data = dict(row)
    for key in ("changed_files", "warnings"):
        try:
            data[key] = json.loads(data.get(key) or "[]")
        except ValueError:
            data[key] = []
    return data


def _next_task(conn, task) -> dict | None:
    if not task["pipeline_id"]:
        return None
    row = conn.execute(
        "SELECT * FROM tasks WHERE pipeline_id = ? AND step_order > ?"
        " AND status IN ('PENDING','QUEUED') ORDER BY step_order LIMIT 1",
        (task["pipeline_id"], task["step_order"]),
    ).fetchone()
    return dict(row) if row else None


def _memory_hits(conn, brief: str, limit: int = 3) -> list[dict]:
    hits = db.search(conn, brief, limit=limit)
    for row in db.search(conn, brief, category="failure", limit=2):
        if all(h["id"] != row["id"] for h in hits):
            hits.append(row)
    return hits[: limit + 2]


def _skill_paths(root: Path, emp: dict) -> list[str]:
    paths = []
    for name in emp.get("allowed_skills") or []:
        path = root / "skills" / name / "SKILL.md"
        if path.is_file():
            paths.append(str(path))
    return paths


def build_prompt(root: Path, conn, task: dict, emp: dict,
                 inbound: dict | None, revision_notes: str | None) -> str:
    payload = {}
    try:
        payload = json.loads(task.get("prompt_payload") or "{}")
    except ValueError:
        pass
    brief = payload.get("brief") or task.get("title") or ""
    notes = revision_notes or task.get("review_notes") or payload.get("revision_notes") or ""

    lines = [
        f"ROLE: {emp['name']} — {emp['role']} ({emp['department']}) in the brain workspace.",
        f"PROJECT: {task['project_dir']}",
        f"TASK: {task['id']} · P{task['priority']} · step {task['step_order'] or 1}",
        f"TITLE: {task['title']}",
        "",
        "BRIEF:",
        brief.strip(),
        "",
    ]
    skills = _skill_paths(root, emp)
    if skills:
        lines.append("SKILLS (read on demand; never paste whole files):")
        lines.extend(f"- {p}" for p in skills)
        lines.append("")

    hits = _memory_hits(conn, f"{task['title']} {brief}", limit=3)
    if hits:
        lines.append("MEMORY (FTS5 hits; full text: python3 brain.py vault show <id>):")
        for hit in hits:
            snippet = re.sub(r"\s+", " ", hit["snippet"])[:220]
            lines.append(f"- [{hit['category']}] {hit['title']} ({hit['id']}): {snippet}")
        lines.append("")

    if inbound:
        lines.append(f"INBOUND HANDOFF (step {inbound['step']} from {inbound['author']}, "
                     f"status {inbound['status']}):")
        lines.append(f"summary: {inbound['summary']}")
        lines.append("changed_files: " + ", ".join(inbound["changed_files"] or []))
        lines.append(f"warnings: {inbound['warnings'] or '-'}")
        lines.append("")

    if notes:
        lines.append("REVISION NOTES (apply these before claiming done):")
        lines.append(notes.strip())
        lines.append("")

    lines += [
        "WORKSPACE RULES",
        f"1. Work only inside PROJECT. List every file you changed.",
        "2. Verify with a real command; paste the command and its result.",
        f"3. Look up past failures first: python3 {BRAIN_PY} search \"<topic>\" --category failure",
        f"4. At 40-50% context: python3 {BRAIN_PY} checkpoint save <task_id> --goal ... --next ...",
        "5. Finish with exactly one block:",
        '<handoff>{"summary":"...","changed_files":["..."],"warnings":[],"status":"DONE"}</handoff>',
        "   status must be one of: DONE, NEEDS_REVIEW, BLOCKED.",
    ]
    return "\n".join(lines).strip() + "\n"


def _harness_argv(session_id: str | None, prompt: str) -> tuple[list[str], dict]:
    """Build the CLI call.

    Free-tier OpenCode rejects *invented* session ids, so a first turn runs
    without `--session` and the real id is parsed from the JSON event stream.
    Every later turn resumes that id (verified working) to keep state.
    """
    cfg = config.load()
    h = cfg.get("harness", {})
    adapter = h.get("adapter", "opencode")
    model = h.get("model")
    base = list(h.get("run_args") or [])

    if adapter == "agy":
        argv = [h.get("agy_binary") or "agy", "run"]
        if session_id:
            argv += ["--session", session_id]
        if model:
            argv += ["--model", model]
        return argv + [prompt], h

    argv = [h.get("binary") or "opencode"] + base
    if session_id:
        argv += [h.get("session_flag", "--session"), session_id]
    if model:
        argv += [h.get("model_flag", "--model"), model]
    return argv + [prompt], h


def _extract_output(raw: str) -> tuple[str, str | None]:
    """From an opencode `--format json` stream get (assistant_text, session_id)."""
    session_id = None
    texts: list[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if not session_id:
            candidate = event.get("sessionID") or event.get("sessionId")
            if isinstance(candidate, str) and candidate.startswith("ses_"):
                session_id = candidate
            else:
                part = event.get("part")
                if isinstance(part, dict):
                    candidate = part.get("sessionID")
                    if isinstance(candidate, str) and candidate.startswith("ses_"):
                        session_id = candidate
        if event.get("type") == "text" and isinstance(event.get("part"), dict):
            text = event["part"].get("text")
            if isinstance(text, str) and text.strip():
                texts.append(text)
    return ("\n".join(texts).strip() or raw.strip(), session_id)


def _project_cwd(task: dict, root: Path) -> str:
    candidate = task.get("project_dir")
    if candidate and Path(candidate).is_dir():
        return candidate
    return str(root)


def _spawn_worker(root: Path, task_id: str) -> int:
    env = dict(os.environ, BRAIN_ROOT=str(root), NO_COLOR="1")
    cmd = [sys.executable, str(BRAIN_PY), "org", "_worker", task_id]
    proc = subprocess.Popen(
        cmd, cwd=str(root), env=env,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        **_detached_kwargs(),
    )
    return int(proc.pid)


def _preempt(conn, new_priority: int) -> list[dict]:
    rows = conn.execute(
        "SELECT e.id, e.active_pid, t.priority AS task_priority, t.title"
        "  FROM employees e JOIN tasks t ON t.id = e.current_task_id"
        " WHERE e.status = 'WORKING' AND t.priority > ?", (new_priority,)
    ).fetchall()
    paused = []
    for row in rows:
        ok, msg = governor.pause_employee(row["active_pid"] or 0)
        if ok:
            with conn:
                conn.execute(
                    "UPDATE employees SET status = ?, updated_at = ? WHERE id = ?",
                    (PAUSED, _now(), row["id"]),
                )
            db.log_event(conn, "preempt_pause", f"pid {row['active_pid']} · {msg}",
                         employee_id=row["id"])
            paused.append({"employee": row["id"], "pid": row["active_pid"]})
    return paused


def assign(emp_id: str, brief: str, project: str | None = None, priority: int = 3,
           title: str | None = None, dry_run: bool = False, force: bool = False,
           root: Path | str | None = None, pipeline_id: str | None = None,
           step_order: int = 0) -> dict:
    root = Path(root) if root else config.project_root()
    ensure_seeded(root)
    emp = get_employee(emp_id, root)
    if not emp:
        raise ValueError(f"unknown employee {emp_id} (try: brain org list)")
    brief = (brief or "").strip()
    if not brief:
        raise ValueError("task brief is required")
    project_dir = str(Path(project).expanduser().resolve()) if project else (
        emp.get("assigned_project_dir") or str(root))

    task_id = _new_id("task")
    conn = db.init_db(root)
    try:
        with conn:
            conn.execute(
                "INSERT INTO tasks(id, pipeline_id, step_order, title, assigned_to, project_dir,"
                " priority, status, prompt_payload, dry_run, attempts, created_at, updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,0,?,?)",
                (task_id, pipeline_id, step_order, (title or brief)[:120], emp_id, project_dir,
                 max(1, min(5, int(priority))), "PENDING",
                 json.dumps({"brief": brief}), 1 if dry_run else 0, _now(), _now()),
            )
            conn.execute(
                "UPDATE employees SET assigned_project_dir=?, priority=?, updated_at=? WHERE id=?",
                (project_dir, max(1, min(5, int(priority))), _now(), emp_id),
            )
        db.log_event(conn, "assign", (title or brief)[:200], employee_id=emp_id, task_id=task_id)
    finally:
        conn.close()
    result = dispatch(task_id, root=root, force=force)
    result["employee"] = emp_id
    return result


def dispatch(task_id: str, root: Path | str | None = None, force: bool = False,
             revision_notes: str | None = None) -> dict:
    root = Path(root) if root else config.project_root()
    conn = db.init_db(root)
    try:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            raise ValueError(f"unknown task {task_id}")
        task = dict(row)
        if task["status"] == "APPROVED":
            raise ValueError(f"task {task_id} is already approved")
        emp_row = conn.execute(
            "SELECT * FROM employees WHERE id = ?", (task["assigned_to"],)).fetchone()
        if not emp_row:
            raise ValueError(f"task {task_id} is assigned to missing employee {task['assigned_to']}")
        emp = _employee_dict(emp_row)

        inbound = _inbound_handoff(conn, task)
        prompt = build_prompt(root, conn, task, emp, inbound, revision_notes)
        gate = None

        if not force and not task["dry_run"]:
            gate = governor.can_spawn_worker(emp["weight"] or "heavy")
            if not gate["allowed"] and int(task["priority"]) <= 2:
                paused = _preempt(conn, int(task["priority"]))
                if paused:
                    gate = governor.can_spawn_worker(emp["weight"] or "heavy", max_age_ms=0)
            if not gate["allowed"]:
                with conn:
                    conn.execute(
                        "UPDATE tasks SET status='QUEUED', prompt_payload=?, updated_at=?"
                        " WHERE id=?", (_payload(task, prompt, inbound, revision_notes), _now(), task_id))
                db.log_event(conn, "dispatch_queued", gate["reason"], task_id=task_id,
                             employee_id=emp["id"])
                return {"task_id": task_id, "status": "QUEUED", "reason": gate["reason"],
                        "employee": emp["id"], "session_id": task["session_id"],
                        "snapshot": gate["snapshot"]}

        session = task["session_id"]  # None on first turn: OpenCode creates the real id
        with conn:
            conn.execute(
                "UPDATE tasks SET status='RUNNING', session_id=?, prompt_payload=?,"
                " review_notes=COALESCE(?, review_notes), attempts=attempts+1,"
                " started_at=?, updated_at=? WHERE id=?",
                (session, _payload(task, prompt, inbound, revision_notes),
                 revision_notes, _now(), _now(), task_id),
            )
            conn.execute(
                "UPDATE employees SET status=?, current_task_id=?, active_pid=NULL,"
                " harness_session_id=COALESCE(?, harness_session_id), assigned_project_dir=?,"
                " priority=?, updated_at=? WHERE id=?",
                (WORKING, task_id, session, task["project_dir"], task["priority"],
                 _now(), emp["id"]),
            )
        db.log_event(conn, "dispatch", f"{emp['id']} -> {task_id}", employee_id=emp["id"],
                     task_id=task_id)
        db.set_meta(conn, "current_project", task["project_dir"])

        try:
            worker_pid = _spawn_worker(root, task_id)
        except OSError as exc:
            with conn:
                conn.execute("UPDATE tasks SET status='ERROR', updated_at=? WHERE id=?",
                             (_now(), task_id))
                conn.execute("UPDATE employees SET status=?, updated_at=? WHERE id=?",
                             (ERROR, _now(), emp["id"]))
            db.log_event(conn, "dispatch_error", str(exc), task_id=task_id)
            return {"task_id": task_id, "status": "ERROR", "reason": str(exc),
                    "employee": emp["id"]}

        with conn:
            conn.execute("UPDATE employees SET worker_pid=?, updated_at=? WHERE id=?",
                         (worker_pid, _now(), emp["id"]))
        return {"task_id": task_id, "status": "RUNNING", "employee": emp["id"],
                "session_id": session, "worker_pid": worker_pid, "gate": gate if not force else "forced"}
    finally:
        conn.close()


def _payload(task: dict, prompt: str, inbound: dict | None, notes: str | None) -> str:
    try:
        base = json.loads(task.get("prompt_payload") or "{}")
    except ValueError:
        base = {}
    base.update({
        "prompt": prompt,
        "inbound_id": inbound["id"] if inbound else None,
        "revision_notes": notes or "",
    })
    return json.dumps(base, ensure_ascii=False)


# --------------------------------------------------------------------- the worker

def _parse_handoff(text: str) -> dict:
    blocks = re.findall(r"<handoff>(.*?)</handoff>", text, re.S)
    for raw in reversed(blocks):
        candidate = raw.strip().replace("\\n", "\n").replace('\\"', '"')
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict) and "summary" in data:
            return _normalise_handoff(data)

    for raw in reversed(re.findall(r"\{[^{}]*\"status\"[^{}]*\}", text, re.S)):
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if isinstance(data, dict) and "summary" in data:
            return _normalise_handoff(data)

    tail = [line.strip() for line in text.splitlines() if line.strip()]
    summary = tail[-1][:400] if tail else "(no output from harness)"
    return {"summary": summary, "changed_files": [], "warnings": ["handoff block missing"],
            "status": "NEEDS_REVIEW"}


def _normalise_handoff(data: dict) -> dict:
    files = data.get("changed_files") or []
    warnings = data.get("warnings") or []
    if isinstance(files, str):
        files = [f.strip() for f in files.split(",") if f.strip()]
    if isinstance(warnings, str):
        warnings = [warnings] if warnings.strip() else []
    status = str(data.get("status") or "DONE").upper()
    if status not in ("DONE", "NEEDS_REVIEW", "BLOCKED"):
        status = "DONE"
    return {"summary": str(data.get("summary") or "")[:2000],
            "changed_files": [str(f) for f in files][:100],
            "warnings": [str(w) for w in warnings][:20], "status": status}


def _log_path(root: Path, emp_id: str, task_id: str) -> Path:
    directory = root / "storage" / "logs" / emp_id
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{task_id}.log"


def worker_main(task_id: str, root: Path | str | None = None) -> int:
    root = Path(root) if root else config.project_root()
    conn = db.init_db(root)
    task = dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone() or {})
    if not task:
        return 2
    emp = _employee_dict(conn.execute(
        "SELECT * FROM employees WHERE id = ?", (task["assigned_to"],)).fetchone())
    log_path = _log_path(root, emp["id"], task_id)
    log = open(log_path, "a", encoding="utf-8")

    def note(event: str, detail: str = "", **extra) -> None:
        record = {"ts": _now(), "event": event, "detail": detail}
        record.update(extra)
        log.write(json.dumps(record, ensure_ascii=False) + "\n")
        log.flush()

    try:
        with conn:
            conn.execute("UPDATE employees SET worker_pid=?, status=?, active_pid=NULL,"
                         " updated_at=? WHERE id=?", (os.getpid(), WORKING, _now(), emp["id"]))
        try:
            payload = json.loads(task.get("prompt_payload") or "{}")
        except ValueError:
            payload = {}
        prompt = payload.get("prompt") or build_prompt(root, conn, task, emp,
                                                       _inbound_handoff(conn, task), None)
        note("prompt", prompt[:4000])

        if task.get("dry_run"):
            time.sleep(0.05)
            simulated = {
                "summary": f"dry-run: {emp['id']} completed {task_id} ({task['title']})",
                "changed_files": [], "warnings": [], "status": "DONE",
            }
            output = "[dry-run] simulated turn\n<handoff>" + json.dumps(simulated) + "</handoff>"
            note("dry_run", output)
            exit_code = 0
        else:
            argv, hcfg = _harness_argv(task["session_id"], prompt)
            note("harness", " ".join(argv[:-1]) + " <prompt>")
            timeout = int(hcfg.get("timeout_sec", 1800))
            env = dict(os.environ, BRAIN_ROOT=str(root), NO_COLOR="1")
            log.write("----- harness output -----\n")
            log.flush()
            try:
                proc = subprocess.Popen(
                    argv, cwd=_project_cwd(task, root), env=env,
                    stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    **_detached_kwargs(),
                )
            except (OSError, ValueError) as exc:
                output = f"harness failed to start: {exc}"
                note("harness_error", output)
                exit_code = 127
                proc = None
            if proc is not None:
                with conn:
                    conn.execute("UPDATE tasks SET agent_pid=?, updated_at=? WHERE id=?",
                                 (proc.pid, _now(), task_id))
                    conn.execute("UPDATE employees SET active_pid=?, updated_at=? WHERE id=?",
                                 (proc.pid, _now(), emp["id"]))
                try:
                    exit_code = proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    note("timeout", f"{timeout}s")
                    _kill_tree(proc.pid)
                    try:
                        exit_code = proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        exit_code = -9
            log.write("\n----- end harness output -----\n")
            log.flush()
            text, discovered = _extract_output(_tail_text(log_path, 400_000))
            output = text
            if discovered and not task["session_id"]:
                task["session_id"] = discovered
                with conn:
                    conn.execute("UPDATE tasks SET session_id=?, updated_at=? WHERE id=?",
                                 (discovered, _now(), task_id))
                    conn.execute("UPDATE employees SET harness_session_id=?, updated_at=?"
                                 " WHERE id=?", (discovered, _now(), emp["id"]))
                note("session", discovered)

        handoff = _parse_handoff(output)
        if exit_code not in (0, None) and not task.get("dry_run"):
            handoff["warnings"].append(f"harness exit code {exit_code}")

        next_emp = None
        row = conn.execute(
            "SELECT assigned_to FROM tasks WHERE pipeline_id = ? AND step_order > ?"
            " ORDER BY step_order LIMIT 1", (task["pipeline_id"], task["step_order"])
        ).fetchone() if task["pipeline_id"] else None
        if row:
            next_emp = row["assigned_to"]

        handoff_id = _new_id("hof")
        with conn:
            conn.execute(
                "INSERT INTO handoffs(id, task_id, from_employee, to_employee, summary,"
                " changed_files, warnings, artifacts_path, status, created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (handoff_id, task_id, emp["id"], next_emp, handoff["summary"],
                 json.dumps(handoff["changed_files"], ensure_ascii=False),
                 json.dumps(handoff["warnings"], ensure_ascii=False),
                 str(log_path), handoff["status"], _now()),
            )
            conn.execute(
                "UPDATE tasks SET status='WAITING_REVIEW', agent_pid=NULL, finished_at=?,"
                " updated_at=? WHERE id=?", (_now(), _now(), task_id))
            conn.execute(
                "UPDATE employees SET status=?, active_pid=NULL, worker_pid=NULL,"
                " harness_session_id=COALESCE(?, harness_session_id), updated_at=? WHERE id=?",
                (WAITING, task["session_id"], _now(), emp["id"]))
        db.log_event(conn, "handoff", f"{emp['id']} {handoff['status']}: {handoff['summary'][:160]}",
                     employee_id=emp["id"], task_id=task_id,
                     data={"handoff_id": handoff_id, "status": handoff["status"]})
        note("handoff", json.dumps(handoff, ensure_ascii=False))
        return 0
    finally:
        log.close()
        conn.close()


def _tail_text(path: Path, limit: int) -> str:
    try:
        size = path.stat().st_size
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            if size > limit:
                fh.seek(size - limit)
            return fh.read()
    except OSError:
        return ""


# ------------------------------------------------------------------- review loop

def review(task_id: str, verdict: str, notes: str = "", root: Path | str | None = None,
           force: bool = False) -> dict:
    root = Path(root) if root else config.project_root()
    verdict = (verdict or "").strip().lower()
    if verdict not in ("approve", "revise"):
        raise ValueError("verdict must be approve or revise")
    conn = db.init_db(root)
    try:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            raise ValueError(f"unknown task {task_id}")
        task = dict(row)
        if task["status"] not in ("WAITING_REVIEW", "REVISE"):
            raise ValueError(f"task {task_id} is {task['status']}; only WAITING_REVIEW or REVISE can be reviewed")
        emp_id = task["assigned_to"]

        if verdict == "revise":
            with conn:
                conn.execute("UPDATE tasks SET status='REVISE', review_notes=?, updated_at=?"
                             " WHERE id=?", (notes, _now(), task_id))
            db.log_event(conn, "review_revise", notes[:200], task_id=task_id, employee_id=emp_id)
            result = dispatch(task_id, root=root, revision_notes=notes, force=force)
            result["verdict"] = "revise"
            return result

        with conn:
            conn.execute("UPDATE tasks SET status='APPROVED', review_notes=?, finished_at=?,"
                         " updated_at=? WHERE id=?", (notes, _now(), _now(), task_id))
            conn.execute("UPDATE employees SET status=?, current_task_id=NULL,"
                         " active_pid=NULL, updated_at=? WHERE id=?", (IDLE, _now(), emp_id))
        db.log_event(conn, "review_approve", notes[:200], task_id=task_id, employee_id=emp_id)

        nxt = _next_task(conn, task)
        if not nxt:
            if task["pipeline_id"]:
                pending = conn.execute(
                    "SELECT COUNT(*) AS n FROM tasks WHERE pipeline_id = ? AND status NOT IN"
                    " ('APPROVED')", (task["pipeline_id"],)).fetchone()["n"]
                if pending == 0:
                    with conn:
                        conn.execute("UPDATE pipelines SET status='DONE', updated_at=? WHERE id=?",
                                     (_now(), task["pipeline_id"]))
            return {"task_id": task_id, "verdict": "approve", "next": None}

        result = dispatch(nxt["id"], root=root, force=force)
        result["verdict"] = "approve"
        result["next"] = {"task_id": nxt["id"], "employee": nxt["assigned_to"],
                          "status": result.get("status")}
        return result
    finally:
        conn.close()


# ----------------------------------------------------------------------- pipeline

def parse_steps(steps: str) -> list[dict]:
    parts = [p.strip() for p in re.split(r"\s*(?:->|→|=>)\s*", steps or "") if p.strip()]
    if not parts:
        raise ValueError('no steps found; use "emp:task -> emp:task"')
    parsed = []
    for part in parts:
        emp_id, _, title = part.partition(":")
        emp_id, title = emp_id.strip(), title.strip()
        if not emp_id or not title:
            raise ValueError(f'bad step "{part}"; expected "employee:task"')
        parsed.append({"employee": emp_id, "title": title})
    return parsed


def pipeline_create(name: str, steps: str, project: str | None = None, priority: int = 3,
                    dry_run: bool = False, force: bool = False,
                    root: Path | str | None = None) -> dict:
    root = Path(root) if root else config.project_root()
    ensure_seeded(root)
    parsed = parse_steps(steps)
    project_dir = str(Path(project).expanduser().resolve()) if project else str(root)

    conn = db.init_db(root)
    try:
        missing = [s["employee"] for s in parsed
                   if not conn.execute("SELECT 1 FROM employees WHERE id = ?",
                                       (s["employee"],)).fetchone()]
    finally:
        conn.close()
    if missing:
        raise ValueError(f"unknown employee(s): {', '.join(sorted(set(missing)))}")

    pipeline_id = _new_id("pipe")
    conn = db.init_db(root)
    task_ids = []
    try:
        with conn:
            conn.execute(
                "INSERT INTO pipelines(id, name, project_dir, status, created_at, updated_at)"
                " VALUES(?,?,?,?,?,?)",
                (pipeline_id, name or "pipeline", project_dir, "RUNNING", _now(), _now()))
        for order, step in enumerate(parsed, 1):
            task_id = _new_id("task")
            task_ids.append(task_id)
            with conn:
                conn.execute(
                    "INSERT INTO tasks(id, pipeline_id, step_order, title, assigned_to,"
                    " project_dir, priority, status, prompt_payload, dry_run, attempts,"
                    " created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,0,?,?)",
                    (task_id, pipeline_id, order, step["title"], step["employee"], project_dir,
                     max(1, min(5, int(priority))), "PENDING",
                     json.dumps({"brief": step["title"]}), 1 if dry_run else 0, _now(), _now()),
                )
        db.log_event(conn, "pipeline_create", f"{name} ({len(task_ids)} steps)",
                     data={"pipeline_id": pipeline_id})
    finally:
        conn.close()

    first = dispatch(task_ids[0], root=root, force=force or dry_run)
    return {"pipeline_id": pipeline_id, "name": name, "tasks": task_ids, "first": first}


def pipeline_list(root: Path | str | None = None, limit: int = 10) -> list[dict]:
    conn = db.init_db(root)
    try:
        rows = conn.execute(
            "SELECT p.*, (SELECT COUNT(*) FROM tasks t WHERE t.pipeline_id = p.id) AS steps,"
            " (SELECT COUNT(*) FROM tasks t WHERE t.pipeline_id = p.id AND t.status='APPROVED')"
            " AS approved FROM pipelines p ORDER BY p.created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def pipeline_status(pipeline_id: str | None = None, root: Path | str | None = None) -> dict | None:
    conn = db.init_db(root)
    try:
        if pipeline_id:
            pipe = conn.execute("SELECT * FROM pipelines WHERE id = ?", (pipeline_id,)).fetchone()
        else:
            pipe = conn.execute("SELECT * FROM pipelines ORDER BY created_at DESC LIMIT 1").fetchone()
        if not pipe:
            return None
        steps = []
        for row in conn.execute(
            "SELECT * FROM tasks WHERE pipeline_id = ? ORDER BY step_order", (pipe["id"],)
        ).fetchall():
            task = dict(row)
            handoff = conn.execute(
                "SELECT * FROM handoffs WHERE task_id = ? ORDER BY created_at DESC LIMIT 1",
                (task["id"],)).fetchone()
            task["handoff"] = dict(handoff) if handoff else None
            steps.append(task)
        return {"pipeline": dict(pipe), "steps": steps}
    finally:
        conn.close()


# ------------------------------------------------------------------------ control

def _employee_pid(conn, emp_id: str):
    row = conn.execute("SELECT active_pid FROM employees WHERE id = ?", (emp_id,)).fetchone()
    if not row:
        raise ValueError(f"unknown employee {emp_id}")
    return row["active_pid"]


def pause(emp_id: str, root: Path | str | None = None) -> dict:
    conn = db.init_db(root)
    try:
        pid = _employee_pid(conn, emp_id)
        if not pid:
            return {"ok": False, "employee": emp_id, "reason": "no active pid"}
        ok, message = governor.pause_employee(pid)
        if ok:
            with conn:
                conn.execute("UPDATE employees SET status=?, updated_at=? WHERE id=?",
                             (PAUSED, _now(), emp_id))
            db.log_event(conn, "pause", message, employee_id=emp_id)
        return {"ok": ok, "employee": emp_id, "pid": pid, "message": message}
    finally:
        conn.close()


def resume(emp_id: str, root: Path | str | None = None) -> dict:
    conn = db.init_db(root)
    try:
        pid = _employee_pid(conn, emp_id)
        if not pid:
            return {"ok": False, "employee": emp_id, "reason": "no active pid"}
        ok, message = governor.resume_employee(pid)
        if ok:
            with conn:
                conn.execute("UPDATE employees SET status=?, updated_at=? WHERE id=?",
                             (WORKING, _now(), emp_id))
            db.log_event(conn, "resume", message, employee_id=emp_id)
        return {"ok": ok, "employee": emp_id, "pid": pid, "message": message}
    finally:
        conn.close()


def kill(emp_id: str, root: Path | str | None = None) -> dict:
    conn = db.init_db(root)
    try:
        pid = _employee_pid(conn, emp_id)
        if not pid:
            return {"ok": False, "employee": emp_id, "reason": "no active pid"}
        _kill_tree(int(pid))
        with conn:
            conn.execute("UPDATE employees SET status=?, active_pid=NULL, updated_at=?"
                         " WHERE id=?", (ERROR, _now(), emp_id))
            conn.execute("UPDATE tasks SET status='ERROR', updated_at=? WHERE assigned_to=?"
                         " AND status IN ('RUNNING','QUEUED')", (_now(), emp_id))
        db.log_event(conn, "kill", f"pid {pid}", employee_id=emp_id)
        return {"ok": True, "employee": emp_id, "pid": pid, "message": "terminated"}
    finally:
        conn.close()


# --------------------------------------------------------------------------- chat

def chat(emp_id: str, message: str | None = None, root: Path | str | None = None) -> int:
    root = Path(root) if root else config.project_root()
    ensure_seeded(root)
    emp = get_employee(emp_id, root)
    if not emp:
        raise ValueError(f"unknown employee {emp_id}")

    session = emp.get("harness_session_id")
    conn = db.init_db(root)
    try:
        db.log_event(conn, "chat_open", session or "new session", employee_id=emp_id)
    finally:
        conn.close()

    project = emp.get("assigned_project_dir") or str(root)
    cfg = config.load()
    timeout = int(cfg.get("harness", {}).get("timeout_sec", 1800))
    one_shot = bool(message)
    print(f"(session {session or 'new'} · /exit to leave)")

    while True:
        try:
            line = message if one_shot else input("you> ")
        except (EOFError, KeyboardInterrupt):
            print()
            break
        line = (line or "").strip()
        if not line:
            if one_shot:
                break
            continue
        if line in ("/exit", "/quit", "exit", "quit"):
            break
        argv, _ = _harness_argv(session, line)
        env = dict(os.environ, BRAIN_ROOT=str(root), NO_COLOR="1")
        try:
            proc = subprocess.run(argv, cwd=_project_cwd({"project_dir": project}, root),
                                  env=env, text=True, capture_output=True, timeout=timeout)
        except FileNotFoundError:
            print(f"error: harness '{argv[0]}' not found on PATH", file=sys.stderr)
            return 1
        except subprocess.TimeoutExpired:
            print(f"error: no answer within {timeout}s", file=sys.stderr)
            return 1
        text, discovered = _extract_output(proc.stdout or "")
        if discovered and discovered != session:
            session = discovered
            conn = db.init_db(root)
            try:
                with conn:
                    conn.execute("UPDATE employees SET harness_session_id=?, updated_at=?"
                                 " WHERE id=?", (session, _now(), emp_id))
            finally:
                conn.close()
        reply = text.strip() if text else (proc.stderr or "").strip()
        print(reply or "(empty response)")
        conn = db.init_db(root)
        try:
            db.log_event(conn, "chat", line[:200], employee_id=emp_id,
                         data={"exit": proc.returncode, "session": session})
        finally:
            conn.close()
        if one_shot:
            break
    return 0


# ------------------------------------------------------------------------- status

def snapshot(root: Path | str | None = None) -> dict:
    root = Path(root) if root else config.project_root()
    ensure_seeded(root)
    conn = db.init_db(root)
    try:
        employees = [_employee_dict(r) for r in conn.execute(
            "SELECT * FROM employees ORDER BY department, id").fetchall()]
        running = [dict(r) for r in conn.execute(
            "SELECT * FROM tasks WHERE status IN ('RUNNING','WAITING_REVIEW','QUEUED','REVISE')"
            " ORDER BY priority, created_at").fetchall()]
        feed = [dict(r) for r in conn.execute(
            "SELECT * FROM events ORDER BY id DESC LIMIT 20").fetchall()]
    finally:
        conn.close()
    return {
        "ram": governor.snapshot(),
        "governor": {
            "heavy": governor.can_spawn_worker("heavy")["allowed"],
            "light": governor.can_spawn_worker("light")["allowed"],
            "signals": governor.signals_supported(),
        },
        "employees": employees,
        "active_tasks": running,
        "events": feed,
    }
