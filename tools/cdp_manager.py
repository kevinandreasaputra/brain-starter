#!/usr/bin/env python3
"""Shared headless browser (CDP) manager — one Chromium/Chrome for every agent.

Zero dependencies: the DevTools WebSocket client is ~100 lines of stdlib socket
code. Keeps RAM flat by reusing a single browser instance and one tab per job.

    python3 tools/cdp_manager.py ensure
    python3 tools/cdp_manager.py status [--json]
    python3 tools/cdp_manager.py tabs
    python3 tools/cdp_manager.py open  --url "data:text/html,<h1>hi</h1>"
    python3 tools/cdp_manager.py eval  --expr "document.title"
    python3 tools/cdp_manager.py stop
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import config  # noqa: E402

try:
    import fcntl
except ImportError:
    fcntl = None


def _lock_path() -> Path:
    return ROOT / "storage" / "cdp.lock"


class cdp_lease:
    """Context manager for acquiring an exclusive lease on the shared CDP browser.

    Ensures FIFO non-preemptive access across all agents/processes:
      - Agent queues up and waits for the lock.
      - Upon acquisition, ensures CDP is running and updates lease holder metadata.
      - Upon release, clears holder metadata.
      - Launches/schedules background idle check so that if no lease is requested
        within `cdp.idle_kill_sec` (default 120s), the browser process is auto-killed.
    """

    def __init__(self, agent: str = "agent", purpose: str = "general", timeout: float = 60.0,
                 port: int | None = None, auto_ensure: bool = True):
        self.agent = agent
        self.purpose = purpose
        self.timeout = timeout
        self.port = port or int(config.get("cdp.port", 9222))
        self.auto_ensure = auto_ensure
        self._fd = None

    def __enter__(self):
        lock_file = _lock_path()
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        self._fd = open(lock_file, "a+", encoding="utf-8")

        start = time.time()
        acquired = False
        while time.time() - start < self.timeout:
            if fcntl:
                try:
                    fcntl.flock(self._fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except (BlockingIOError, OSError):
                    time.sleep(0.25)
            else:
                acquired = True
                break

        if not acquired:
            curr_state = _read_state()
            holder = curr_state.get("lease_holder", "unknown")
            holder_purpose = curr_state.get("lease_purpose", "")
            raise TimeoutError(
                f"CDP queue timeout ({self.timeout}s): browser busy by {holder} ({holder_purpose})"
            )

        state = _read_state()
        state.update({
            "lease_holder": self.agent,
            "lease_purpose": self.purpose,
            "lease_acquired_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "last_active": time.time(),
        })
        _write_state(state)

        if self.auto_ensure:
            ensure(self.port, quiet=True)

        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        state = _read_state()
        state.pop("lease_holder", None)
        state.pop("lease_purpose", None)
        state.pop("lease_acquired_at", None)
        state["last_active"] = time.time()
        _write_state(state)

        if self._fd:
            try:
                if fcntl:
                    fcntl.flock(self._fd.fileno(), fcntl.LOCK_UN)
                self._fd.close()
            except OSError:
                pass
            self._fd = None

        idle_sec = int(config.get("cdp.idle_kill_sec", 120))
        if idle_sec > 0:
            trigger_idle_reaper(self.port, idle_sec)


def trigger_idle_reaper(port: int | None = None, idle_sec: int = 120) -> None:
    """Spawn a detached daemon check that stops CDP if idle for > idle_sec."""
    port = port or int(config.get("cdp.port", 9222))
    cmd = [
        sys.executable,
        str(ROOT / "tools" / "cdp_manager.py"),
        "reap-idle",
        "--port", str(port),
        "--idle-sec", str(idle_sec)
    ]
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
              "stderr": subprocess.DEVNULL}
    if os.name != "nt":
        kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **kwargs)


def reap_idle(port: int | None = None, idle_sec: int = 120) -> bool:
    """Wait idle_sec, then stop CDP — but only if the browser is really idle.

    Three guards, all of them learned from a real collision:
      1. Singleton: one waiting reaper per port (flock on storage/cdp.reaper.lock),
         so repeated leases cannot stack up a pile of killer daemons.
      2. Activity: any CDP call touches storage/cdp.activity, so a tab being
         driven without a lease counts as busy.
      3. Live tabs: never kill a browser that still has non-blank page tabs —
         that would destroy another agent's work in progress.
    """
    port = port or int(config.get("cdp.port", 9222))

    guard_path = ROOT / "storage" / "cdp.reaper.lock"
    guard_path.parent.mkdir(parents=True, exist_ok=True)
    guard = open(guard_path, "a+", encoding="utf-8")
    if fcntl:
        try:
            fcntl.flock(guard.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            guard.close()
            return False  # an earlier reaper is already waiting for this port
    try:
        time.sleep(idle_sec)

        state = _read_state()
        if state.get("lease_holder"):
            return False  # a lease is held

        elapsed = time.time() - last_activity(state)
        if elapsed < idle_sec:
            return False  # somebody touched the browser recently

        lock_file = _lock_path()
        keeper = None
        if fcntl:
            keeper = open(lock_file, "a+", encoding="utf-8")
            try:
                fcntl.flock(keeper.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except (BlockingIOError, OSError):
                keeper.close()
                return False  # a lease is being taken right now
        try:
            return _finish_idle(port, state)
        finally:
            if keeper:
                try:
                    keeper.close()
                except OSError:
                    pass
    finally:
        try:
            guard.close()
        except OSError:
            pass


def _finish_idle(port: int, state: dict) -> bool:
    """Last gate before stopping: is anyone's tab still open?"""
    live = live_user_tabs(port)
    if live:
        state["reaper_last_skip"] = {
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "reason": "live tabs without a lease",
            "tabs": live[:5],
        }
        _write_state(state)
        return False
    stop(port)
    return True


