#!/usr/bin/env python3
"""Turn a GitHub repo or local folder into a small registered brain tool.

    python3 tools/repo_to_tool.py --repo https://github.com/owner/project --name my_tool
    python3 tools/repo_to_tool.py --path ./vendored/project --name my_tool --dry-run

The wrapper keeps the vendored snapshot in `tools/vendor/<name>/`, exposes
`info`, `analyze` and a `run` passthrough to the detected entrypoint, writes
`skills/<name>/SKILL.md`, registers the tool in `tools/registry.json` and
reindexes FTS5 so `brain search "<name>" --category tool` finds it.

Only github.com is supported for remote sources (zip download or git clone).
Nothing is executed during analysis; review the vendored code before `run`.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import config, indexer  # noqa: E402

UA = "Mozilla/5.0 (X11; Linux x86_64) brain-repo-to-tool/1.0"
MAX_DOWNLOAD = 60 * 1024 * 1024
MAX_VENDOR = 40 * 1024 * 1024
MAX_FILE = 5 * 1024 * 1024

IGNORE_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", "env",
    "dist", "build", ".mypy_cache", ".pytest_cache", ".ruff_cache", "target",
    ".next", ".nuxt", "coverage", ".idea", ".vscode",
}
IGNORE_FILES = {".DS_Store", "Thumbs.db"}

LANGUAGES = {
    ".py": "Python", ".js": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript", ".jsx": "JavaScript", ".go": "Go",
    ".rs": "Rust", ".rb": "Ruby", ".php": "PHP", ".java": "Java", ".kt": "Kotlin",
    ".c": "C", ".h": "C", ".cpp": "C++", ".cc": "C++", ".cs": "C#", ".swift": "Swift",
    ".sh": "Shell", ".lua": "Lua", ".r": "R", ".ex": "Elixir", ".exs": "Elixir",
}


# ------------------------------------------------------------------------ source

def _iter_files(base: Path):
    """Yield relative posix paths, skipping vendor/build noise."""
    for current, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d not in IGNORE_DIRS and not d.startswith("."))
        for name in sorted(files):
            if name in IGNORE_FILES or name.startswith("."):
                continue
            path = Path(current) / name
            if path.is_symlink() or not path.is_file():
                continue
            yield path.relative_to(base).as_posix()


def _read(path: Path, limit: int = 200_000) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read(limit)
    except OSError:
        return ""


def _copy_tree(src: Path, dest: Path) -> int:
    dest.mkdir(parents=True, exist_ok=True)
    total = 0
    count = 0
    for rel in _iter_files(src):
        source = src / rel
        try:
            size = source.stat().st_size
        except OSError:
            continue
        if size > MAX_FILE:
            continue
        total += size
        if total > MAX_VENDOR:
            raise ValueError(f"repo larger than {MAX_VENDOR // (1024 * 1024)}MB; trim it first")
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(source, target)
            count += 1
        except OSError:
            continue
    return count


def _parse_repo(repo: str) -> tuple[str, str, str | None]:
    repo = (repo or "").strip().rstrip("/")
    if "github.com" not in repo:
        if re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            owner, name = repo.split("/", 1)
            return owner, name.removesuffix(".git"), None
        raise ValueError("only github.com URLs or owner/repo are supported")
    rest = repo.split("github.com", 1)[1].lstrip("/:").strip("/")
    parts = [p for p in rest.split("/") if p]
    if len(parts) < 2:
        raise ValueError(f"cannot parse repo from {repo!r}")
    owner, name = parts[0], parts[1].removesuffix(".git")
    branch = None
    if len(parts) >= 4 and parts[2] in ("tree", "blob"):
        branch = "/".join(parts[3:])
    return owner, name, branch


def _download_zip(owner: str, name: str, dest: Path, branch: str | None) -> str:
    branches = [b for b in (branch, "main", "master") if b]
    errors = []
    for candidate in dict.fromkeys(branches):
        url = f"https://codeload.github.com/{owner}/{name}/zip/refs/heads/{candidate}"
        try:
            request = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(request, timeout=60) as response:
                data = response.read(MAX_DOWNLOAD + 1)
        except (urllib.error.URLError, OSError) as exc:
            errors.append(f"{candidate}: {exc}")
            continue
        if len(data) > MAX_DOWNLOAD:
            raise ValueError(f"download exceeds {MAX_DOWNLOAD // (1024 * 1024)}MB")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for member in archive.infolist():
                if member.is_dir():
                    continue
                parts = Path(member.filename).parts
                if not parts or member.filename.startswith("/") or ".." in parts:
                    raise ValueError(f"unsafe zip member: {member.filename}")
                rel = Path(*parts[1:]) if len(parts) > 1 else Path(parts[0])
                if not rel.parts:
                    continue
                target = dest / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    continue
                with archive.open(member) as source, open(target, "wb") as out:
                    shutil.copyfileobj(source, out, 1024 * 256)
        return candidate
    raise SystemExit("error: GitHub download failed (" + "; ".join(errors) + ")")


# ---------------------------------------------------------------------- analysis

def _detect_license(base: Path) -> str:
    candidates = [p for p in base.iterdir()
                  if p.is_file() and re.match(r"^(licen[cs]e|copying)", p.name, re.I)]
    if not candidates:
        return "UNKNOWN (no LICENSE file)"
    text = _read(candidates[0], 4000)
    lowered = text.lower()
    if "mit license" in lowered or "permission is hereby granted, free of charge" in lowered:
        return "MIT"
    if "apache license" in lowered and "version 2.0" in lowered:
        return "Apache-2.0"
    if "gnu general public license" in lowered and "version 3" in lowered:
        return "GPL-3.0"
    if "gnu general public license" in lowered and "version 2" in lowered:
        return "GPL-2.0"
    if "bsd 3-clause" in lowered or "redistribution and use in source and binary forms" in lowered:
        return "BSD-3-Clause" if "neither the name" in lowered else "BSD-2-Clause"
    if "mozilla public license" in lowered:
        return "MPL-2.0"
    if "the unlicense" in lowered or "this is free and unencumbered software" in lowered:
        return "Unlicense"
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return (first[:80] or "UNKNOWN") + " (unclassified)"


def _python_entries(base: Path) -> list[dict]:
    entries = []
    for rel in _iter_files(base):
        if not rel.endswith(".py"):
            continue
        text = _read(base / rel, 200_000)
        has_main = bool(re.search(r'if\s+__name__\s*==\s*[\'"]__main__[\'"]', text))
        has_func = bool(re.search(r"^def main\s*\(", text, re.M))
        if has_main or has_func:
            entries.append({
                "path": rel,
                "kind": "python",
                "signal": "__main__" if has_main else "def main()",
                "depth": rel.count("/"),
                "lines": text.count("\n") + 1,
            })
    entries.sort(key=lambda item: (item["depth"], item["lines"]))
    return entries


def _node_entries(base: Path) -> list[dict]:
    package = base / "package.json"
    if not package.is_file():
        return []
    try:
        data = json.loads(package.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entries = []
    bin_field = data.get("bin")
    if isinstance(bin_field, str) and bin_field:
        entries.append({"path": bin_field.lstrip("./"), "kind": "node", "signal": "bin"})
    elif isinstance(bin_field, dict):
        for name, path in bin_field.items():
            if isinstance(path, str) and path:
                entries.append({"path": path.lstrip("./"), "kind": "node", "signal": f"bin:{name}"})
    main = data.get("main")
    if isinstance(main, str) and main and (base / main).is_file():
        entries.append({"path": main.lstrip("./"), "kind": "node", "signal": "main"})
    return entries


def _dependencies(base: Path) -> list[str]:
    deps: list[str] = []

    requirements = base / "requirements.txt"
    if requirements.is_file():
        for line in _read(requirements, 20_000).splitlines():
            line = line.strip()
            if line and not line.startswith("#") and not line.startswith("-"):
                deps.append(re.split(r"[<>=!~\[; ]", line)[0])

    pyproject = base / "pyproject.toml"
    if pyproject.is_file():
        text = _read(pyproject, 60_000)
        match = re.search(r"dependencies\s*=\s*\[(.*?)\]", text, re.S)
        if match:
            for item in re.findall(r'["\']([^"\']+)["\']', match.group(1)):
                deps.append(re.split(r"[<>=!~\[; ]", item)[0])

    package = base / "package.json"
    if package.is_file():
        try:
            data = json.loads(package.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        for key in ("dependencies", "peerDependencies"):
            if isinstance(data.get(key), dict):
                deps.extend(str(name) for name in data[key])

    seen, unique = set(), []
    for dep in deps:
        dep = dep.strip()
        if dep and dep.lower() not in seen:
            seen.add(dep.lower())
            unique.append(dep)
    return unique[:30]


def analyze(base: Path) -> dict:
    files = list(_iter_files(base))
    extensions = Counter(Path(rel).suffix.lower() for rel in files)
    language = "Unknown"
    for ext, _count in extensions.most_common():
        if ext in LANGUAGES:
            language = LANGUAGES[ext]
            break

    readme = None
    for candidate in ("README.md", "README.rst", "README.txt", "readme.md", "README"):
        if (base / candidate).is_file():
            readme = _read(base / candidate, 12_000)[:6000]
            readme = f"{candidate}\n\n{readme}"
            break

    py_entries = _python_entries(base)
    node_entries = _node_entries(base)
    entries = py_entries + node_entries
    primary = entries[0] if entries else None

    return {
        "language": language,
        "files": len(files),
        "bytes": sum((base / rel).stat().st_size for rel in files
                     if (base / rel).exists()),
        "extensions": dict(extensions.most_common(8)),
        "license": _detect_license(base),
        "readme": readme,
        "entrypoints": entries[:5],
        "entry": primary,
        "dependencies": _dependencies(base),
    }


# ---------------------------------------------------------------------- generator

def _keywords(info: dict) -> list[str]:
    words = [info["language"].lower(), "generated", "repo"]
    words += [dep.lower() for dep in info["dependencies"][:5]]
    return list(dict.fromkeys(w for w in words if w))


def render_wrapper(name: str, source: str, info: dict) -> str:
    entry = info.get("entry") or {}
    entry_path = entry.get("path") or ""
    kind = entry.get("kind") or ""
    keywords = _keywords(info)
    # a Windows path (C:\Users\...) inside the module docstring would be read
    # as \UXXXXXXXX escapes and fail to compile — double the backslashes there
    doc_source = source.replace("\\", "\\\\")
    metadata = {
        "name": name,
        "source": source,
        "license": info["license"],
        "language": info["language"],
        "entry": entry_path,
        "kind": kind,
        "dependencies": info["dependencies"][:10],
        "keywords": keywords,
        "files": info["files"],
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    return f'''#!/usr/bin/env python3
"""Generated wrapper for {name}.

