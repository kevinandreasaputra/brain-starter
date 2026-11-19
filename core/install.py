"""Put `brain` on PATH and optionally wire an MCP client to it.

Two independent steps, both idempotent:

1. symlink ``brain`` -> ``brain.py`` inside a bin directory (default
   ``~/.local/bin``) and make sure the script is executable.
2. merge a local MCP server entry into a plain JSON OpenCode config
   (``mcp.servers.brain``), backing the file up first. JSONC files with
   comments are refused rather than corrupted.

Nothing here imports third-party packages.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

SCHEMA_URL = "https://opencode.ai/config.json"
SERVER_NAME = "brain"


def default_bin_dir() -> Path:
    return Path.home() / ".local" / "bin"


def opencode_config_path() -> Path:
    """Prefer an existing global config; never create a second competing file."""
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".config"
    folder = root / "opencode"
    for name in ("opencode.json", "opencode.jsonc"):
        if (folder / name).is_file():
            return folder / name
    return folder / "opencode.json"


def _backup(path: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = path.with_name(f"{path.name}.bak-{stamp}")
    target.write_bytes(path.read_bytes())
    return target


def mcp_entry(brain_py: Path) -> dict:
    return {"type": "local", "command": [sys.executable, str(brain_py), "mcp"]}


def _launches(path: Path, brain_py: Path) -> bool:
    """True when ``path`` exists and runs ``brain_py`` (symlink or shim text)."""
    if path.is_symlink():
        try:
            return path.resolve() == brain_py
        except OSError:
            return False
    if path.is_file():
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return False
        # the sh shim rewrites the path with forward slashes for MSYS2
        return str(brain_py) in text or str(brain_py).replace("\\", "/") in text
    return False


def _write_windows_shims(bin_path: Path, brain_py: Path) -> list[str]:
    """Launcher files for a machine without symlink privileges (no Developer Mode).

    * ``brain.cmd`` — what cmd.exe / PowerShell resolve on PATH.
    * ``brain``     — shebang script for Git Bash / MSYS2 (same path as the symlink).
    """
    py = sys.executable
    cmd_shim = bin_path / "brain.cmd"
    cmd_shim.write_text(
        f'@echo off\r\n"{py}" "{brain_py}" %*\r\n', encoding="utf-8")
    sh_shim = bin_path / "brain"
    sh_shim.write_text(
        "#!/bin/sh\n"
        f'exec "{py.replace(chr(92), "/")}" "{str(brain_py).replace(chr(92), "/")}" "$@"\n',
        encoding="utf-8")
    try:
        sh_shim.chmod(0o755)
    except OSError:
        pass
    return [str(cmd_shim), str(sh_shim)]


def _merge_opencode(config_path: Path, entry: dict, force: bool,
                    write: bool = True) -> dict:
    """Return {config, config_action, backup}; writes only when something changed."""
    existing = None
    data = {}
    if config_path.is_file():
        try:
            data = json.loads(config_path.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise ValueError(
                f"{config_path} is not plain JSON ({exc}). Either add this entry manually:\n"
                + json.dumps({"mcp": {"servers": {SERVER_NAME: entry}}}, indent=2)
                + "\nor wire it with the official CLI:\n  opencode mcp add brain --global -- "
                + " ".join(entry["command"])
            ) from exc
        if not isinstance(data, dict):
            raise ValueError(f"{config_path}: root must be a JSON object")

    mcp = data.get("mcp")
    if mcp is None:
        mcp = {}
    if not isinstance(mcp, dict):
        raise ValueError(f"{config_path}: 'mcp' must be an object")
    servers = mcp.get("servers")
    if servers is None:
        servers = {}
    if not isinstance(servers, dict):
        raise ValueError(f"{config_path}: 'mcp.servers' must be an object")
    existing = servers.get(SERVER_NAME)

    if existing == entry:
        return {"config": str(config_path), "config_action": "unchanged", "backup": None}
    if existing is not None and not force:
        raise ValueError(
            f"{config_path}: mcp.servers.{SERVER_NAME} already exists with a different "
            f"command; re-run with --force to replace it"
        )
    action = "updated" if existing is not None else "added"
    if not write:
        return {"config": str(config_path), "config_action": action, "backup": None}

    backup = _backup(config_path) if config_path.is_file() else None
    data.setdefault("$schema", SCHEMA_URL)
    data["mcp"] = {**mcp, "servers": {**servers, SERVER_NAME: entry}}
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n",
                           encoding="utf-8")
    return {
        "config": str(config_path),
        "config_action": action,
        "backup": str(backup) if backup else None,
    }


def install(bin_dir=None, client: str = "opencode", config_path=None,
            force: bool = False, dry_run: bool = False) -> dict:
    brain_py = Path(__file__).resolve().parent.parent / "brain.py"
    if not brain_py.is_file():
        raise ValueError(f"cannot find brain.py next to core/ ({brain_py})")
    if client not in ("opencode", "none"):
        raise ValueError("client must be 'opencode' or 'none'")

    bin_path = Path(bin_dir).expanduser() if bin_dir else default_bin_dir()
    target = bin_path / "brain"
    entry = mcp_entry(brain_py)

    result = {
        "brain": str(brain_py),
        "bin_dir": str(bin_path),
        "target": str(target),
        "client": client,
        "dry_run": bool(dry_run),
    }

    # --- plan what would happen (shared by dry-run and real run)
    cmd_shim = bin_path / "brain.cmd"
    if _launches(target, brain_py):
        # already wired (symlink, or a shim whose text points at brain.py)
        if (os.name == "nt" and not target.is_symlink()
                and not _launches(cmd_shim, brain_py)):
            link_action = "created"          # sh shim present but brain.cmd missing
        else:
            link_action = "unchanged"
    elif target.exists() or target.is_symlink():
        if not force:
            raise ValueError(f"{target} already exists; re-run with --force to replace it")
        link_action = "replaced"
    else:
        link_action = "created"
    result["link"] = link_action
    if os.name == "nt":
        result["note"] = ("without symlink privileges this writes brain.cmd + brain "
                          "shims instead of a symlink")
    result["on_path"] = str(bin_path) in os.environ.get("PATH", "").split(os.pathsep)
    result["mcp_entry"] = entry

    cfg_path = None
    if client == "opencode":
        cfg_path = Path(config_path).expanduser() if config_path else opencode_config_path()
        result.update(_merge_opencode(cfg_path, entry, force, write=not dry_run))

    if dry_run:
        return result

    brain_py.chmod(0o755)
    bin_path.mkdir(parents=True, exist_ok=True)
    if link_action in ("created", "replaced") and (
            target.exists() or target.is_symlink()):
        target.unlink()
    if link_action in ("created", "replaced"):
        try:
            os.symlink(brain_py, target)
        except OSError as exc:
            if os.name != "nt":
                raise
            # no symlink privilege (Windows without Developer Mode/admin):
            # fall back to launcher shims that invoke brain.py directly
            result["shims"] = _write_windows_shims(bin_path, brain_py)
            result["link"] = "shim"
            result["symlink_error"] = str(exc)
    return result


def manual_snippet(brain_py: Path | None = None) -> dict:
    brain_py = brain_py or (Path(__file__).resolve().parent.parent / "brain.py")
    return {"mcp": {"servers": {SERVER_NAME: mcp_entry(brain_py)}}}
