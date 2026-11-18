"""Lazy, zero-dependency loading of config.json.

Only the standard library is used. The file is read at most once per process
(mtime-aware), so CLI commands stay fast and stay in sync with manual edits.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

DEFAULTS = {
    "version": 1,
    "root": "auto",
    "harness": {
        "adapter": "opencode",
        "model": "omniroute/antigravity/gemini-3.8-flash-medium",
        "binary": "opencode",
        "run_args": ["run", "--format", "json", "--auto"],
        "session_flag": "--session",
        "model_flag": "--model",
        "agy_binary": "agy",
        "timeout_sec": 1800,
    },
    "governor": {
        "ram_warn_pct": 70,
        "ram_critical_pct": 82,
        "max_concurrent_heavy": 1,
        "max_concurrent_light": 2,
        "load_per_core_warn": 1.5,
        "poll_ms": 2000,
        "sample_cache_ms": 1500,
    },
    "ui": {"port": 8766, "poll_ms": 1500},
    "cdp": {
        "port": 9222,
        "chromium_bin": None,
        "flags": [
            "--headless=new",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--no-first-run",
            "--no-default-browser-check",
            "--remote-debugging-address=127.0.0.1",
        ],
    },
    "indexer": {"chunk_chars": 4000, "max_file_kb": 512, "max_chunks_per_file": 64},
    "init": {"max_skill_names": 8, "max_tool_names": 8, "max_tokens_hint": 400},
}

_CACHE: dict = {"path": None, "mtime": None, "data": None}


def _base_root() -> Path:
    """Where brain.py and config.json live (never depends on config.json)."""
    env = os.environ.get("BRAIN_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    return Path(__file__).resolve().parent.parent


def project_root() -> Path:
    """Resolve the brain root.

    Order: $BRAIN_ROOT -> config "root" (if not "auto") -> directory of brain.py.
    """
    if os.environ.get("BRAIN_ROOT"):
        return _base_root()
    raw = _read_raw().get("root", "auto")
    if isinstance(raw, str) and raw not in ("", "auto"):
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = _base_root() / p
        return p.resolve()
    return _base_root()


def _config_path() -> Path:
    return _base_root() / "config.json"


def _read_raw() -> dict:
    path = _config_path()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    if _CACHE["data"] is not None and _CACHE["mtime"] == mtime and _CACHE["path"] == str(path):
        return _CACHE["data"]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    _CACHE.update(path=str(path), mtime=mtime, data=data)
    return data


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def load() -> dict:
    """Full config with defaults merged in."""
    return _merge(DEFAULTS, _read_raw())


def get(path: str, default=None):
    """Dotted lookup: get("governor.ram_critical_pct")."""
    node = load()
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def storage_dir(sub: str | None = None) -> Path:
    base = project_root() / "storage"
    return base / sub if sub else base


def ensure_layout() -> Path:
    """Create the runtime directories if missing. Cheap and idempotent."""
    root = project_root()
    for rel in ("storage", "storage/checkpoints", "storage/logs", "vault",
                "vault/failures", "vault/references", "vault/decisions", "skills", "tools"):
        (root / rel).mkdir(parents=True, exist_ok=True)
    return root