def _state_path() -> Path:
    return ROOT / "storage" / "cdp.json"


def _read_state() -> dict:
    try:
        return json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_state(data: dict) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _activity_path() -> Path:
    return ROOT / "storage" / "cdp.activity"


def heartbeat() -> None:
    """Record that *someone* touched the browser, lease or not.

    The reaper used to look only at lease metadata, so an agent driving a tab
    directly (`open` / `eval`, which took no lease) looked "idle" while it was
    working, and got its browser killed mid-job. A touched file is cheap,
    lock-free and survives the state file being rewritten by another process.
    """
    try:
        _activity_path().parent.mkdir(parents=True, exist_ok=True)
        _activity_path().touch()
    except OSError:
        pass


def last_activity(state: dict | None = None) -> float:
    state = state if state is not None else _read_state()
    stamps = [float(state.get("last_active") or 0)]
    try:
        stamps.append(_activity_path().stat().st_mtime)
    except OSError:
        pass
    return max(stamps)


def live_user_tabs(port: int | None = None) -> list[dict]:
    """Page tabs that hold real work (anything not `about:blank`).

    This is the guard the idle reaper was missing: a browser full of somebody
    else's tabs must never be killed just because no lease is held.
    """
    port = port or int(config.get("cdp.port", 9222))
    out = []
    for tab in list_tabs(port):
        if (tab.get("type") or "") != "page":
            continue
        url = (tab.get("url") or "").strip()
        if url and not url.startswith("about:"):
            out.append({"id": tab.get("id"), "url": url[:160],
                        "title": (tab.get("title") or "")[:80]})
    return out


