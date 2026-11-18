"""Zero-dependency pixel office server.

Serves a single-page canvas office and streams the live org state over
Server-Sent Events. Everything is stdlib: `ThreadingHTTPServer`, JSON, and
`core.org` for reads plus pause/resume/kill. Binds 127.0.0.1 only.

Run through the CLI:

    brain office [--port 8765] [--no-open] [--json]
"""

from __future__ import annotations

import json
import mimetypes
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import config, org  # noqa: E402

ASSET_DIR = (HERE / "assets").resolve()
INDEX = HERE / "index.html"
ACTIONS = {"pause": org.pause, "resume": org.resume, "kill": org.kill}


def collect_state(root: Path) -> dict:
    """Compact snapshot for the UI (~4-8 KB): no prompts, logs or session ids."""
    snap = org.snapshot(root)
    employees = [{
        "id": emp.get("id"), "name": emp.get("name"), "role": emp.get("role"),
        "department": emp.get("department"), "status": emp.get("status"),
        "current_task_id": emp.get("current_task_id"), "priority": emp.get("priority"),
        "weight": emp.get("weight"), "active_pid": emp.get("active_pid"),
    } for emp in snap["employees"]]
    tasks = [{
        "id": task.get("id"), "title": task.get("title"), "status": task.get("status"),
        "assigned_to": task.get("assigned_to"), "priority": task.get("priority"),
        "pipeline_id": task.get("pipeline_id"), "attempts": task.get("attempts"),
    } for task in snap["active_tasks"]]
    events = [{
        "kind": event.get("kind"), "message": event.get("message"),
        "employee_id": event.get("employee_id"), "created_at": event.get("created_at"),
    } for event in snap["events"][:10]]

    pipelines = org.pipeline_list(root, limit=4)
    pipeline = None
    if pipelines:
        detail = org.pipeline_status(pipelines[0]["id"], root)
        if detail:
            pipeline = {
                "pipeline": {key: detail["pipeline"].get(key)
                             for key in ("id", "name", "status", "project_dir")},
                "steps": [{
                    "id": step.get("id"), "title": step.get("title"),
                    "status": step.get("status"), "assigned_to": step.get("assigned_to"),
                    "step_order": step.get("step_order"), "attempts": step.get("attempts"),
                } for step in detail["steps"]],
            }

    return {
        "ts": time.time(),
        "root": str(root),
        "ram": snap["ram"],
        "governor": snap["governor"],
        "employees": employees,
        "tasks": tasks,
        "events": events,
        "pipelines": [{key: pipe.get(key) for key in
                       ("id", "name", "status", "steps", "approved")} for pipe in pipelines],
        "pipeline": pipeline,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "brain-office/1.0"

    # -- helpers ---------------------------------------------------------
    def log_message(self, fmt, *args):  # keep stderr quiet; UI is the log
        return

    def _json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _file(self, path: Path, cache: bool = False):
        if not path.is_file():
            self.send_error(404, "not found")
            return
        data = path.read_bytes()
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",
                                                  "application/json",
                                                  "image/svg+xml"):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=3600" if cache else "no-cache")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        try:
            while True:
                state = collect_state(self.server.brain_root)
                frame = "event: state\ndata: " + json.dumps(
                    state, ensure_ascii=False, separators=(",", ":")) + "\n\n"
                self.wfile.write(frame.encode("utf-8"))
                self.wfile.flush()
                time.sleep(self.server.interval)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    # -- routes ----------------------------------------------------------
    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        if path in ("/", "/index.html"):
            self._file(INDEX)
            return
        if path == "/api/state":
            self._json(collect_state(self.server.brain_root))
            return
        if path == "/events":
            self._stream()
            return
        if path.startswith("/assets/"):
            rel = path[len("/assets/"):]
            target = (ASSET_DIR / rel).resolve()
            if target != ASSET_DIR and ASSET_DIR not in target.parents:
                self.send_error(404, "not found")
                return
            self._file(target, cache=True)
            return
        self.send_error(404, "not found")

    def do_POST(self):
        if urlparse(self.path).path != "/api/control":
            self.send_error(404, "not found")
            return
        origin = self.headers.get("Origin")
        if origin and not (origin.startswith("http://127.0.0.1:")
                           or origin.startswith("http://localhost:")):
            self._json({"ok": False, "reason": "origin not allowed"}, 403)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 4096:
            self._json({"ok": False, "reason": "invalid body"}, 400)
            return
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._json({"ok": False, "reason": "invalid json"}, 400)
            return
        action = str(data.get("action") or "")
        emp_id = str(data.get("employee") or "")
        if action in ("approve", "revise"):
            task_id = str(data.get("task_id") or "")
            if not task_id and emp_id:
                emp = org.get_employee(emp_id, self.server.brain_root)
                task_id = emp.get("current_task_id") if emp else ""
            if not task_id:
                self._json({"ok": False, "reason": "no task to review"}, 400)
                return
            notes = str(data.get("notes") or "")
            try:
                res = org.review(task_id, action, notes=notes, root=self.server.brain_root)
                self._json({"ok": True, "task_id": task_id, "verdict": action, "review": res})
            except ValueError as exc:
                self._json({"ok": False, "reason": str(exc)}, 400)
            return

        if action not in ACTIONS:
            self._json({"ok": False, "reason": f"unknown action: {action}"}, 400)
            return
        if not emp_id or org.get_employee(emp_id, self.server.brain_root) is None:
            self._json({"ok": False, "reason": f"unknown employee: {emp_id}"}, 404)
            return
        try:
            result = ACTIONS[action](emp_id, self.server.brain_root)
        except ValueError as exc:
            self._json({"ok": False, "reason": str(exc)}, 400)
            return
        self._json(result)


def serve(port: int | None = None, root=None, open_browser: bool = False,
          interval: float = 1.5, announce: str = "text") -> None:
    root = Path(root) if root else config.project_root()
    configured_port = int(config.get("ui.port", 8766))
    explicit = port is not None
    target_port = int(port) if explicit else configured_port

    class OfficeServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    httpd = None
    if explicit or target_port == 0:
        try:
            httpd = OfficeServer(("127.0.0.1", target_port), Handler)
        except OSError as exc:
            if exc.errno in (48, 98, 10048):
                raise OSError(
                    f"port {target_port} is already in use by another process. "
                    f"Specify another port: brain office --port <port>"
                ) from exc
            raise
    else:
        for p in range(target_port, target_port + 50):
            try:
                httpd = OfficeServer(("127.0.0.1", p), Handler)
                break
            except OSError as exc:
                if exc.errno in (48, 98, 10048):
                    continue
                raise
        if httpd is None:
            httpd = OfficeServer(("127.0.0.1", 0), Handler)

    httpd.brain_root = root
    httpd.interval = max(0.4, float(interval))
    actual = httpd.server_address[1]
    url = f"http://127.0.0.1:{actual}/"

    if announce == "json":
        print(json.dumps({"url": url, "port": actual, "root": str(root)}), flush=True)
    elif announce == "text":
        switched = f"  (note: port {target_port} was busy)" if actual != target_port else ""
        print(f"office  {url}  root={root}{switched}", flush=True)
        print("        ctrl-c to stop · state streams over SSE", flush=True)

    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
