"""Curated knowledge base: failure logs, references, architecture decisions.

Every entry is written as real Markdown on disk (so it survives DB loss, diffs
well in git and can be edited by hand) and indexed immediately into FTS5.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from . import config, db, indexer

CATEGORIES = {
    "failure": "failures",
    "reference": "references",
    "decision": "decisions",
    "academic": "academic",
    "project": "projects",
}

# Disabled sentinels for --project on the CLI.
_NO_PROJECT = {"", "no", "none", "off", "-"}

# progression log: one append-only markdown file per project per day
_LOG_ENTRY = re.compile(r"^- (\d{2}:\d{2}) · (.*)$")

# roadmap item marks (task-list flavours that keep plain markdown readable)
_ROADMAP_MARKS = {" ": "TODO", "~": "DOING", "x": "DONE", "X": "DONE", "-": "BLOCKED"}
ROADMAP_FILE = "vault/roadmap/{slug}.md"
PROGRESS_FILE = "vault/progress/{slug}/{date}.md"


def _slug(title: str, limit: int = 60) -> str:
    ascii_title = title.lower()
    ascii_title = re.sub(r"[^a-z0-9]+", "-", ascii_title).strip("-")
    return (ascii_title[:limit].rstrip("-") or "item")


def slugify(value: str, limit: int = 40) -> str:
    """Public slug helper (same rules as entry filenames, shorter)."""
    return _slug(str(value or ""), limit)


def project_tag(project: str) -> str:
    """Routing tag for a project slug: 'p:jineomuk' (FTS5 splits at ':')."""
    return f"p:{_slug(project, 40)}"


def get_project_tree(root: Path | str | None = None) -> dict:
    """Discover parent-child relationships among projects from vault/projects/*.md."""
    root = Path(root) if root else config.project_root()
    p_dir = root / "vault" / "projects"
    parents: dict[str, list[str]] = {}   # parent_slug -> list of child_slugs
    children: dict[str, str] = {}        # child_slug -> parent_slug
    projects: dict[str, dict] = {}       # slug -> info dict

    if not p_dir.is_dir():
        return {"parents": parents, "children": children, "projects": projects}

    for path in sorted(p_dir.glob("*.md")):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        meta, _ = indexer.parse_frontmatter(text)
        tags_raw = meta.get("tags", "")
        tags = [t.strip().lower() for t in re.split(r"[,\s]+", tags_raw) if t.strip()]

        slug = ""
        for t in tags:
            if t.startswith("p:"):
                slug = _slug(t[2:], 40)
                break
        if not slug:
            slug = _slug(meta.get("title", path.stem), 40)

        parent = meta.get("parent")
        if parent:
            parent = _slug(parent, 40)
            if parent in _NO_PROJECT:
                parent = None
        else:
            for t in tags:
                if t.startswith("parent:"):
                    parent = _slug(t[7:], 40)
                    break

        subprojects = []
        if "subprojects" in meta:
            subprojects = [_slug(s, 40) for s in re.split(r"[,\s]+", meta["subprojects"])
                           if s.strip() and _slug(s, 40) not in _NO_PROJECT]

        rel_path = str(path.relative_to(root)) if path.is_relative_to(root) else str(path)
        projects[slug] = {
            "slug": slug,
            "title": meta.get("title", slug),
            "parent": parent,
            "subprojects": subprojects,
            "file": rel_path,
            "tags": tags,
        }

    for slug, info in list(projects.items()):
        p = info.get("parent")
        if p:
            children[slug] = p
            if p not in parents:
                parents[p] = []
            if slug not in parents[p]:
                parents[p].append(slug)
        for sub in info.get("subprojects", []):
            children[sub] = slug
            if slug not in parents:
                parents[slug] = []
            if sub not in parents[slug]:
                parents[slug].append(sub)

    return {"parents": parents, "children": children, "projects": projects}


def project_tags(project: str, root: Path | str | None = None) -> list[str]:
    """Routing tags for a project slug, including parent tags if it is a child project."""
    if not project or str(project).lower() in _NO_PROJECT:
        return []
    raw = str(project).strip()
    tags: list[str] = []
    if "/" in raw:
        parts = [_slug(p, 40) for p in raw.split("/") if p.strip()]
        for p in parts:
            if p and p != "item":
                tag = f"p:{p}"
                if tag not in tags:
                    tags.append(tag)
        combined = _slug("-".join(parts), 40)
        if combined and f"p:{combined}" not in tags:
            tags.append(f"p:{combined}")
        return tags

    slug = _slug(raw, 40)
    if not slug or slug == "item":
        return []
    tags.append(f"p:{slug}")
    tree = get_project_tree(root)
    parent = tree["children"].get(slug)
    if parent and f"p:{parent}" not in tags:
        tags.append(f"p:{parent}")
    return tags


def active_project_slug() -> str | None:
    """Slug of the project remembered by `brain init --project-dir`, if any."""
    root = config.project_root()
    if not (root / "storage" / "brain_memory.db").exists():
        return None
    conn = db.init_db(root)
    try:
        current = db.get_meta(conn, "current_project")
    finally:
        conn.close()
    if not current:
        return None
    return _slug(Path(current).name or current, 40) or None


def _unique_path(directory: Path, stem: str) -> Path:
    candidate = directory / f"{stem}.md"
    n = 2
    while candidate.exists():
        candidate = directory / f"{stem}-{n}.md"
        n += 1
    return candidate


def add(category: str, title: str, tags: str, content: str,
        root: Path | str | None = None, project: str | None = None,
        parent: str | None = None, subprojects: str | list[str] | None = None) -> dict:
    category = (category or "").strip().lower()
    if category not in CATEGORIES:
        raise ValueError(f"category must be one of {', '.join(CATEGORIES)}")
    title = (title or "").strip()
    content = (content or "").strip()
    if not title:
        raise ValueError("title is required")
    if not content:
        raise ValueError("content is required (use --content - to read stdin)")

    root = Path(root) if root else config.project_root()
    directory = root / "vault" / CATEGORIES[category]
    directory.mkdir(parents=True, exist_ok=True)

    date = time.strftime("%Y-%m-%d", time.gmtime())
    path = _unique_path(directory, f"{date}-{_slug(title)}")
    tag_list = [t.strip().lower() for t in re.split(r"[,\n]+", tags or "") if t.strip()]
    if category not in tag_list:
        tag_list.append(category)

    if project and str(project).lower() not in _NO_PROJECT:
        ptags = project_tags(project, root)
        for pt in reversed(ptags):
            if pt not in tag_list:
                tag_list.insert(0, pt)

    parent_val = _slug(parent, 40) if parent and str(parent).lower() not in _NO_PROJECT else None
    if parent_val:
        p_tag = f"parent:{parent_val}"
        if p_tag not in tag_list:
            tag_list.append(p_tag)
        if f"p:{parent_val}" not in tag_list:
            tag_list.append(f"p:{parent_val}")

    sub_list = []
    if subprojects:
        if isinstance(subprojects, str):
            sub_list = [_slug(s, 40) for s in re.split(r"[,\s]+", subprojects) if s.strip()]
        else:
            sub_list = [_slug(str(s), 40) for s in subprojects if str(s).strip()]
        sub_list = [s for s in sub_list if s not in _NO_PROJECT]
        if sub_list and "parent-project" not in tag_list:
            tag_list.append("parent-project")

    extra_frontmatter = ""
    if parent_val:
        extra_frontmatter += f"parent: {parent_val}\n"
    if sub_list:
        extra_frontmatter += f"subprojects: {', '.join(sub_list)}\n"

    body = (
        "---\n"
        f"title: {title}\n"
        f"category: {category}\n"
        f"tags: {', '.join(dict.fromkeys(tag_list))}\n"
        f"{extra_frontmatter}"
        f"created_at: {db.now_iso()}\n"
        "source: brain vault add\n"
        "---\n\n"
        f"{content}\n"
    )
    path.write_text(body, encoding="utf-8")
    sources = indexer.reindex_file(path, root)
    return {
        "id": sources[0]["id"] if sources else f"{category}:{path.stem}",
        "path": str(path),
        "category": category,
        "chunks": len(sources),
    }


def list_items(root: Path | str | None = None, category: str | None = None,
               limit: int = 20) -> list[dict]:
    conn = db.init_db(root)
    try:
        sql = "SELECT id, category, title, tags, file_path, updated_at FROM knowledge_items WHERE 1=1"
        params: list = []
        if category:
            sql += " AND category = ?"
            params.append(category)
        else:
            placeholders = ",".join("?" for _ in indexer.VAULT_DIRS.values())
            sql += f" AND category IN ({placeholders})"
            params.extend(indexer.VAULT_DIRS.values())
        sql += " AND chunk = 0 ORDER BY updated_at DESC, id LIMIT ?"
        params.append(max(1, int(limit)))
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def show(item_id: str, root: Path | str | None = None) -> dict | None:
    conn = db.init_db(root)
    try:
        row = db.get_item(conn, item_id)
        return dict(row) if row else None
    finally:
        conn.close()


# ------------------------------------------------------------- progression log
# Append-only, one file per project per day: vault/progress/<slug>/YYYY-MM-DD.md
# Written by `brain log`, read first thing by `brain project` (bootstrap ritual).

def resolve_project(project: str | None) -> str:
    """'auto' -> active project, 'none' -> error, anything else -> slug."""
    value = (project or "auto").strip()
    if value.lower() == "auto":
        value = active_project_slug() or ""
    if not value or value.lower() in _NO_PROJECT:
        raise ValueError("no active project — pass --project <slug> "
                         "(set one with `brain init --project-dir PATH`)")
    slug = _slug(value, 40)
    if not slug or slug == "item":
        raise ValueError(f"cannot derive a project slug from {value!r}")
    return slug


def _parse_log(text: str) -> list[dict]:
    """Entries out of one append-only log file (continuation lines are joined)."""
    entries: list[dict] = []
    for line in text.splitlines():
        m = _LOG_ENTRY.match(line)
        if m:
            entries.append({"time": m.group(1), "text": m.group(2).strip()})
        elif entries and line.startswith("  ") and line.strip():
            entries[-1]["text"] = f"{entries[-1]['text']} {line.strip()}"
    return entries


def add_log(project: str | None, text: str, root: Path | str | None = None,
            date: str | None = None, source: str = "brain log") -> dict:
    """Append one timestamped line to the project progression log and index it."""
    slug = resolve_project(project)
    text = (text or "").strip()
    if not text:
        raise ValueError("log text is required (omit the argument to read today's log)")
    root = Path(root) if root else config.project_root()
    date = date or time.strftime("%Y-%m-%d", time.gmtime())
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise ValueError("date must be YYYY-MM-DD")

    directory = root / "vault" / "progress" / slug
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{date}.md"

    lines = text.splitlines()
    stamp = time.strftime("%H:%M", time.gmtime())
    entry = f"- {stamp} · {lines[0]}" + ("" if not source else f"  [source: {source}]")
    if len(lines) > 1:
        entry += "\n" + "\n".join(f"  {line}" for line in lines[1:])

    if path.exists():
        body = path.read_text(encoding="utf-8")
        path.write_text(body.rstrip("\n") + "\n" + entry + "\n", encoding="utf-8")
    else:
        path.write_text(
            "---\n"
            f"title: Progress log — {slug}\n"
            "category: progress\n"
            f"tags: {project_tag(slug)}, progress\n"
            f"created_at: {db.now_iso()}\n"
            "source: brain log\n"
            "---\n\n"
            f"# Progress log — {slug}\n\n"
            f"{entry}\n",
            encoding="utf-8",
        )
    sources = indexer.reindex_file(path, root)
    return {"slug": slug, "date": date, "time": stamp, "entry": entry,
            "path": str(path), "chunks": len(sources)}


def read_progress(project: str | None, root: Path | str | None = None,
                  limit: int = 5, date: str | None = None) -> list[dict]:
    """Latest progression entries (newest first); `date` pins one day file."""
    slug = slugify(project or "")
    if not slug:
        return []
    root = Path(root) if root else config.project_root()
    directory = root / "vault" / "progress" / slug
    if not directory.is_dir():
        return []
    if date:
        files = [f for f in [directory / f"{date}.md"] if f.is_file()]
    else:
        files = sorted(directory.glob("*.md"), reverse=True)
    rel_base = f"vault/progress/{slug}"
    out: list[dict] = []
    for path in files:
        try:
            body = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for item in reversed(_parse_log(body)):
            out.append({"date": path.stem, **item, "file": f"{rel_base}/{path.name}"})
            if len(out) >= limit:
                return out
    return out


# -------------------------------------------------------------------- roadmap
# One status board per project: vault/roadmap/<slug>.md.
# Item marks: - [ ] TODO · - [~] DOING · - [x] DONE · - [-] BLOCKED.

def parse_roadmap(text: str) -> dict:
    items: list[dict] = []
    section = ""
    for line in text.splitlines():
        heading = _first_heading(line)
        if heading:
            section = heading
            continue
        m = re.match(r"^-\s\[(.)\]\s+(.*)$", line.rstrip())
        if m:
            items.append({"status": _ROADMAP_MARKS.get(m.group(1), "TODO"),
                          "section": section, "text": m.group(2).strip()})
    counts: dict[str, int] = {}
    for item in items:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    return {"items": items, "counts": counts,
            "total": len(items),
            "active": sum(1 for i in items if i["status"] != "DONE")}


def _first_heading(line: str) -> str:
    line = line.strip()
    return line.lstrip("#").strip() if line.startswith("#") else ""


def write_roadmap(project: str | None, content: str, root: Path | str | None = None) -> dict:
    slug = resolve_project(project)
    content = (content or "").strip()
    if not content:
        raise ValueError("roadmap content is required (markdown, items like '- [ ] TODO item')")
    root = Path(root) if root else config.project_root()
    directory = root / "vault" / "roadmap"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{slug}.md"
    if path.exists():
        body = path.read_text(encoding="utf-8")
        meta, _ = indexer.parse_frontmatter(body)
    else:
        meta = {}
    first = _first_heading(content.splitlines()[0] if content.splitlines() else "") or ""
    title = meta.get("title") or first or f"{slug} roadmap"
    tags = list(dict.fromkeys(_tags(meta.get("tags", "")) + [project_tag(slug), "roadmap"]))
    path.write_text(
        "---\n"
        f"title: {title}\n"
        "category: roadmap\n"
        f"tags: {', '.join(tags)}\n"
        f"created_at: {meta.get('created_at') or db.now_iso()}\n"
        "source: brain roadmap set\n"
        "---\n\n"
        f"{content}\n",
        encoding="utf-8",
    )
    sources = indexer.reindex_file(path, root)
    parsed = parse_roadmap(content)
    return {"slug": slug, "path": str(path), "chunks": len(sources), **parsed}


def read_roadmap(project: str | None, root: Path | str | None = None) -> dict | None:
    slug = slugify(project or "")
    if not slug:
        return None
    root = Path(root) if root else config.project_root()
    path = root / "vault" / "roadmap" / f"{slug}.md"
    if not path.is_file():
        return None
    try:
        body = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    meta, markdown = indexer.parse_frontmatter(body)
    parsed = parse_roadmap(markdown)
    return {"slug": slug, "title": meta.get("title") or f"{slug} roadmap",
            "file": f"vault/roadmap/{slug}.md", **parsed}


def _tags(text: str) -> list[str]:
    return [t.strip().lower() for t in re.split(r"[,\n]+", text or "") if t.strip()]
