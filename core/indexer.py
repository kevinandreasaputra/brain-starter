"""Indexer: skills/, vault/ and tools/registry.json -> SQLite FTS5.

Progressive disclosure lives here: long documents are split into heading-aware
chunks so `brain search` returns a small, relevant slice instead of a whole file.
Indexing is incremental (content hash), so re-running is cheap on a Celeron.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

from . import config, db

VAULT_DIRS = {
    "failures": "failure",
    "references": "reference",
    "decisions": "decision",
    "academic": "academic",
    "projects": "project",
}
# nested / per-project vault areas: vault/progress/<slug>/*.md, vault/roadmap/<slug>.md
PROGRESS_DIRNAME = "progress"
ROADMAP_DIRNAME = "roadmap"
MANAGED_CATEGORIES = ("skill", "tool", "failure", "reference", "decision", "academic",
                      "project", "progress", "roadmap", "checkpoint")


def _sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()


def _clean(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """Minimal `--- key: value ---` parser (no YAML dependency)."""
    text = _clean(text)
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    meta: dict = {}
    for line in text[3:end].splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, _, value = line.partition(":")
        meta[key.strip().lower()] = value.strip().strip('"').strip("'")
    return meta, text[end + 4:].lstrip("\n")


def _first_heading(text: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
        if line.strip() and not line.startswith("#"):
            break
    return ""


def chunk_text(text: str, limit: int, max_chunks: int) -> list[str]:
    """Split markdown into <= limit sized chunks on paragraph boundaries."""
    text = _clean(text)
    if len(text) <= limit:
        return [text] if text else []
    blocks = re.split(r"\n\s*\n", text)
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for block in blocks:
        block = block.strip("\n")
        if not block:
            continue
        if len(block) > limit:  # single huge paragraph/table: hard slice
            if current:
                chunks.append("\n\n".join(current))
                current, size = [], 0
            for i in range(0, len(block), limit):
                chunks.append(block[i:i + limit])
            continue
        if size + len(block) + 2 > limit and current:
            chunks.append("\n\n".join(current))
            current, size = [], 0
        current.append(block)
        size += len(block) + 2
    if current:
        chunks.append("\n\n".join(current))
    return chunks[:max_chunks]


def _tags_from(text: str) -> list[str]:
    seen: list[str] = []
    for raw in re.split(r"[,\s]+", text or ""):
        raw = raw.strip().lower()
        if raw and raw not in seen:
            seen.append(raw)
    return seen


def build_sources(path: Path, root: Path, cfg: dict | None = None) -> list[dict]:
    """Turn one file into one or more knowledge source dicts."""
    cfg = cfg or config.load()
    limit = int(cfg["indexer"]["chunk_chars"])
    max_chunks = int(cfg["indexer"]["max_chunks_per_file"])
    max_kb = int(cfg["indexer"]["max_file_kb"])

    try:
        if path.stat().st_size > max_kb * 1024:
            return []
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    meta, body = parse_frontmatter(raw)
    rel = path.relative_to(root).as_posix()
    parent = path.parent.name

    if path.name == "SKILL.md" and parent and path.parent.parent.name == "skills":
        category, base_id = "skill", f"skill:{parent}"
        title = meta.get("title") or _first_heading(body) or parent.replace("_", " ").title()
        tags = _tags_from(meta.get("tags", "")) + [t for t in parent.split("_") if t] + ["skill"]
        body = body or raw
    elif (PROGRESS_DIRNAME == path.parent.parent.name
          and path.parent.parent.parent.name == "vault"
          and re.fullmatch(r"\d{4}-\d{2}-\d{2}", path.stem)):
        slug = parent                                   # vault/progress/<slug>/<date>.md
        category, base_id = "progress", f"progress:{slug}/{path.stem}"
        title = f"Progress {slug} — {path.stem}"
        tags = _tags_from(meta.get("tags", "")) + [category, f"p:{slug}"]
    elif parent == ROADMAP_DIRNAME and path.parent.parent.name == "vault":
        slug = path.stem                                # vault/roadmap/<slug>.md
        category, base_id = "roadmap", f"roadmap:{slug}"
        title = meta.get("title") or _first_heading(body) or f"{slug} roadmap"
        tags = _tags_from(meta.get("tags", "")) + [category, f"p:{slug}"]
    elif parent in VAULT_DIRS and path.parent.parent.name == "vault":
        category = VAULT_DIRS[parent]
        base_id = f"{category}:{path.stem}"
        title = meta.get("title") or _first_heading(body) or path.stem.replace("-", " ").title()
        tags = _tags_from(meta.get("tags", "")) + [category]
    else:
        return []

    chunks = chunk_text(body, limit, max_chunks)
    sources = []
    for idx, chunk in enumerate(chunks):
        item_id = base_id if idx == 0 else f"{base_id}#{idx + 1}"
        content = chunk if idx == 0 else f"# {title} (part {idx + 1})\n\n{chunk}"
        sources.append({
            "id": item_id,
            "category": category,
            "title": title,
            "tags": ",".join(dict.fromkeys(tags)),
            "content": content,
            "file_path": rel,
            "hash": _sha1(f"{title}\n{'|'.join(tags)}\n{content}"),
            "chunk": idx,
        })
    return sources


def build_tool_sources(root: Path) -> list[dict]:
    registry = root / "tools" / "registry.json"
    if not registry.is_file():
        return []
    try:
        data = json.loads(registry.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    tools = data.get("tools", []) if isinstance(data, dict) else []
    sources = []
    for entry in tools:
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        name = str(entry["name"])
        summary = str(entry.get("description", "")).strip()
        usage = str(entry.get("usage", "")).strip()
        path = str(entry.get("entry", ""))
        body = "\n".join(x for x in (
            f"# {name}",
            summary,
            f"Entry: {path}" if path else "",
            f"Usage: {usage}" if usage else "",
            "Keywords: " + ", ".join(map(str, entry.get("keywords", []) or [])),
        ) if x)
        sources.append({
            "id": f"tool:{name}",
            "category": "tool",
            "title": name,
            "tags": ",".join(dict.fromkeys(
                _tags_from(summary)[:6] + [str(x) for x in (entry.get("keywords") or [])] + ["tool"]
            )),
            "content": body,
            "file_path": "tools/registry.json",
            "hash": _sha1(json.dumps(entry, sort_keys=True, ensure_ascii=False)),
            "chunk": 0,
        })
    return sources


def _checkpoint_body(row) -> str:
    try:
        files = json.loads(row["files"] or "[]")
    except ValueError:
        files = []
    lines = [
        f"# Checkpoint: {row['goal'] or row['task_id']}",
        f"Task: {row['task_id']}",
        f"Project: {row['project_dir'] or ''}",
        f"Updated: {row['updated_at'] or ''}",
        "",
        "## Goal",
        row["goal"] or "",
        "",
        "## Done",
        row["done"] or "",
        "",
        "## Next",
        row["next_steps"] or "",
    ]
    if files:
        lines += ["", "## Files", "\n".join(f"- {f}" for f in files)]
    return "\n".join(lines).strip() + "\n"


def _checkpoint_sources(row, cfg: dict) -> list[dict]:
    limit = int(cfg["indexer"]["chunk_chars"])
    max_chunks = int(cfg["indexer"]["max_chunks_per_file"])
    body = _checkpoint_body(row)
    title = (row["goal"] or row["task_id"])[:200]
    task_id = row["task_id"]
    project = Path(row["project_dir"]).name if row["project_dir"] else ""
    tags = ["checkpoint"] + [t for t in _tags_from(task_id.replace("_", " ")) if len(t) > 2]
    if project:
        tags.append(project.lower())
        from . import vault as _vault  # lazy: vault imports this module
        slug = _vault.slugify(project)
        if slug and slug != "item":
            tags.append(f"p:{slug}")
    base_id = f"checkpoint:{task_id}"
    sources = []
    for idx, chunk in enumerate(chunk_text(body, limit, max_chunks)):
        item_id = base_id if idx == 0 else f"{base_id}#{idx + 1}"
        sources.append({
            "id": item_id,
            "category": "checkpoint",
            "title": title,
            "tags": ",".join(dict.fromkeys(tags)),
            "content": chunk,
            "file_path": f"storage/checkpoints/{task_id}.json",
            "hash": _sha1(f"{title}\n{'|'.join(tags)}\n{chunk}"),
            "chunk": idx,
        })
    return sources


def build_checkpoint_sources(root: Path, cfg: dict | None = None) -> list[dict]:
    """Index every saved checkpoint so `brain search` recalls past sessions."""
    cfg = cfg or config.load()
    conn = db.init_db(root)
    try:
        rows = conn.execute("SELECT * FROM checkpoints ORDER BY updated_at DESC").fetchall()
    finally:
        conn.close()
    sources: list[dict] = []
    for row in rows:
        sources.extend(_checkpoint_sources(row, cfg))
    return sources


def index_checkpoint(task_id: str, root: Path | str | None = None) -> int:
    """Reindex one checkpoint immediately (called by checkpoint.save)."""
    root = Path(root) if root else config.project_root()
    cfg = config.load()
    conn = db.init_db(root)
    try:
        row = conn.execute("SELECT * FROM checkpoints WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            return 0
        sources = _checkpoint_sources(row, cfg)
        keep = {s["id"] for s in sources}
        for source in sources:
            _apply(conn, source, force=True)
        prefix = f"checkpoint:{task_id}"
        for existing in conn.execute(
            "SELECT id FROM knowledge_items WHERE id LIKE ?", (f"{prefix}%",)
        ).fetchall():
            if existing["id"] not in keep:
                db.delete_item(conn, existing["id"])
    finally:
        conn.close()
    return len(sources)


def collect_sources(root: Path, cfg: dict | None = None) -> list[dict]:
    root = Path(root)
    sources: list[dict] = []
    skills = root / "skills"
    if skills.is_dir():
        for path in sorted(skills.glob("*/SKILL.md")):
            sources.extend(build_sources(path, root, cfg))
    vault = root / "vault"
    for folder in VAULT_DIRS:
        directory = vault / folder
        if directory.is_dir():
            for path in sorted(directory.glob("*.md")):
                sources.extend(build_sources(path, root, cfg))
    progress = vault / PROGRESS_DIRNAME
    if progress.is_dir():
        for path in sorted(progress.glob("*/*.md")):    # <slug>/YYYY-MM-DD.md
            sources.extend(build_sources(path, root, cfg))
    roadmap = vault / ROADMAP_DIRNAME
    if roadmap.is_dir():
        for path in sorted(roadmap.glob("*.md")):
            sources.extend(build_sources(path, root, cfg))
    sources.extend(build_tool_sources(root))
    sources.extend(build_checkpoint_sources(root, cfg))
    return sources


def _apply(conn, source: dict, force: bool) -> str:
    existing = db.get_item(conn, source["id"])
    if existing is not None and not force and existing["hash"] == source["hash"]:
        return "unchanged"
    db.upsert_item(
        conn,
        item_id=source["id"],
        category=source["category"],
        title=source["title"],
        tags=source["tags"],
        content=source["content"],
        file_path=source["file_path"],
        hash_=source["hash"],
        chunk=source["chunk"],
    )
    return "inserted" if existing is None else "updated"


def _prune(conn, keep_ids: set[str]) -> int:
    placeholders = ",".join("?" for _ in MANAGED_CATEGORIES)
    rows = conn.execute(
        f"SELECT id FROM knowledge_items WHERE category IN ({placeholders})",
        MANAGED_CATEGORIES,
    ).fetchall()
    removed = 0
    for row in rows:
        if row["id"] not in keep_ids:
            db.delete_item(conn, row["id"])
            removed += 1
    return removed


def reindex(root: Path | str | None = None, force: bool = False) -> dict:
    root = Path(root) if root else config.project_root()
    started = time.perf_counter()
    cfg = config.load()
    sources = collect_sources(root, cfg)

    conn = db.init_db(root)
    stats = {"inserted": 0, "updated": 0, "unchanged": 0, "removed": 0, "chunks": len(sources)}
    try:
        for source in sources:
            result = _apply(conn, source, force)
            stats[result] += 1
        stats["removed"] = _prune(conn, {s["id"] for s in sources})
        stats["total"] = conn.execute("SELECT COUNT(*) AS n FROM knowledge_items").fetchone()["n"]
        db.set_meta(conn, "last_reindex", db.now_iso())
    finally:
        conn.close()
    stats["ms"] = round((time.perf_counter() - started) * 1000, 1)
    return stats


def reindex_file(path: Path | str, root: Path | str | None = None) -> list[dict]:
    """Index a single markdown file (used by `brain vault add`)."""
    root = Path(root) if root else config.project_root()
    path = Path(path)
    sources = build_sources(path, root)
    conn = db.init_db(root)
    try:
        for source in sources:
            _apply(conn, source, force=True)
        keep = {s["id"] for s in sources}
        prefix = sources[0]["id"].split("#")[0] if sources else ""
        if prefix:
            rows = conn.execute(
                "SELECT id FROM knowledge_items WHERE file_path = ?", (sources[0]["file_path"],)
            ).fetchall()
            for row in rows:
                if row["id"].split("#")[0] == prefix and row["id"] not in keep:
                    db.delete_item(conn, row["id"])
    finally:
        conn.close()
    return sources