def _http_json(port: int, path: str, timeout: float = 2.0, method: str = "GET"):
    url = f"http://127.0.0.1:{port}{path}"
    request = urllib.request.Request(url, method=method,
                                     headers={"Host": f"127.0.0.1:{port}"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8", "replace"))


def version(port: int | None = None, timeout: float = 1.0):
    port = port or int(config.get("cdp.port", 9222))
    try:
        return _http_json(port, "/json/version", timeout)
    except Exception:
        return None


def find_browser() -> str | None:
    configured = config.get("cdp.chromium_bin")
    candidates = [configured, os.environ.get("BRAIN_CHROME")]
    if sys.platform == "darwin":
        candidates += [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ]
    candidates += [
        shutil.which("google-chrome"), shutil.which("google-chrome-stable"),
        shutil.which("chromium"), shutil.which("chromium-browser"),
        shutil.which("microsoft-edge"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def ensure(port: int | None = None, quiet: bool = False) -> dict:
    port = port or int(config.get("cdp.port", 9222))
    existing = version(port)
    if existing:
        if not quiet:
            print(f"cdp: reusing port {port} · {existing.get('Browser', 'unknown')}")
        return {"running": True, "reused": True, "port": port, **existing}

    binary = find_browser()
    if not binary:
        raise SystemExit("error: no Chromium/Chrome binary found; set cdp.chromium_bin in config.json")

    profile = ROOT / "storage" / "browser-profile"
    profile.mkdir(parents=True, exist_ok=True)
    flags = list(config.get("cdp.flags") or [])
    if not any(flag.startswith("--user-data-dir") for flag in flags):
        flags.append(f"--user-data-dir={profile}")
    argv = [binary, *flags, f"--remote-debugging-port={port}", "about:blank"]
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
              "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(argv, **kwargs)

    deadline = time.time() + 15
    info = None
    while time.time() < deadline:
        info = version(port, timeout=0.5)
        if info:
            break
        if proc.poll() is not None:
            raise SystemExit(f"error: browser exited with code {proc.returncode}")
        time.sleep(0.25)
    if not info:
        raise SystemExit("error: CDP did not become ready within 15s")

    _write_state({"pid": proc.pid, "port": port, "binary": binary,
                  "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    if not quiet:
        print(f"cdp: started pid {proc.pid} on port {port} · {info.get('Browser', '')}")
    return {"running": True, "reused": False, "pid": proc.pid, "port": port, **info}


def status(port: int | None = None) -> dict:
    port = port or int(config.get("cdp.port", 9222))
    info = version(port)
    state = _read_state()
    if not info:
        return {"running": False, "port": port, "pid": state.get("pid")}
    tabs = []
    try:
        tabs = _http_json(port, "/json/list")
    except Exception:
        pass
    return {"running": True, "port": port, "pid": state.get("pid"),
            "browser": info.get("Browser"), "websocket": info.get("webSocketDebuggerUrl"),
            "lease_holder": state.get("lease_holder"),
            "lease_purpose": state.get("lease_purpose"),
            "lease_acquired_at": state.get("lease_acquired_at"),
            "tabs": [{"id": t.get("id"), "type": t.get("type"), "url": t.get("url")[:120],
                      "title": (t.get("title") or "")[:80]} for t in tabs]}


def stop(port: int | None = None) -> dict:
    state = _read_state()
    pid = state.get("pid")
    stopped = False
    if pid:
        try:
            os.kill(int(pid), 15)
            stopped = True
        except OSError:
            pass
        deadline = time.time() + 5
        while time.time() < deadline and _pid_alive(int(pid)):
            time.sleep(0.1)
        if _pid_alive(int(pid)):
            try:
                os.kill(int(pid), 9)
            except OSError:
                pass
    try:
        _state_path().unlink()
    except OSError:
        pass
    return {"stopped": stopped, "pid": pid, "port": port or config.get("cdp.port", 9222)}


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def list_tabs(port: int | None = None) -> list[dict]:
    port = port or int(config.get("cdp.port", 9222))
    try:
        return _http_json(port, "/json/list")
    except Exception:
        return []


def open_tab(url: str, port: int | None = None) -> dict:
    port = port or int(config.get("cdp.port", 9222))
    heartbeat()
    ensure(port, quiet=True)
    quoted = urllib.parse.quote(url, safe="")
    return _http_json(port, f"/json/new?{quoted}", timeout=5, method="PUT")


def close_tab(tab_id: str, port: int | None = None) -> bool:
    port = port or int(config.get("cdp.port", 9222))
    heartbeat()
    try:
        _http_json(port, f"/json/close/{tab_id}", timeout=5)
        return True
    except Exception:
        return False


# --------------------------------------------------------------------- websocket

class WS:
    """Minimal RFC6455 client (text frames only) for the DevTools protocol."""

    def __init__(self, url: str, timeout: float = 20.0):
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or "127.0.0.1"
        port = parts.port or 80
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        self.buffer = b""
        key = base64.b64encode(os.urandom(16)).decode()
        handshake = (
            f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(handshake.encode())
        header = b""
        while b"\r\n\r\n" not in header:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("CDP closed during handshake")
            header += chunk
        head, _, rest = header.partition(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise ConnectionError(f"CDP handshake failed: {head[:120]!r}")
        self.buffer = rest
        self.next_id = 1

    def send(self, payload: bytes, opcode: int = 1) -> None:
        length = len(payload)
        header = bytearray([0x80 | opcode])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", length)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", length)
        mask = os.urandom(4)
        header += mask
        self.sock.sendall(bytes(header) + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def _read_exact(self, n: int) -> bytes:
        while len(self.buffer) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("CDP socket closed")
            self.buffer += chunk
        data, self.buffer = self.buffer[:n], self.buffer[n:]
        return data

    def recv(self) -> str:
        fragments = []
        while True:
            first, second = self._read_exact(2)
            fin = bool(first & 0x80)
            opcode = first & 0x0F
            masked = bool(second & 0x80)
            length = second & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else b""
            payload = self._read_exact(length)
            if masked:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 8:
                raise ConnectionError("CDP sent close frame")
            if opcode == 9:
                self.send(payload, opcode=10)
                continue
            if opcode == 10:
                continue
            fragments.append(payload)
            if fin:
                return b"".join(fragments).decode("utf-8", "replace")

    def call(self, method: str, params: dict | None = None, timeout: float = 30.0) -> dict:
        heartbeat()  # raw WS users count as activity too
        message_id = self.next_id
        self.next_id += 1
        self.sock.settimeout(timeout)
        self.send(json.dumps({"id": message_id, "method": method,
                              "params": params or {}}).encode())
        while True:
            message = json.loads(self.recv())
            if message.get("id") == message_id:
                return message

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def _pick_tab(port: int, tab_id: str | None, url_contains: str | None) -> dict:
    tabs = [t for t in list_tabs(port) if t.get("type") == "page"]
    if tab_id:
        for tab in tabs:
            if tab.get("id") == tab_id:
                return tab
        raise SystemExit(f"error: no tab {tab_id}")
    if url_contains:
        for tab in tabs:
            if url_contains in (tab.get("url") or ""):
                return tab
        raise SystemExit(f"error: no tab matching {url_contains!r}")
    if not tabs:
        raise SystemExit("error: no page tabs; run `open --url ...` first")
    return tabs[0]


def evaluate(expression: str, tab_id: str | None = None, url_contains: str | None = None,
             port: int | None = None, timeout: float = 30.0) -> dict:
    port = port or int(config.get("cdp.port", 9222))
    heartbeat()
    tab = _pick_tab(port, tab_id, url_contains)
    ws_url = tab.get("webSocketDebuggerUrl")
    if not ws_url:
        raise SystemExit("error: tab has no debugger websocket (non-page target?)")
    ws = WS(ws_url, timeout=timeout)
    try:
        reply = ws.call("Runtime.evaluate", {
            "expression": expression, "returnByValue": True,
            "awaitPromise": True, "userGesture": True,
        }, timeout=timeout)
    finally:
        ws.close()
    result = reply.get("result", {})
    if "exceptionDetails" in result:
        return {"ok": False, "error": result["exceptionDetails"].get("text", "exception"),
                "details": result["exceptionDetails"]}
    return {"ok": True, "value": (result.get("result") or {}).get("value"),
            "type": (result.get("result") or {}).get("type")}


# ------------------------------------------------------------------------- capture

JSON_HINT = re.compile(r"json|graphql", re.I)


def _ws_call(ws, method: str, params: dict | None = None, events: list | None = None,
             timeout: float = 30.0) -> dict:
    """Send one CDP command, collecting events until its own reply arrives.

    The plain `WS.call` throws events away, which is fine for `eval` but useless for
    network capture: the interesting data *is* the events.
    """
    ws.sock.settimeout(timeout)
    heartbeat()
    message_id = ws.next_id
    ws.next_id += 1
    ws.send(json.dumps({"id": message_id, "method": method, "params": params or {}}).encode())
    while True:
        message = json.loads(ws.recv())
        if message.get("id") == message_id:
            if "error" in message:
                error = message["error"]
                raise RuntimeError(f"{method} failed: {error.get('message', error)}")
            return message.get("result") or {}
        if events is not None and "method" in message:
            events.append(message)


def capture(url: str, port: int | None = None, seconds: float = 8.0,
            match: str | None = None, bodies: bool = True, max_bodies: int = 10,
            body_max_bytes: int = 300_000, tab_id: str | None = None,
            keep_tab: bool = False, timeout: float = 60.0,
            actions: list[str] | None = None, action_gap: float = 1.5) -> dict:
    """Load `url` in the shared browser and record the network responses it makes.

    This is the Tier-2 path for JS shells (x.com, threads.com): the HTML carries no
    data, but the page fetches the real post JSON over XHR/GraphQL. So we attach
    BEFORE navigating, enable Network events, navigate, then list what came back and
    (optionally) pull the bodies of the JSON-looking ones.

    `actions` are JS snippets run every `action_gap` seconds while listening — that is
    how infinite-scroll pagination is triggered (e.g. scroll to load more replies)
    without losing the network frames those fetches produce.

    Returns urls/statuses/mime types for every response plus the fetched bodies.
    """
    port = port or int(config.get("cdp.port", 9222))
    ensure(port, quiet=True)
    match_re = re.compile(match) if match else None

    own_tab = False
    if tab_id:
        pages = [t for t in list_tabs(port) if t.get("id") == tab_id]
        if not pages:
            raise SystemExit(f"error: no tab {tab_id}")
        tab = pages[0]
    else:
        tab = open_tab("about:blank", port)
        own_tab = True
    ws_url = tab.get("webSocketDebuggerUrl")
    if not ws_url:
        raise SystemExit("error: tab has no debugger websocket (non-page target?)")

    events: list[dict] = []
    ws = WS(ws_url, timeout=timeout)
    try:
        # enable BEFORE navigating: otherwise the first XHRs are already gone
        _ws_call(ws, "Page.enable", {}, events, timeout)
        _ws_call(ws, "Network.enable", {"maxTotalBufferSize": 60_000_000}, events, timeout)
        nav = _ws_call(ws, "Page.navigate", {"url": url}, events, timeout)

        pending = list(actions or [])
        actions_run = 0
        next_action_at = time.time() + action_gap
        deadline = time.time() + max(seconds, 0.5)
        ws.sock.settimeout(1.0)
        while time.time() < deadline:
            if pending and time.time() >= next_action_at:
                script = pending.pop(0)
                try:
                    _ws_call(ws, "Runtime.evaluate",
                             {"expression": script, "returnByValue": True}, events, timeout)
                    actions_run += 1
                except (RuntimeError, ConnectionError):
                    pass
                next_action_at = time.time() + action_gap
            try:
                events.append(json.loads(ws.recv()))
            except (TimeoutError, socket.timeout):
                continue
            except ConnectionError:
                break

        responses: dict[str, dict] = {}
        sizes: dict[str, int] = {}
        types: dict[str, str] = {}
        types_by_rid: dict[str, str] = {}
        for message in events:
            method = message.get("method")
            params = message.get("params") or {}
            if method == "Network.responseReceived":
                response = params.get("response") or {}
                rid = params.get("requestId")
                if not rid:
                    continue
                responses[rid] = {
                    "url": response.get("url"),
                    "status": response.get("status"),
                    "mime": response.get("mimeType"),
                    "resource": params.get("type"),
                    "from_disk_cache": response.get("fromDiskCache"),
                    "content_range": response.get("headers", {}).get("content-length"),
                }
                types_by_rid[rid] = types.get(rid, "")
            elif method == "Network.loadingFinished":
                sizes[params.get("requestId")] = params.get("encodedDataLength")
            elif method == "Network.requestWillBeSent":
                types[params.get("requestId")] = ((params.get("type") or "").upper())

        for rid, info in responses.items():
            info["encoded_bytes"] = sizes.get(rid)
            info["initiator"] = types.get(rid)
            info["resource"] = info.get("resource") or types_by_rid.get(rid)

        wanted = []
        for rid, info in responses.items():
            url_of = info.get("url") or ""
            mime = info.get("mime") or ""
            if match_re:
                if match_re.search(url_of):
                    wanted.append(rid)
            elif JSON_HINT.search(mime) or JSON_HINT.search(url_of):
                wanted.append(rid)
        wanted = wanted[:max_bodies]

        fetched: list[dict] = []
        if bodies:
            for rid in wanted:
                info = responses.get(rid, {})
                entry = {"url": info.get("url"), "status": info.get("status"),
                         "mime": info.get("mime"), "body": None, "truncated": False}
                try:
                    result = _ws_call(ws, "Network.getResponseBody", {"requestId": rid},
                                      events, timeout)
                    body = result.get("body") or ""
                    if result.get("base64Encoded"):
                        try:
                            body = base64.b64decode(body).decode("utf-8", "replace")
                        except Exception:  # noqa: BLE001 - non-text payloads stay as-is
                            body = ""
                    if len(body) > body_max_bytes:
                        body = body[:body_max_bytes]
                        entry["truncated"] = True
                    entry["body"] = body
                except (RuntimeError, ConnectionError) as exc:
                    entry["error"] = str(exc)
                fetched.append(entry)

        final: dict = {}
        try:
            probe = _ws_call(ws, "Runtime.evaluate",
                             {"expression": "({href: location.href, title: document.title})",
                              "returnByValue": True}, events, timeout)
            final = (probe.get("result") or {}).get("value") or {}
        except (RuntimeError, ConnectionError):
            final = {}
    finally:
        ws.close()
        if own_tab and not keep_tab:
            close_tab(tab.get("id"), port)

    return {
        "ok": True,
        "requested_url": url,
        "final_url": final.get("href"),
        "title": final.get("title"),
        "frame_id": nav.get("frameId"),
        "tab_id": tab.get("id"),
        "response_count": len(responses),
        "responses": sorted(responses.values(),
                            key=lambda r: r.get("url") or ""),
        "bodies": fetched,
        "bodies_wanted": len(wanted),
        "actions_run": actions_run,
        "seconds": seconds,
    }


# -------------------------------------------------------------------------- cli

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="shared headless browser manager (CDP)")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--port", type=int, default=None, help="CDP port (default 9222)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("ensure", parents=[common],
                       help="start the shared browser if it is not running")
    p.add_argument("--json", action="store_true")
    for name in ("status", "tabs"):
        sp = sub.add_parser(name, parents=[common])
        sp.add_argument("--json", action="store_true")
    st = sub.add_parser("stop", parents=[common],
                        help="stop the shared browser (refuses while tabs are open)")
    st.add_argument("--json", action="store_true")
    st.add_argument("--force", action="store_true",
                    help="stop even if other agents still have tabs open")
    op = sub.add_parser("open", parents=[common], help="open a new tab")
    op.add_argument("--url", required=True)
    op.add_argument("--json", action="store_true")
    cl = sub.add_parser("close", parents=[common], help="close a tab")
    cl.add_argument("--tab", required=True)
    ev = sub.add_parser("eval", parents=[common], help="evaluate JS in a tab")
    ev.add_argument("--expr", required=True)
    ev.add_argument("--tab", default=None)
    ev.add_argument("--url-contains", default=None)
    ev.add_argument("--timeout", type=float, default=30.0)

    cp = sub.add_parser("capture", parents=[common],
                        help="load a URL and record the network responses it makes (Tier 2)")
    cp.add_argument("--url", required=True)
    cp.add_argument("--seconds", type=float, default=8.0,
                    help="how long to listen after navigation (default 8)")
    cp.add_argument("--match", default=None,
                    help="regex; only fetch bodies for matching URLs (default: json/graphql)")
    cp.add_argument("--no-bodies", action="store_true", help="list responses only")
    cp.add_argument("--max-bodies", type=int, default=10)
    cp.add_argument("--tab", default=None, help="reuse an existing tab id")
    cp.add_argument("--keep-tab", action="store_true", help="do not close the tab afterwards")
    cp.add_argument("--timeout", type=float, default=60.0)
    cp.add_argument("--out", default=None, help="write the full JSON report to this file")
    cp.add_argument("--json", action="store_true")

    rp = sub.add_parser("reap-idle", parents=[common], help="internal daemon idle reaper")
    rp.add_argument("--idle-sec", type=int, default=120)

    ls = sub.add_parser("lease", parents=[common], help="test acquiring a lease")
    ls.add_argument("--agent", default="cli_user")
    ls.add_argument("--purpose", default="manual_test")
    ls.add_argument("--hold-sec", type=int, default=5)
    ls.add_argument("--timeout", type=float, default=30.0)

    args = parser.parse_args(argv)
    port = args.port or int(config.get("cdp.port", 9222))

    if args.cmd == "ensure":
        data = ensure(port)
        if args.json:
            print(json.dumps(data, indent=2))
        return 0

    if args.cmd == "status":
        data = status(port)
        if args.json:
            print(json.dumps(data, indent=2))
        elif data["running"]:
            print(f"running · pid {data.get('pid')} · port {data['port']} · {data.get('browser')}")
            holder = data.get("lease_holder")
            print(f"lease    : {holder or 'free'} "
                  f"{('· ' + str(data.get('lease_purpose'))) if holder else ''}")
            live = [t for t in data.get("tabs", [])
                    if t.get("type") == "page" and (t.get("url") or "").startswith("http")]
            if live:
                print(f"busy tabs: {len(live)} (reaper will NOT kill while these stay open)")
            for tab in data.get("tabs", []):
                print(f"  [{tab['type']}] {tab['id'][:12]}  {tab['url']}")
        else:
            print(f"not running on port {data['port']} · start with: cdp_manager.py ensure")
        return 0 if data["running"] else 0

    if args.cmd == "stop":
        live = live_user_tabs(port)
        if live and not getattr(args, "force", False):
            print(f"refusing to stop: {len(live)} tab(s) still open — another agent may be working")
            for tab in live[:5]:
                print(f"  {tab['id'][:12]}  {tab['url']}")
            print("use --force if you are sure")
            return 1
        data = stop(port)
        if args.json:
            print(json.dumps(data, indent=2))
        else:
            print(f"stopped pid {data['pid']}" if data["stopped"] else "nothing to stop")
        return 0

    if args.cmd == "tabs":
        tabs = list_tabs(port)
        if args.json:
            print(json.dumps(tabs, indent=2))
        for tab in tabs:
            print(f"{tab.get('type'):8} {tab.get('id')[:12]}  {(tab.get('url') or '')[:100]}")
        return 0

    if args.cmd == "open":
        with cdp_lease(agent="cdp_manager", purpose=f"open {args.url[:50]}", port=port):
            tab = open_tab(args.url, port)
        if args.json:
            print(json.dumps(tab, indent=2))
        else:
            print(f"opened {tab.get('id')} · {args.url[:100]}")
        return 0

    if args.cmd == "close":
        print("closed" if close_tab(args.tab, port) else "error: could not close tab")
        return 0

    if args.cmd == "eval":
        with cdp_lease(agent="cdp_manager", purpose=f"eval {args.expr[:40]}", port=port):
            result = evaluate(args.expr, tab_id=args.tab, url_contains=args.url_contains, port=port,
                              timeout=args.timeout)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if result.get("ok") else 1

    if args.cmd == "capture":
        with cdp_lease(agent="cdp_manager", purpose=f"capture {args.url[:60]}", port=port):
            report = capture(args.url, port=port, seconds=args.seconds, match=args.match,
                             bodies=not args.no_bodies, max_bodies=args.max_bodies,
                             tab_id=args.tab, keep_tab=args.keep_tab, timeout=args.timeout)
        if args.out:
            Path(args.out).write_text(json.dumps(report, indent=2, ensure_ascii=False),
                                      encoding="utf-8")
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            print(f"captured {report['response_count']} responses from {args.url[:80]}")
            print(f"final: {report.get('final_url')}  ·  {report.get('title')!r}")
            for body in report["bodies"]:
                size = len(body.get("body") or "")
                print(f"  BODY {body.get('status')} {size:>8}B  {(body.get('url') or '')[:110]}")
            for item in report["responses"][:40]:
                print(f"  RESP {item.get('status')} {item.get('mime')} "
                      f"{(item.get('url') or '')[:110]}")
            if args.out:
                print(f"report -> {args.out}")
        return 0 if report.get("ok") else 1

    if args.cmd == "reap-idle":
        stopped = reap_idle(port=port, idle_sec=args.idle_sec)
        return 0 if stopped else 1

    if args.cmd == "lease":
        print(f"[*] Requesting lease for {args.agent} ({args.purpose})...")
        try:
            with cdp_lease(agent=args.agent, purpose=args.purpose, timeout=args.timeout, port=port):
                print(f"[+] Lease acquired by {args.agent}. Holding for {args.hold_sec}s...")
                time.sleep(args.hold_sec)
                print("[*] Releasing lease...")
            print("[+] Lease released. Idle reaper triggered.")
            return 0
        except TimeoutError as e:
            print(f"[-] {e}")
            return 2

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