Source:  {doc_source}
License: {info["license"]}
Entry:   {entry_path or "(none detected)"}

This file is generated by tools/repo_to_tool.py. The upstream snapshot lives in
tools/vendor/{name}/ and is NOT executed during analysis. Review it before use.

    python3 tools/{name}.py info
    python3 tools/{name}.py analyze
    python3 tools/{name}.py run -- --help
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

NAME = {name!r}
SOURCE = {source!r}
LICENSE = {info["license"]!r}
ENTRY = {entry_path!r}
KIND = {kind!r}
VENDOR = Path(__file__).resolve().parent / "vendor" / NAME

INFO = {json.dumps(metadata, indent=4, ensure_ascii=False)}


def analyze() -> dict:
    return INFO


def run(extra: list[str]) -> int:
    if not VENDOR.is_dir():
        print(f"error: vendored snapshot missing at {{VENDOR}}", file=sys.stderr)
        return 2
    if not ENTRY:
        print("error: no entrypoint detected; import the vendored code directly", file=sys.stderr)
        print(f"vendor: {{VENDOR}}", file=sys.stderr)
        return 2
    target = VENDOR / ENTRY
    if not target.is_file():
        print(f"error: entrypoint not found: {{target}}", file=sys.stderr)
        return 2
    argv = [sys.executable, str(target)] if KIND == "python" else ["node", str(target)]
    return subprocess.call(argv + list(extra), cwd=str(VENDOR))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=f"{{NAME}} — generated brain tool wrapper")
    parser.add_argument("--self-test", action="store_true")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("info", help="metadata (default)")
    sub.add_parser("analyze", help="metadata as JSON")
    run_parser = sub.add_parser("run", help="passthrough to the detected entrypoint")
    run_parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)

    if args.self_test:
        ok = VENDOR.is_dir() and (not ENTRY or (VENDOR / ENTRY).is_file())
        print("OK" if ok else "FAILED")
        return 0 if ok else 1
    if args.cmd == "analyze":
        print(json.dumps(analyze(), indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "run":
        extra = list(args.args)
        if extra and extra[0] == "--":
            extra = extra[1:]
        return run(extra)

    print(f"{{NAME}} · {{INFO['language']}} · license {{LICENSE or 'UNKNOWN'}}")
    print(f"source: {{SOURCE}}")
    print(f"entry:  {{ENTRY or '(none detected)'}}")
    print(f"vendor: {{VENDOR}}")
    print("commands: info | analyze | run -- <args> | --self-test")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def render_skill(name: str, source: str, info: dict, catalog: dict) -> str:
    entry = info.get("entry") or {}
    entry_path = entry.get("path") or "(none detected)"
    readme = (info.get("readme") or "").strip()
    summary = ""
    if readme:
        body = readme.split("\n", 1)[1] if "\n" in readme else readme
        for line in body.splitlines():
            line = line.strip()
            if line and not line.startswith(("#", "!", "[", "<", "`", "|", "-", "*")):
                summary = line[:240]
                break
    summary = summary or f"{info['language']} tool generated from {source}."
    deps = ", ".join(info["dependencies"][:8]) or "none detected"
    regen = f"--repo {source}" if source.startswith("http") else f"--path {source}"
    return f'''---
title: {name}
tags: {", ".join(_keywords(info))}
---

# {name}

{summary}

- Source: {source}
- License: {info["license"]}
- Language: {info["language"]}
- Entry: `{entry_path}`
- Vendored: `tools/vendor/{name}/`
- Wrapper: `tools/{name}.py`
- Dependencies: {deps}

## When to use
Use when a task needs the upstream capability described above and the vendored
snapshot is acceptable (no auto-updates, no upstream support).

## Commands
```bash
python3 tools/{name}.py info            # what this is
python3 tools/{name}.py analyze         # machine-readable metadata
python3 tools/{name}.py run -- --help   # passthrough to the entrypoint
python3 tools/{name}.py --self-test
```

## Rules
1. Read the vendored code before running it on real input; the wrapper only
   shells out to `{entry_path}` with the arguments you pass.
2. Do not edit inside `tools/vendor/{name}/` — regeneration overwrites it.
3. Respect the upstream license ({info["license"]}); keep this note attached.
4. Network/GPU/credential requirements are the upstream's, not brain's.

## Regenerate
```bash
python3 tools/repo_to_tool.py {regen} --name {name} --force
```
'''


# ----------------------------------------------------------------------- registry

def _registry_path(root: Path) -> Path:
    return root / "tools" / "registry.json"


def register(root: Path, entry: dict) -> dict:
    path = _registry_path(root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {"version": 1, "tools": []}
    except (OSError, ValueError):
        data = {"version": 1, "tools": []}
    tools = [tool for tool in data.get("tools", [])
             if isinstance(tool, dict) and tool.get("name") != entry["name"]]
    tools.append(entry)
    tools.sort(key=lambda tool: str(tool.get("name", "")))
    data.update({"version": max(1, int(data.get("version", 1))), "tools": tools,
                 "updated_at": time.strftime("%Y-%m-%d", time.gmtime())})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return data


# ---------------------------------------------------------------------------- cli

def _validate_name(name: str) -> str:
    name = (name or "").strip().lower().replace("-", "_")
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", name):
        raise ValueError("name must be lowercase letters/digits/underscore (2-41 chars)")
    return name


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="turn a repo into a registered brain tool")
    parser.add_argument("--repo", default=None, help="https://github.com/owner/project")
    parser.add_argument("--path", default=None, help="local folder to vendor")
    parser.add_argument("--name", required=True)
    parser.add_argument("--dry-run", action="store_true", help="analyze and print the plan, write nothing")
    parser.add_argument("--force", action="store_true", help="overwrite an existing wrapper/vendor")
    parser.add_argument("--no-index", action="store_true", help="skip brain reindex")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if bool(args.repo) == bool(args.path):
        print("error: pass exactly one of --repo or --path", file=sys.stderr)
        return 2
    try:
        name = _validate_name(args.name)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    root = config.project_root()
    config.ensure_layout()
    vendor = root / "tools" / "vendor" / name
    wrapper_path = root / "tools" / f"{name}.py"
    if not args.force and not args.dry_run and (wrapper_path.exists() or vendor.exists()):
        print(f"error: {wrapper_path} or {vendor} already exists; use --force", file=sys.stderr)
        return 2

    staging = root / "storage" / "tmp" / f"{name}-{uuid.uuid4().hex[:6]}"
    cleanup: list[Path] = []
    try:
        if args.path:
            source_dir = Path(args.path).expanduser().resolve()
            if not source_dir.is_dir():
                print(f"error: not a directory: {source_dir}", file=sys.stderr)
                return 2
            source = str(source_dir)
            if args.dry_run:
                base = source_dir
            else:
                _copy_tree(source_dir, staging)
                cleanup.append(staging)
                base = staging
        else:
            try:
                owner, repo_name, branch = _parse_repo(args.repo)
            except ValueError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
            source = f"https://github.com/{owner}/{repo_name}"
            _download_zip(owner, repo_name, staging, branch)
            cleanup.append(staging)
            base = staging

        info = analyze(base)
        plan = {
            "name": name,
            "source": source,
            "language": info["language"],
            "files": info["files"],
            "bytes": info["bytes"],
            "license": info["license"],
            "entry": info["entry"],
            "dependencies": info["dependencies"][:10],
            "keywords": _keywords(info),
            "wrapper": str(wrapper_path),
            "skill": str(root / "skills" / name / "SKILL.md"),
            "vendor": str(vendor),
        }

        if args.dry_run:
            if args.json:
                print(json.dumps(plan, indent=2, ensure_ascii=False))
            else:
                print(f"dry-run · {name} · {info['language']} · {info['files']} files · "
                      f"{info['bytes'] // 1024}KB · license {info['license']}")
                entry = info.get("entry")
                print(f"entry: {entry['path'] + ' (' + entry['signal'] + ')' if entry else 'none'}")
                if info["dependencies"]:
                    print("deps:  " + ", ".join(info["dependencies"][:10]))
                print(f"would write {wrapper_path}")
                print(f"would write {root / 'skills' / name / 'SKILL.md'}")
                print(f"would vendor into {vendor}")
            return 0

        # stage -> vendor
        if vendor.exists():
            shutil.rmtree(vendor)
        vendor.parent.mkdir(parents=True, exist_ok=True)
        if base == staging:
            shutil.move(str(staging), str(vendor))
            cleanup = [p for p in cleanup if p != staging]
        else:
            _copy_tree(base, vendor)

        wrapper_path.write_text(render_wrapper(name, source, info), encoding="utf-8")
        wrapper_path.chmod(0o755)

        skill_dir = root / "skills" / name
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(render_skill(name, source, info, plan),
                                            encoding="utf-8")

        catalog = register(root, {
            "name": name,
            "description": f"{info['language']} tool vendored from {source}"
                           + (f" · entry {info['entry']['path']}" if info.get("entry") else ""),
            "usage": f"python3 tools/{name}.py info|analyze|run -- <args>",
            "entry": f"tools/{name}.py",
            "keywords": plan["keywords"],
            "source": source,
            "license": info["license"],
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        })

        report: dict = {"plan": plan, "registered": len(catalog["tools"])}
        if not args.no_index:
            report["index"] = indexer.reindex(root)
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            entry = info.get("entry")
            print(f"created tools/{name}.py · {info['files']} files · license {info['license']}")
            print(f"entry: {entry['path'] + ' (' + entry['signal'] + ')' if entry else 'none detected'}")
            print(f"skill: skills/{name}/SKILL.md · registry tools: {len(catalog['tools'])}")
            if report.get("index"):
                index = report["index"]
                print(f"indexed: {index.get('files', '?')} files · "
                      f"{index.get('chunks', '?')} chunks")
            print(f"verify: brain search \"{name}\" --category tool")
        return 0
    finally:
        for path in cleanup:
            shutil.rmtree(path, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
