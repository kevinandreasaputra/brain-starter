#!/usr/bin/env python3
"""brain — hierarchical multi-agent workspace CLI (zero dependencies).

Phase 1 surface: init, reindex, search, vault, checkpoint, selftest.
Everything is stdlib only; heavy modules are imported per-command so that
`brain init` stays in the tens of milliseconds.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

T0 = time.perf_counter()
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

VERSION = "1.0.0-phase5"


# ----------------------------------------------------------------------- helpers

def _short(text, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "\u2026"


def _display_path(path) -> str:
    try:
        p = Path(path).expanduser().resolve()
        home = Path.home()
        if p == home or home in p.parents:
            return "~/" + p.relative_to(home).as_posix()
        return str(p)
    except (OSError, ValueError):
        return str(path)


def _age(iso: str) -> str:
    try:
        then = time.mktime(time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError):
        return "?"
    delta = max(0, int(time.time() - then + time.timezone))
    if delta < 90:
        return f"{delta}s ago"
    if delta < 5400:
        return f"{delta // 60}m ago"
    if delta < 172800:
        return f"{delta // 3600}h ago"
    return f"{delta // 86400}d ago"


def _emit(data, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False))


# -------------------------------------------------------------------------- init

def cmd_init(args) -> int:
    from core import checkpoint, config, db, governor

    root = config.ensure_layout()
    conn = db.init_db(root)
    try:
        counts = db.counts_by_category(conn)
        skill_names = [
            r["id"].split(":", 1)[1]
            for r in conn.execute(
                "SELECT id FROM knowledge_items WHERE category='skill' AND chunk=0 "
                "ORDER BY id LIMIT ?", (int(config.get("init.max_skill_names", 8)),)
            ).fetchall()
        ]
        tool_names = [
            r["id"].split(":", 1)[1]
            for r in conn.execute(
                "SELECT id FROM knowledge_items WHERE category='tool' AND chunk=0 "
                "ORDER BY id LIMIT ?", (int(config.get("init.max_tool_names", 8)),)
            ).fetchall()
        ]
        active = conn.execute(
            "SELECT id, status FROM employees WHERE status <> 'IDLE' "
            "ORDER BY updated_at DESC LIMIT 5"
        ).fetchall()
        project = None
        if args.project_dir:
            project = str(Path(args.project_dir).expanduser().resolve())
            db.set_meta(conn, "current_project", project)
        else:
            project = db.get_meta(conn, "current_project")
    finally:
        conn.close()

    snap = governor.snapshot()
    cp = checkpoint.latest(root, project_dir=project) if project else checkpoint.latest(root)

    # measured context (never guessed): lets the agent pace checkpoints honestly
    try:
        from core import contextwin
        info = contextwin.current(directory=Path.cwd().name)
    except Exception:
        info = None

    payload = {
        "version": VERSION,
        "root": str(root),
        "project": project,
        "ram": snap,
        "knowledge": counts,
        "skills": skill_names,
        "tools": tool_names,
        "active": [dict(r) for r in active],
        "checkpoint": cp,
        "context": info,
    }
    if args.json:
        _emit(payload, True)
        return 0

    lines = [f"BRAIN v{VERSION.split('-')[0]}  root={_display_path(root)}  "
             f"project={_display_path(project) if project else '-'}"]
    lines.append(governor.format_line(snap))
    lines.append("Skills %d: %s" % (counts.get("skill", 0), ", ".join(skill_names) or "-"))
    lines.append("Tools %d: %s" % (counts.get("tool", 0), ", ".join(tool_names) or "-"))
    lines.append("Vault: failure %d · reference %d · decision %d · academic %d · "
                 "project %d" % (
                     counts.get("failure", 0), counts.get("reference", 0),
                     counts.get("decision", 0), counts.get("academic", 0),
                     counts.get("project", 0)))
    if active:
        lines.append("Active: " + ", ".join(f"{r['id']}({r['status']})" for r in active))
    else:
        lines.append("Active: none")
    if cp:
        lines.append('Checkpoint: %s "%s" (%s) \u00b7 %d files' % (
            cp["task_id"], _short(cp["goal"], 56), _age(cp.get("updated_at", "")),
            len(cp.get("files") or [])))
    else:
        lines.append("Checkpoint: none")
    # measured context (never guessed): lets the agent pace checkpoints honestly
    if info and info.get("pct") is not None:
        lines.append(f"Context: {info['pct']}%  {info['used_tokens']:,}/"
                     f"{info['threshold_tokens']:,} tokens · {info['compactions']} "
                     "auto-compaction(s) · measured (OpenCode keeps going)")
    else:
        lines.append("Context: unknown (run `brain ctx` for detail)")
    if not counts.get("skill"):
        lines.append("Hint: run `brain reindex` to index skills/, vault/ and tools/.")
    lines.append('Next: brain search "<query>" \u00b7 brain vault add \u00b7 brain checkpoint save')
    print("\n".join(lines))
    return 0


# ----------------------------------------------------------------------- reindex

def cmd_ctx(args) -> int:
    """Report the REAL context usage of the running OpenCode session.

    Agents used to estimate this and then stop working at an imaginary ceiling.
    OpenCode auto-compacts, so the number is for pacing checkpoints, not for quitting.
    """
    from core import contextwin

    # default to the newest session of THIS directory, not of the whole machine
    info = contextwin.current(session_id=args.session,
                              directory=args.dir if args.dir is not None else Path.cwd().name)
    if args.json:
        if info:
            _emit(info, True)
            return 0
        _emit({"error": getattr(contextwin, "last_error", None)
               or "no measurable OpenCode session"}, True)
        return 1
    if not info:
        print("ctx: no measurable OpenCode session")
        if getattr(contextwin, "last_error", None):
            print(f"     why: {contextwin.last_error}")
        return 1
    print(f"session  : {info['session_id']}  ({info.get('title') or '-'})")
    print(f"resolved : {info.get('session_source') or '-'}")
    if info.get("pct") is None:
        print(f"context  : unknown ({info.get('note')})")
    else:
        print(f"context  : {info['pct']}%  {info['used_tokens']:,} / "
              f"{info['threshold_tokens']:,} tokens  ({info['remaining_tokens']:,} left)")
    print(f"ceiling  : {info['threshold_tokens']:,} tokens - {info['threshold_source']}")
    print(f"compacted: {info['compactions']} time(s) this session (automatic, not a wall)")
    print(f"measured : {info.get('measured_from') or '-'}")
    return 0


def cmd_reindex(args) -> int:
    from core import config, indexer

    root = config.project_root()
    stats = indexer.reindex(root, force=args.force)
    if args.json:
        _emit(stats, True)
        return 0
    print("Reindexed in %.1f ms \u00b7 %d chunks \u00b7 %d new \u00b7 %d updated \u00b7 "
          "%d unchanged \u00b7 %d removed \u00b7 %d rows total" % (
              stats["ms"], stats["chunks"], stats["inserted"], stats["updated"],
              stats["unchanged"], stats["removed"], stats["total"]))
    return 0


# ------------------------------------------------------------------------ search

def cmd_search(args) -> int:
    from core import config, db

    query = " ".join(args.query).strip()
    if not query:
        print("error: empty query", file=sys.stderr)
        return 2
    try:
        conn = db.init_db(config.project_root())
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    try:
        rows = db.search(conn, query, category=args.category, limit=args.limit)
    finally:
        conn.close()

    if args.json:
        _emit(rows, True)
        return 0
    if not rows:
        print(f'no matches for "{query}"' +
              (f" in category {args.category}" if args.category else "") +
              " \u00b7 try fewer words or `brain reindex`")
        return 0
    for i, row in enumerate(rows, 1):
        origin = f" \u00b7 {row['file_path']}" if row["file_path"] else ""
        score = f"  score={row['score']}" if row["score"] else ""
        print(f"{i}. [{row['category']}] {row['title']}{score}{origin}")
        print(f"   {_short(row['snippet'], 300)}")
    return 0


# ------------------------------------------------------------------------ log

def cmd_log(args) -> int:
    """Append (or print) lines of the per-project progression log."""
    from core import config, vault

    today = time.strftime("%Y-%m-%d", time.gmtime())
    text = " ".join(args.text).strip()

    if not text:                                   # read mode
        try:
            slug = vault.resolve_project(args.project)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        entries = vault.read_progress(slug, date=args.date, limit=args.limit)
        if args.json:
            _emit({"slug": slug, "entries": entries}, True)
            return 0
        if not entries:
            print(f"(no progression log for {slug} yet · write one with: "
                  f'brain log "what happened" --project {slug})')
            return 0
        for row in entries:
            print(f"{row['date']} {row['time']} · {_short(row['text'], 400)}")
        return 0

    try:
        result = vault.add_log(args.project, text, date=args.date, source=args.source)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        _emit(result, True)
    else:
        print(f"logged {result['slug']} {result['date']} {result['time']} · "
              f"{_display_path(result['path'])}")
    return 0


# -------------------------------------------------------------------- roadmap

def cmd_roadmap(args) -> int:
    """Status board per project: vault/roadmap/<slug>.md (TODO/DOING/DONE/BLOCKED)."""
    from core import config, vault

    if args.roadmap_cmd == "set":
        content = args.content
        if content == "-":
            content = sys.stdin.read()
        try:
            result = vault.write_roadmap(args.slug, content)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.json:
            _emit(result, True)
        else:
            counts = ", ".join(f"{k.lower()}={v}" for k, v in sorted(result["counts"].items()))
            print(f"roadmap {result['slug']} · {result['total']} item(s) · {counts} · "
                  f"{_display_path(result['path'])}")
        return 0

    slug = vault.slugify(args.slug)
    if not slug:
        print("error: empty project slug", file=sys.stderr)
        return 2
    board = vault.read_roadmap(slug)
    if args.json:
        _emit(board or {"slug": slug, "items": [], "counts": {}, "total": 0, "active": 0}, True)
        return 0
    if not board:
        print(f"no roadmap for {slug} \u00b7 write one with:")
        print(f'  brain roadmap set {slug} --content "-"')
        return 1
    print(f"ROADMAP {slug} \u00b7 {board['active']} active of {board['total']} "
          f"\u00b7 {board['file']}")
    order = ["DOING", "BLOCKED", "TODO", "DONE"]
    for status in order:
        rows = [i for i in board["items"] if i["status"] == status]
        if not rows:
            continue
        print(f"\n{status} ({len(rows)})")
        for item in rows:
            section = f" \u00b7 {item['section']}" if item["section"] else ""
            print(f"  {_short(item['text'], 300)}{section}")
    return 0


# -------------------------------------------------------------------- project

def cmd_project(args) -> int:
    """Bootstrap ritual: identity card + recent progress + roadmap + routed entries."""
    from core import config, db, vault

    slug = vault.slugify(args.slug)
    if not slug:
        print("error: empty project slug", file=sys.stderr)
        return 2

    root = config.project_root()
    tree = vault.get_project_tree(root)
    subprojects = tree["parents"].get(slug, [])
    parent_slug = tree["children"].get(slug)

    try:
        conn = db.init_db(root)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    try:
        cards = db.search(conn, slug, category="project", limit=3)
        rows = db.search(conn, slug, limit=args.limit + 15)
        for sp in subprojects:
            sp_rows = db.search(conn, sp, limit=args.limit)
            rows.extend(sp_rows)
    finally:
        conn.close()

    ptags = {f"p:{slug}", *(f"p:{sp}" for sp in subprojects)}
    seen: set[str] = set()
    routed: list[dict] = []
    unrouted = 0
    for row in rows:
        if row["category"] in ("project", "progress", "roadmap"):
            continue   # card / log / board are surfaced in their own sections
        key = row.get("file_path") or row["id"].rsplit(":", 1)[0]
        if key in seen:
            continue
        seen.add(key)
        tags = {t.strip() for t in (row.get("tags") or "").split(",") if t.strip()}
        if tags & ptags:
            routed.append(row)
        else:
            unrouted += 1
    routed = routed[:args.limit]

    progress = vault.read_progress(slug, limit=args.progress)
    if subprojects:
        for sp in subprojects:
            sp_prog = vault.read_progress(sp, limit=args.progress)
            for p in sp_prog:
                p_copy = dict(p)
                p_copy["text"] = f"[{sp}] {p_copy['text']}"
                progress.append(p_copy)
        progress = sorted(progress, key=lambda x: (x.get("date", ""), x.get("time", "")), reverse=True)[:args.progress]

    board = vault.read_roadmap(slug)

    if args.json:
        _emit({"slug": slug, "parent": parent_slug, "subprojects": subprojects,
               "card": cards, "progress": progress, "roadmap": board,
               "entries": routed, "unrouted": unrouted}, True)
        return 0

    header = f"PROJECT {slug} \u00b7 {len(routed)} routed entr(ies)"
    if parent_slug:
        p_title = tree["projects"].get(parent_slug, {}).get("title", parent_slug)
        header += f" (Parent: {parent_slug})"
    elif subprojects:
        header += f" (Parent of {len(subprojects)} sub-projects)"
    lines = [header]

    if cards:
        for card in cards:
            lines.append(f"\nCARD [{card['category']}] {card['title']}"
                         + (f"  {_display_path(card['file_path'])}" if card.get("file_path") else ""))
            lines.append(f"   {_short(card['snippet'], 300)}")
    else:
        lines.append("\n(no identity card yet \u2014 create one with:)")
        lines.append('  brain vault add --category project --title "Name" '
                     f'--project {slug} --content "-"')

    if subprojects:
        lines.append(f"\nSUBPROJECTS ({len(subprojects)}):")
        for sp in subprojects:
            sp_info = tree["projects"].get(sp, {})
            sp_title = sp_info.get("title", sp)
            sp_file = f"  ({_display_path(sp_info.get('file'))})" if sp_info.get("file") else ""
            lines.append(f"  \u2022 {sp}: {sp_title}{sp_file}")

    if progress:
        lines.append(f"\nPROGRESS (last {len(progress)}):")
        for row in progress:
            lines.append(f"{row['date']} {row['time']} \u00b7 {_short(row['text'], 300)}")

    if board:
        active = [i for i in board["items"] if i["status"] != "DONE"]
        lines.append(f"\nROADMAP {board['active']} active of {board['total']} "
                     f"\u00b7 {_display_path(board['file'])}")
        if active:
            for item in active[: max(args.limit, 10)]:
                section = f" \u00b7 {item['section']}" if item["section"] else ""
                lines.append(f"  [{item['status']}] {_short(item['text'], 260)}{section}")
        else:
            lines.append("  (every item is DONE \u2014 extend it with "
                         f'`brain roadmap set {slug} --content "-"`)')
    else:
        lines.append("\n(no roadmap \u2014 define one with "
                     f'`brain roadmap set {slug} --content "-"`)')

    if routed:
        lines.append("\nRouted entries:")
        for i, row in enumerate(routed, 1):
            origin = f"  {_display_path(row['file_path'])}" if row.get("file_path") else ""
            lines.append(f"{i}. [{row['category']}] {row['title']}{origin}")
            lines.append(f"   {_short(row['snippet'], 300)}")
    if unrouted:
        lines.append(f"\n{unrouted} more match(es) without the p:{slug} tag "
                     f"\u00b7 tag them with `brain vault add --project {slug}`")
    print("\n".join(lines))
    return 0


# ------------------------------------------------------------------------- vault

def cmd_vault(args) -> int:
    from core import config, db, vault

    if args.vault_cmd == "add":
        content = args.content
        if content == "-":
            content = sys.stdin.read()
        project = args.project or "auto"
        if project.strip().lower() == "auto":
            project = vault.active_project_slug()
        try:
            result = vault.add(args.category, args.title, args.tags, content, project=project,
                               parent=getattr(args, "parent", None),
                               subprojects=getattr(args, "subprojects", None))
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.json:
            _emit(result, True)
        else:
            print(f"added {result['id']} \u00b7 {result['chunks']} chunk(s) \u00b7 "
                  f"{_display_path(result['path'])}")
        return 0

    if args.vault_cmd == "list":
        items = vault.list_items(config.project_root(), category=args.category, limit=args.limit)
        if args.json:
            _emit(items, True)
            return 0
        if not items:
            print("vault is empty \u00b7 add knowledge with `brain vault add`")
            return 0
        for item in items:
            print(f"[{item['category']}] {item['title']}  ({item['id']})")
        return 0

    if args.vault_cmd == "show":
        item = vault.show(args.id)
        if not item:
            print(f"error: no item {args.id}", file=sys.stderr)
            return 1
        if args.json:
            _emit(item, True)
        else:
            print(f"[{item['category']}] {item['title']}")
            print(f"id: {item['id']} \u00b7 file: {item['file_path']} \u00b7 {item['updated_at']}")
            print(item["content"])
        return 0

    from core import db as _db  # noqa: F401  (keeps imports explicit)
    print("usage: brain vault {add|list|show}", file=sys.stderr)
    return 2


# -------------------------------------------------------------------- checkpoint

def cmd_checkpoint(args) -> int:
    from core import checkpoint

    if args.cp_cmd == "save":
        from core import contextwin

        # never invent a percentage: measure it, or say nothing
        pct = args.pct
        measured = None
        if pct is None:
            measured = contextwin.current(session_id=getattr(args, "session", None),
                                          directory=Path.cwd().name)
            pct = (measured or {}).get("pct")
        try:
            record = checkpoint.save(
                args.task_id,
                goal=args.goal,
                done=args.done or "",
                next_steps=args.next or "",
                files=args.files or "",
                project_dir=str(Path(args.project).expanduser().resolve()) if args.project else None,
                pct_context=pct,
            )
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.json:
            _emit(record, True)
        else:
            print(f"saved checkpoint {record['task_id']} \u00b7 goal: {_short(record['goal'], 70)}")
            line = contextwin.hint(measured)
            if args.pct is not None:
                print(f"context: {args.pct}% (explicit --pct)")
            elif line:
                print(line + " \u00b7 OpenCode compacts automatically: keep working, "
                             "checkpoint for drift not for limits")
            else:
                why = getattr(contextwin, "last_error", None) or "session not measurable"
                print(f"context: unknown ({why}; stored no percentage rather than a guess)")
        return 0

    if args.cp_cmd == "load":
        record = checkpoint.load(args.task_id)
        if not record:
            print(f"error: no checkpoint {args.task_id}", file=sys.stderr)
            return 1
        if args.json:
            _emit(record, True)
            return 0
        print(f"CHECKPOINT {record['task_id']}  ({record.get('updated_at', '?')})")
        if record.get("project_dir"):
            print(f"PROJECT: {record['project_dir']}")
        print(f"GOAL:  {record.get('goal', '')}")
        print(f"DONE:  {record.get('done') or '-'}")
        print(f"NEXT:  {record.get('next_steps') or '-'}")
        files = record.get("files") or []
        print("FILES: " + (", ".join(files) if files else "-"))
        if record.get("pct_context") is not None:
            print(f"CONTEXT: {record['pct_context']}%")
        return 0

    if args.cp_cmd == "list":
        rows = checkpoint.recent(limit=args.limit)
        if args.json:
            _emit(rows, True)
            return 0
        if not rows:
            print("no checkpoints yet")
            return 0
        for row in rows:
            print(f"{row['task_id']}  ({_age(row.get('updated_at', ''))})  "
                  f"{_short(row.get('goal', ''), 60)}")
        return 0

    print("usage: brain checkpoint {save|load|list}", file=sys.stderr)
    return 2


# --------------------------------------------------------------- org / pipeline

def _print_employee_table(employees) -> None:
    print(f"{'ID':<14}{'NAME':<13}{'ROLE':<32}{'STATUS':<16}{'PID':<8}TASK")
    for emp in employees:
        print(f"{emp['id']:<14}{(emp['name'] or '')[:12]:<13}{(emp['role'] or '')[:31]:<32}"
              f"{emp['status']:<16}{str(emp['active_pid'] or '-'):<8}{emp['current_task_id'] or '-'}")


def _print_dispatch(result) -> None:
    if result.get("status") == "QUEUED":
        print(f"queued {result['task_id']} · {result.get('reason') or 'governor blocked'}")
        print(f"hint: brain org dispatch {result['task_id']} --force   (or free RAM first)")
        return
    if result.get("status") == "ERROR":
        print(f"error: {result.get('reason')}")
        return
    print(f"{result['task_id']} -> {result.get('employee')} {result.get('status')} · "
          f"session {result.get('session_id') or 'pending'} · worker pid {result.get('worker_pid')}")


def cmd_org(args) -> int:
    from core import config, governor, org

    root = config.project_root()
    cmd = args.org_cmd

    if cmd == "list":
        employees = org.list_employees(root)
        if getattr(args, "json", False):
            _emit(employees, True)
        else:
            _print_employee_table(employees)
        return 0

    if cmd == "status":
        snap = org.snapshot(root)
        if getattr(args, "json", False):
            _emit(snap, True)
            return 0
        print(governor.format_line(snap["ram"]))
        counts: dict = {}
        for emp in snap["employees"]:
            counts[emp["status"]] = counts.get(emp["status"], 0) + 1
        summary = " · ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "no employees"
        print(f"Employees {len(snap['employees'])} · {summary}")
        gate = snap["governor"]
        print("Governor: heavy %s · light %s · %s" % (
            "ok" if gate["heavy"] else "blocked", "ok" if gate["light"] else "blocked",
            "SIGSTOP/SIGCONT available" if gate["signals"] else "signals unavailable"))
        if not snap["active_tasks"]:
            print("No active tasks.")
            return 0
        print(f"\n{'TASK':<16}{'EMPLOYEE':<14}{'STATUS':<16}{'P':<3}TITLE")
        for task in snap["active_tasks"]:
            print(f"{task['id']:<16}{task['assigned_to']:<14}{task['status']:<16}"
                  f"{task['priority']:<3}{_short(task['title'], 52)}")
        return 0

    if cmd == "hire":
        try:
            emp = org.hire(args.emp_id, args.name, args.role, department=args.department,
                           skills=args.skills, weight=args.weight, project=args.project, root=root)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"hired {emp['id']} · {emp['role']} · {emp['department']} · weight {emp['weight']}")
        return 0

    if cmd == "assign":
        brief = " ".join(args.brief).strip()
        try:
            result = org.assign(args.emp_id, brief, project=args.project, priority=args.priority,
                                title=args.title, dry_run=args.dry_run, force=args.force, root=root)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if getattr(args, "json", False):
            _emit(result, True)
        else:
            _print_dispatch(result)
        return 0

    if cmd == "dispatch":
        try:
            result = org.dispatch(args.task_id, root=root, force=args.force)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        _emit(result, True) if getattr(args, "json", False) else _print_dispatch(result)
        return 0

    if cmd == "review":
        try:
            result = org.review(args.task_id, args.verdict, args.notes or "", root=root,
                                force=args.force)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if getattr(args, "json", False):
            _emit(result, True)
            return 0
        nxt = result.get("next")
        if result["verdict"] == "approve":
            if nxt:
                print(f"approved {args.task_id} · next {nxt['task_id']} -> {nxt['employee']}"
                      f" ({nxt['status']})")
            else:
                print(f"approved {args.task_id} · pipeline complete")
        else:
            print(f"revision sent to {result.get('employee')} · {result['task_id']}"
                  f" ({result.get('status')})")
        return 0

    if cmd == "chat":
        try:
            return org.chat(args.emp_id, args.message, root=root)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    if cmd in ("pause", "resume", "kill"):
        func = {"pause": org.pause, "resume": org.resume, "kill": org.kill}[cmd]
        try:
            result = func(args.emp_id, root=root)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if result.get("ok"):
            print(f"{cmd} {result['employee']} · pid {result['pid']} · {result['message']}")
            return 0
        print(f"{cmd} {result['employee']} skipped · {result.get('reason') or result.get('message')}")
        return 1

    if cmd == "_worker":  # internal: spawned by dispatch
        return org.worker_main(args.task_id, root)

    print("usage: brain org {list|status|hire|assign|dispatch|review|chat|pause|resume|kill}",
          file=sys.stderr)
    return 2


def cmd_pipeline(args) -> int:
    from core import config, org

    root = config.project_root()

    if args.pipe_cmd == "create":
        try:
            result = org.pipeline_create(args.name, args.steps, project=args.project,
                                         priority=args.priority, dry_run=args.dry_run,
                                         force=args.force, root=root)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.json:
            _emit(result, True)
            return 0
        print(f"pipeline {result['pipeline_id']} \"{result['name']}\" · "
              f"{len(result['tasks'])} steps")
        _print_dispatch(result["first"])
        print(f"track: brain pipeline status {result['pipeline_id']}")
        return 0

    if args.pipe_cmd == "list":
        rows = org.pipeline_list(root)
        if args.json:
            _emit(rows, True)
            return 0
        if not rows:
            print("no pipelines yet · create one with brain pipeline create")
            return 0
        for pipe in rows:
            print(f"{pipe['id']}  [{pipe['status']}]  {pipe['approved']}/{pipe['steps']} "
                  f"approved  {pipe['name']}")
        return 0

    if args.pipe_cmd == "status":
        data = org.pipeline_status(args.pipeline_id, root)
        if not data:
            print("error: no pipeline found", file=sys.stderr)
            return 1
        if args.json:
            _emit(data, True)
            return 0
        pipe = data["pipeline"]
        print(f"PIPELINE {pipe['id']} \"{pipe['name']}\" [{pipe['status']}] · {pipe['project_dir']}")
        for step in data["steps"]:
            handoff = step.get("handoff") or {}
            extra = f" · hof {handoff.get('id')}" if handoff else ""
            print(f"{step['step_order']}. [{step['status']:<14}] {step['assigned_to']:<13} "
                  f"{_short(step['title'], 48)}{extra}")
            if handoff:
                print(f"   ↳ {_short(handoff.get('summary', ''), 140)}")
        return 0

    print("usage: brain pipeline {create|list|status}", file=sys.stderr)
    return 2


def _display_raw(path) -> str:
    """Like _display_path but keeps a symlink's own name (no resolve)."""
    p = Path(path).expanduser()
    home = Path.home()
    if p == home or home in p.parents:
        return "~/" + p.relative_to(home).as_posix()
    return str(p)


# ------------------------------------------------------------------- mcp / install / office

def cmd_office(args) -> int:
    """Launch the zero-dependency pixel office server."""
    from office_ui import server
    try:
        server.serve(port=args.port, open_browser=not args.no_open,
                     announce="json" if args.json else "text")
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_mcp(args) -> int:
    """Serve the MCP stdio protocol; spawned by OpenCode / other clients."""
    from core import mcp_stdio
    return mcp_stdio.serve()


def cmd_install(args) -> int:
    from core import install as install_mod
    try:
        data = install_mod.install(
            bin_dir=args.bin_dir, client=args.client, config_path=args.config,
            force=args.force, dry_run=args.dry_run,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        _emit(data, True)
        return 0

    prefix = "would " if args.dry_run else ""
    print(f"{prefix}link  {_display_raw(data['target'])} -> {_display_path(data['brain'])}"
          f"  ({data['link']})")
    if data["on_path"]:
        print(f"PATH   {_display_path(data['bin_dir'])} already on PATH")
    else:
        print(f'PATH   add this: export PATH="{data["bin_dir"]}:$PATH"')
    if data.get("config"):
        backup = f" · backup {_display_path(data['backup'])}" if data.get("backup") else ""
        print(f"MCP    {_display_path(data['config'])} · mcp.servers.brain "
              f"{data.get('config_action', '?')}{backup}")
        print("next   restart opencode, then: opencode mcp list")
    else:
        print("MCP    add this to your client config:")
        print(json.dumps(install_mod.manual_snippet(Path(data["brain"])), indent=2))
    return 0


# ----------------------------------------------------------------------- selftest

def cmd_selftest(args) -> int:
    import shutil
    import subprocess
    import tempfile

    brain = str(Path(__file__).resolve())
    tmp = Path(tempfile.mkdtemp(prefix="brain-selftest-"))
    env = dict(os.environ, BRAIN_ROOT=str(tmp))
    # hermetic: the selftest must never resolve a real OpenCode session
    for key in ("OPENCODE_SESSION_ID", "BRAIN_SESSION_ID", "BRAIN_OPENCODE_DB"):
        env.pop(key, None)
    results: list[tuple[str, bool, str]] = []

    def run(*argv, input_text=None, timeout=180):
        # the child prints UTF-8 (box-drawing symbols); never decode it with
        # the Windows locale codec (cp1252 raises on bytes like 0x81)
        return subprocess.run([sys.executable, brain, *argv], capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              env=env, input=input_text, timeout=timeout)

    def run_tool(name, *tool_argv, timeout=120):
        return subprocess.run([sys.executable, str(ROOT / "tools" / name), *tool_argv],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=env, timeout=timeout)

    def check(name, cond, detail=""):
        results.append((name, bool(cond), detail))
        print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f"  :: {detail}"))

    try:
        # 1. init on an empty root
        r = run("init")
        check("init runs on empty root", r.returncode == 0 and "BRAIN v" in r.stdout,
              (r.stderr or r.stdout)[-300:])
        check("init output stays compact (<1400 chars)", len(r.stdout) < 1400,
              f"{len(r.stdout)} chars")

        # 2. vault add writes markdown + indexes
        r = run("vault", "add", "--category", "failure", "--title", "FTS5 quoting bug",
                "--tags", "sqlite,fts5", "--content",
                "User text with double quotes broke MATCH. Sanitize tokens before search.")
        check("vault add", r.returncode == 0 and "vault/failures" in r.stdout.replace("\\", "/"),
              (r.stderr or r.stdout)[-300:])
        files = list((tmp / "vault" / "failures").glob("*.md"))
        check("vault add wrote markdown file", len(files) == 1, str(files))

        # 2b. project routing: identity card + p:<slug> tag + one-shot lookup
        r = run("vault", "add", "--category", "project", "--title", "Demo Site",
                "--project", "demo", "--content", "Identity card of the demo project.",
                "--json")
        try:
            card = json.loads(r.stdout)
        except ValueError:
            card = {}
        check("project card added", r.returncode == 0 and card.get("category") == "project",
              (r.stderr or r.stdout)[-300:])
        r = run("vault", "add", "--category", "reference", "--title", "Demo build note",
                "--project", "demo", "--content", "Build of the demo project needs node 22.",
                "--json")
        tagged = [f for f in (tmp / "vault" / "references").glob("*.md")
                  if "p:demo" in f.read_text(encoding="utf-8")]
        check("vault add routes entries to p:<slug>", r.returncode == 0 and len(tagged) == 1,
              (r.stderr or r.stdout)[-300:] or str(tagged))
        r = run("project", "demo", "--json")
        try:
            payload = json.loads(r.stdout)
        except ValueError:
            payload = {}
        check("brain project returns card + routed entries",
              payload.get("slug") == "demo"
              and any(c.get("category") == "project" for c in payload.get("card") or [])
              and any(e.get("category") == "reference" for e in payload.get("entries") or []),
              (r.stderr or r.stdout)[-300:])

        # 2b2. parent-child project hierarchy
        run("vault", "add", "--category", "project", "--title", "Parent Umbrella",
            "--project", "umbrella", "--subprojects", "child-app",
            "--content", "Parent umbrella system.", "--json")
        run("vault", "add", "--category", "project", "--title", "Child App",
            "--project", "child-app", "--parent", "umbrella",
            "--content", "Child app under umbrella.", "--json")
        run("vault", "add", "--category", "reference", "--title", "Child note",
            "--project", "child-app", "--content", "Note written for child.", "--json")
        r = run("project", "umbrella", "--json")
        try:
            p_payload = json.loads(r.stdout)
        except ValueError:
            p_payload = {}
        check("hierarchical project surfaces subprojects and child entries",
              p_payload.get("slug") == "umbrella"
              and "child-app" in (p_payload.get("subprojects") or [])
              and any(e.get("title") == "Child note" for e in p_payload.get("entries") or []),
              (r.stderr or r.stdout)[-300:])

        # 2c. progression log + roadmap (the bootstrap ritual of `brain project`)
        r = run("log", "Wired the project routing demo", "--project", "demo", "--json")
        try:
            log_row = json.loads(r.stdout)
        except ValueError:
            log_row = {}
        log_files = sorted((tmp / "vault" / "progress" / "demo").glob("*.md"))
        check("brain log appends to vault/progress/<slug>/<date>.md",
              r.returncode == 0 and bool(log_files) and log_row.get("slug") == "demo"
              and "Wired the project routing demo" in log_files[0].read_text(encoding="utf-8"),
              (r.stderr or r.stdout)[-300:] or str(log_files))

        r = run("roadmap", "set", "demo", "--content", "-", "--json",
                input_text="- [x] identity card\n- [ ] ship the log\n")
        try:
            board_set = json.loads(r.stdout)
        except ValueError:
            board_set = {}
        check("brain roadmap set writes the status board",
              r.returncode == 0 and board_set.get("total") == 2 and board_set.get("active") == 1,
              (r.stderr or r.stdout)[-300:])

        r = run("project", "demo", "--json")
        try:
            boot = json.loads(r.stdout)
        except ValueError:
            boot = {}
        check("brain project bootstraps card + progress + roadmap",
              bool(boot.get("progress"))
              and (boot.get("roadmap") or {}).get("active") == 1
              and any(c.get("category") == "project" for c in boot.get("card") or []),
              (r.stderr or r.stdout)[-300:])

        r = run("search", "routing demo", "--category", "progress", "--json")
        try:
            prog_hits = json.loads(r.stdout)
        except ValueError:
            prog_hits = []
        check("progress log is searchable (category=progress)",
              bool(prog_hits) and prog_hits[0]["category"] == "progress", r.stdout[-300:])

        # 3. reindex is incremental
        r = run("reindex", "--json")
        try:
            st = json.loads(r.stdout)
        except ValueError:
            st = {}
        check("reindex indexes vault", st.get("chunks", 0) >= 1, r.stdout[-300:])
        r2 = run("reindex", "--json")
        try:
            st2 = json.loads(r2.stdout)
        except ValueError:
            st2 = {}
        check("reindex is incremental", st2.get("inserted") == 0 and st2.get("unchanged", 0) >= 1,
              r2.stdout[-300:])

        # 4. search hits FTS5 with bm25
        r = run("search", "fts5", "--json")
        try:
            hits = json.loads(r.stdout)
        except ValueError:
            hits = []
        check("search finds indexed knowledge",
              bool(hits) and hits[0]["category"] == "failure"
              and "fts5" in (hits[0]["title"] + hits[0]["snippet"]).lower(),
              r.stdout[-300:])

        # 5. FTS rows stay in sync with base table
        sys.path.insert(0, str(ROOT))
        from core import db as _db
        conn = _db.init_db(tmp)
        try:
            base = conn.execute("SELECT COUNT(*) n FROM knowledge_items").fetchone()["n"]
            fts = conn.execute("SELECT COUNT(*) n FROM knowledge_fts").fetchone()["n"]
        finally:
            conn.close()
        check("FTS5 in sync with knowledge_items", base == fts and base >= 1, f"{base} vs {fts}")

        # 6. checkpoint roundtrip
        r = run("checkpoint", "save", "t_demo", "--goal", "ship phase 1",
                "--done", "db+indexer", "--next", "test cli", "--files", "core/db.py,brain.py")
        check("checkpoint save", r.returncode == 0, (r.stderr or r.stdout)[-300:])
        r = run("checkpoint", "load", "t_demo", "--json")
        try:
            cp = json.loads(r.stdout)
        except ValueError:
            cp = {}
        check("checkpoint load", cp.get("goal") == "ship phase 1" and len(cp.get("files", [])) == 2,
              r.stdout[-300:])

        r = run("search", "phase", "--category", "checkpoint", "--json")
        try:
            cp_hits = json.loads(r.stdout)
        except ValueError:
            cp_hits = []
        check("checkpoint is searchable in FTS",
              any(h.get("id") == "checkpoint:t_demo" for h in cp_hits), r.stdout[-300:])

        # 7. deletion prunes FTS
        files[0].unlink()
        r = run("reindex", "--json")
        r = run("search", "quoting", "--json")
        try:
            hits = json.loads(r.stdout)
        except ValueError:
            hits = [{}]
        check("deleting a file prunes FTS index", hits == [], r.stdout[-300:])

        # 8. concurrent writers (WAL + busy_timeout)
        procs = [subprocess.Popen(
            [sys.executable, brain, "checkpoint", "save", f"c{i}", "--goal", f"parallel {i}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, env=env,
        ) for i in range(4)]
        codes = [p.wait(timeout=120) for p in procs]
        r = run("checkpoint", "list", "--json")
        try:
            cps = json.loads(r.stdout)
        except ValueError:
            cps = []
        check("4 concurrent checkpoint writers", all(c == 0 for c in codes) and len(cps) >= 5,
              f"exit={codes} rows={len(cps)}")

        # 9. Phase 2: roster, pipeline handoff, review/revision, preemption
        import sqlite3

        db_file = str(tmp / "storage" / "brain_memory.db")

        def task_row(task_id):
            conn = sqlite3.connect(db_file)
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT status, attempts, session_id, prompt_payload FROM tasks WHERE id = ?",
                (task_id,)).fetchone()
            conn.close()
            return dict(row) if row else {}

        def wait_task(task_id, attempts=1, timeout=20):
            end = time.time() + timeout
            row = {}
            while time.time() < end:
                row = task_row(task_id)
                if row.get("status") == "WAITING_REVIEW" and row.get("attempts", 0) >= attempts:
                    return row
                time.sleep(0.1)
            return row

        r = run("org", "list", "--json")
        try:
            roster = json.loads(r.stdout)
        except ValueError:
            roster = []
        check("org roster seeded", len(roster) >= 7, r.stdout[-200:])

        r = run("pipeline", "create", "selftest_pipe", "--steps",
                "fs_coder_1:Write code -> sec_auditor:Audit -> mkt_publisher:Post",
                "--dry-run", "--json")
        try:
            pipe = json.loads(r.stdout)
        except ValueError:
            pipe = {}
        tasks = pipe.get("tasks", [])
        check("pipeline create (3 steps)", len(tasks) == 3
              and str(pipe.get("pipeline_id", "")).startswith("pipe_"), r.stdout[-300:])

        row = wait_task(tasks[0]) if tasks else {}
        check("step 1 dispatches and hands off", row.get("status") == "WAITING_REVIEW",
              str(row))

        run("org", "review", tasks[0], "--verdict", "approve", "--notes", "ok")
        row = wait_task(tasks[1]) if len(tasks) > 1 else {}
        check("approve advances to step 2", row.get("status") == "WAITING_REVIEW", str(row))
        p2 = row.get("prompt_payload", "")
        check("step 2 receives inbound handoff", "INBOUND HANDOFF" in p2, p2[:200])

        session_before = row.get("session_id")
        run("org", "review", tasks[1], "--verdict", "revise",
            "--notes", "fix the MATCH sanitizer")
        row = wait_task(tasks[1], attempts=2)
        check("revise keeps the same session",
              row.get("attempts") == 2 and row.get("session_id") == session_before,
              str(row))
        check("revision notes injected", "fix the MATCH sanitizer" in row.get("prompt_payload", ""),
              row.get("prompt_payload", "")[:200])

        run("org", "review", tasks[1], "--verdict", "approve", "--notes", "fixed")
        row = wait_task(tasks[2]) if len(tasks) > 2 else {}
        check("approve advances to step 3", row.get("status") == "WAITING_REVIEW", str(row))
        run("org", "review", tasks[2], "--verdict", "approve", "--notes", "posted")
        conn = sqlite3.connect(db_file)
        pipe_status = conn.execute("SELECT status FROM pipelines WHERE id = ?",
                                   (pipe.get("pipeline_id"),)).fetchone()
        conn.close()
        check("pipeline completes (DONE)", bool(pipe_status) and pipe_status[0] == "DONE",
              str(pipe_status))

        if os.name == "nt":
            check("SIGSTOP/SIGCONT preemption", True, "skipped on Windows")
        else:
            sleeper = subprocess.Popen(["sleep", "60"], start_new_session=True)
            conn = sqlite3.connect(db_file)
            conn.execute(
                "INSERT INTO tasks(id,title,assigned_to,project_dir,priority,status,created_at,"
                "updated_at) VALUES('t_low','low prio refactor','fs_coder_2','/tmp',4,'RUNNING',"
                "'2026-01-01T00:00:00Z','2026-01-01T00:00:00Z')")
            conn.execute("UPDATE employees SET status='WORKING', active_pid=?,"
                         " current_task_id='t_low' WHERE id='fs_coder_2'", (sleeper.pid,))
            conn.commit()
            conn.close()

            run("org", "pause", "fs_coder_2")
            time.sleep(0.2)
            state = subprocess.run(["ps", "-o", "state=", "-p", str(sleeper.pid)],
                                   capture_output=True, text=True).stdout.strip()
            check("SIGSTOP freezes worker", "T" in state, state)

            run("org", "resume", "fs_coder_2")
            time.sleep(0.2)
            state = subprocess.run(["ps", "-o", "state=", "-p", str(sleeper.pid)],
                                   capture_output=True, text=True).stdout.strip()
            check("SIGCONT resumes worker", "T" not in state, state)

            (tmp / "config.json").write_text(json.dumps(
                {"governor": {"ram_warn_pct": 0, "ram_critical_pct": 0}}))
            r = run("org", "assign", "fs_coder_1", "urgent hotfix", "--priority", "1",
                    "--title", "urgent")
            conn = sqlite3.connect(db_file)
            paused = conn.execute("SELECT status FROM employees WHERE id='fs_coder_2'").fetchone()
            conn.close()
            check("URGENT preempts lower priority and queues",
                  "queued" in (r.stdout + r.stderr).lower() and bool(paused)
                  and paused[0] == "PAUSED_RAM",
                  (r.stdout + r.stderr)[-200:] + f" status={paused}")

            sleeper.terminate()
            conn = sqlite3.connect(db_file)
            conn.execute("UPDATE employees SET status='IDLE', active_pid=NULL,"
                         " current_task_id=NULL WHERE id='fs_coder_2'")
            conn.execute("DELETE FROM tasks WHERE id='t_low'")
            conn.commit()
            conn.close()

        # 10. Phase 3: base tools (no network, no browser launch)
        tools_dir = ROOT / "tools"
        r = run_tool("cdp_manager.py", "status", "--port", "19222", "--json", timeout=60)
        try:
            cdp = json.loads(r.stdout)
        except ValueError:
            cdp = {}
        check("cdp status works without a browser",
              r.returncode == 0 and cdp.get("running") is False,
              (r.stdout + r.stderr)[-200:])

        page = tmp / "page.html"
        page.write_text(
            "<html><head><title>FTS5 Tuning</title></head><body>"
            "<nav>menu</nav><h1>FTS5 Tuning</h1>"
            "<p>Use WAL and busy_timeout.</p><script>alert(1)</script></body></html>",
            encoding="utf-8")
        r = run_tool("deep_research.py", "extract", "--file", str(page), "--json")
        try:
            extracted = json.loads(r.stdout)
        except ValueError:
            extracted = {}
        markdown = extracted.get("markdown") or ""
        check("deep_research extracts clean markdown",
              "FTS5 Tuning" in markdown and "alert(1)" not in markdown
              and "menu" not in markdown, markdown[:200])

        fixture = tmp / "fixture_repo"
        (fixture / "pkg").mkdir(parents=True)
        (fixture / "README.md").write_text("# Fixture\n\nTiny greeter for selftest.\n",
                                           encoding="utf-8")
        (fixture / "LICENSE").write_text(
            "MIT License\n\nPermission is hereby granted, free of charge.\n", encoding="utf-8")
        (fixture / "requirements.txt").write_text("requests\n", encoding="utf-8")
        (fixture / "pkg" / "main.py").write_text(
            "import sys\n\n\ndef greet(name):\n    return f'hello {name}'\n\n\n"
            "if __name__ == '__main__':\n"
            "    print(greet(sys.argv[1] if len(sys.argv) > 1 else 'world'))\n",
            encoding="utf-8")
        r = run_tool("repo_to_tool.py", "--path", str(fixture), "--name", "selftest_tool", "--json")
        wrapper = tmp / "tools" / "selftest_tool.py"
        check("repo_to_tool generates wrapper + skill",
              r.returncode == 0 and wrapper.is_file()
              and (tmp / "skills" / "selftest_tool" / "SKILL.md").is_file(),
              (r.stdout + r.stderr)[-300:])
        r = subprocess.run([sys.executable, str(wrapper), "--self-test"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", env=env, timeout=60)
        check("generated wrapper self-test", r.returncode == 0 and "OK" in r.stdout,
              (r.stdout + r.stderr)[-200:])
        r = run("search", "selftest_tool", "--category", "tool", "--json")
        try:
            tool_hits = json.loads(r.stdout)
        except ValueError:
            tool_hits = []
        check("generated tool is searchable",
              bool(tool_hits) and tool_hits[0]["id"] == "tool:selftest_tool",
              r.stdout[-200:])
        try:
            registry = json.loads((ROOT / "tools" / "registry.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            registry = {}
        names = {tool.get("name") for tool in registry.get("tools", [])}
        check("base tools registered",
              {"cdp_manager", "deep_research", "repo_to_tool"} <= names, str(sorted(names)))

        # 11. Phase 4: MCP stdio server
        import queue
        import threading

        proc = subprocess.Popen([sys.executable, brain, "mcp"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace", env=env)

        # read stdout on a worker thread: select.select() only accepts sockets
        # on Windows (WinError 10093), so a pipe cannot be polled there
        lines: queue.Queue = queue.Queue()

        def _pump():
            for line in proc.stdout:
                lines.put(line)
            lines.put(None)

        threading.Thread(target=_pump, daemon=True).start()

        def rpc(payload, timeout=30):
            proc.stdin.write(json.dumps(payload) + "\n")
            proc.stdin.flush()
            try:
                line = lines.get(timeout=timeout)
            except queue.Empty:
                raise TimeoutError("no response from MCP server")
            if line is None:
                raise RuntimeError("MCP server closed stdout: " + proc.stderr.read()[-300:])
            return json.loads(line)

        try:
            init = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                        "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                                   "clientInfo": {"name": "selftest", "version": "0"}}})
            check("mcp initialize handshake",
                  init.get("result", {}).get("serverInfo", {}).get("name") == "brain",
                  json.dumps(init)[:200])
            proc.stdin.write(json.dumps({"jsonrpc": "2.0",
                                         "method": "notifications/initialized"}) + "\n")
            proc.stdin.flush()

            listing = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            tool_names = [tool["name"] for tool in listing.get("result", {}).get("tools", [])]
            check("mcp exposes memory + org tools",
                  {"brain_search", "brain_vault_add", "brain_org_status",
                   "brain_checkpoint_save", "brain_ctx"} <= set(tool_names), str(len(tool_names)))

            call = rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                        "params": {"name": "brain_search",
                                   "arguments": {"query": "repo_to_tool", "limit": 3}}})
            text = call.get("result", {}).get("content", [{}])[0].get("text", "")
            try:
                mcp_hits = json.loads(text)
            except ValueError:
                mcp_hits = []
            check("mcp search returns FTS hits",
                  bool(mcp_hits) and "id" in mcp_hits[0]
                  and call["result"].get("isError") is False, text[:200])

            call = rpc({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                        "params": {"name": "brain_vault_add", "arguments": {
                            "category": "decision", "title": "MCP stdio works",
                            "tags": "mcp,stdio",
                            "content": "Verified by brain selftest."}}})
            result = call.get("result", {})
            added = json.loads(result["content"][0]["text"]) if not result.get("isError") else {}
            check("mcp writes vault and indexes",
                  bool(added.get("path")) and Path(added["path"]).is_file(),
                  result.get("content", [{}])[0].get("text", "")[:200])

            call = rpc({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                        "params": {"name": "brain_init", "arguments": {}}})
            payload = json.loads(call["result"]["content"][0]["text"])
            check("mcp init reports workspace",
                  payload.get("tools", 0) >= 1 and payload.get("skills", 0) >= 1
                  and bool(payload.get("root")), str(payload)[:200])

            call = rpc({"jsonrpc": "2.0", "id": 6, "method": "tools/call",
                        "params": {"name": "nope", "arguments": {}}})
            check("mcp rejects unknown tool", call["result"].get("isError") is True,
                  call["result"]["content"][0]["text"][:120])

            err = rpc({"jsonrpc": "2.0", "id": 7, "method": "nope/method"})
            check("mcp rejects unknown method",
                  err.get("error", {}).get("code") == -32601, json.dumps(err)[:160])
        except Exception as exc:  # noqa: BLE001 - a server bug must not hide later checks
            check("mcp server session completes", False,
                  f"{type(exc).__name__}: {exc}")
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()

        # 11b. measured context window: ctx must read a real DB, never invent a number
        fake_db = tmp / "opencode_fake.db"
        fconn = sqlite3.connect(fake_db)
        fconn.executescript(
            "CREATE TABLE session_v2 (id text PRIMARY KEY, title text, directory text,"
            " time_updated integer);"
            "CREATE TABLE session_message (id text PRIMARY KEY, session_id text, type text,"
            " seq integer, time_created integer, time_updated integer, data text);"
        )
        import time as _time
        here = str(Path.cwd())
        fconn.execute("INSERT INTO session_v2 VALUES('ses_fake','fixture',?,?)",
                      (here, int(_time.time() * 1000),))
        # 102,000-token prompt (cache_read + input) then a compaction -> learned ceiling 102,000
        fconn.execute(
            "INSERT INTO session_message VALUES('m1','ses_fake','assistant',1,0,0,?)",
            (json.dumps({"tokens": {"input": 2000, "cache": {"read": 100000}}}),))
        fconn.execute(
            "INSERT INTO session_message VALUES('m2','ses_fake','compaction',2,0,0,?)",
            (json.dumps({"reason": "auto"}),))
        fconn.commit()
        fconn.close()

        env["BRAIN_OPENCODE_DB"] = str(fake_db)
        try:
            r = run("ctx", "--dir", Path.cwd().name, "--json")
            try:
                ctx_info = json.loads(r.stdout)
            except ValueError:
                ctx_info = {}
            check("ctx measures real tokens instead of guessing",
                  ctx_info.get("used_tokens") == 102000 and ctx_info.get("pct") == 100,
                  r.stdout[-200:])
            check("ctx learns the ceiling from real compactions (not the constant)",
                  ctx_info.get("threshold_tokens") == 102000
                  and "observed" in str(ctx_info.get("threshold_source")),
                  str(ctx_info))

            # OPENCODE_SESSION_ID is the exact answer: it must win over "newest in dir"
            env["OPENCODE_SESSION_ID"] = "ses_fake"
            r = run("ctx", "--json")
            try:
                via_env = json.loads(r.stdout)
            except ValueError:
                via_env = {}
            check("ctx trusts OPENCODE_SESSION_ID from the harness",
                  via_env.get("session_id") == "ses_fake"
                  and "OPENCODE_SESSION_ID" in str(via_env.get("session_source")),
                  r.stdout[-200:])

            # a stale session hint must fall back, not report a wrong/theoretical number
            env["OPENCODE_SESSION_ID"] = "ses_gone_forever"
            r = run("ctx", "--dir", Path.cwd().name, "--json")
            try:
                stale = json.loads(r.stdout)
            except ValueError:
                stale = {}
            check("ctx falls back when the session hint is stale",
                  stale.get("session_id") == "ses_fake"
                  and "stale" in str(stale.get("session_source")), r.stdout[-200:])
            env.pop("OPENCODE_SESSION_ID", None)

            # checkpoint save must store the MEASURED number (100% here), not a guess
            r = run("checkpoint", "save", "ctx_probe", "--goal", "g", "--json")
            try:
                cprec = json.loads(r.stdout)
            except ValueError:
                cprec = {}
            check("checkpoint save stores the measured pct",
                  cprec.get("pct_context") == 100, str(cprec.get("pct_context")))

            # a session with no completed turn must report unknown, never a number
            fconn = sqlite3.connect(fake_db)
            fconn.execute("DELETE FROM session_message")
            fconn.execute("INSERT INTO session_v2 VALUES('ses_bare','bare',?,?)",
                          (here, int(_time.time() * 1000) + 1000,))
            fconn.commit()
            fconn.close()
            r = run("ctx", "--dir", Path.cwd().name, "--json")
            try:
                bare = json.loads(r.stdout)
            except ValueError:
                bare = {}
            check("ctx says unknown (no percentage) when there is nothing to measure",
                  bare.get("pct") is None
                  and "no completed assistant turn" in str(bare.get("note")),
                  r.stdout[-200:])
            r = run("checkpoint", "save", "ctx_probe2", "--goal", "g", "--json")
            try:
                cprec2 = json.loads(r.stdout)
            except ValueError:
                cprec2 = {}
            check("checkpoint save stores null rather than a guess when unmeasurable",
                  cprec2.get("pct_context") is None, str(cprec2.get("pct_context")))
        finally:
            env.pop("BRAIN_OPENCODE_DB", None)
            env.pop("OPENCODE_SESSION_ID", None)

        # 12. Phase 4: install (symlink + OpenCode MCP config)
        fake_bin = tmp / "bin"
        fake_cfg = tmp / "client" / "opencode.json"
        r = run("install", "--bin-dir", str(fake_bin), "--client", "opencode",
                "--config", str(fake_cfg), "--json")
        try:
            installed = json.loads(r.stdout)
        except ValueError:
            installed = {}
        link = fake_bin / "brain"
        cmd_shim = fake_bin / "brain.cmd"
        # POSIX: a symlink; Windows without Developer Mode: brain + brain.cmd shims
        linked = ((link.is_symlink() and link.exists())
                  or (os.name == "nt" and link.is_file() and cmd_shim.is_file()
                      and "brain.py" in link.read_text(encoding="utf-8", errors="ignore")))
        check("install puts brain onto PATH",
              r.returncode == 0 and linked,
              (r.stdout + r.stderr)[-300:])

        try:
            cfg = json.loads(fake_cfg.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cfg = {}
        entry = ((cfg.get("mcp") or {}).get("servers") or {}).get("brain") or {}
        check("install wires opencode MCP",
              entry.get("type") == "local"
              and entry.get("command", [])[-1:] == ["mcp"]
              and "brain.py" in (entry.get("command") or [""])[-2],
              json.dumps(entry)[:240])

        # on Windows CreateProcess cannot exec an extensionless shebang script
        # (WinError 193), so launch the brain.cmd shim through cmd.exe
        launcher = (["cmd", "/c", str(cmd_shim)] if os.name == "nt" else [str(link)])
        r = subprocess.run([*launcher, "init"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=env, timeout=60)
        check("installed brain runs from PATH",
              r.returncode == 0 and "BRAIN v" in r.stdout,
              (r.stdout + r.stderr)[-300:])

        r = run("install", "--bin-dir", str(fake_bin), "--client", "opencode",
                "--config", str(fake_cfg), "--json")
        try:
            again = json.loads(r.stdout)
        except ValueError:
            again = {}
        check("install is idempotent",
              again.get("link") == "unchanged" and again.get("config_action") == "unchanged",
              r.stdout[-300:])

        # 13. Phase 5: pixel office server + SSE endpoint
        import urllib.request

        office_proc = subprocess.Popen(
            [sys.executable, brain, "office", "--port", "0", "--no-open", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", errors="replace", env=env,
        )
        try:
            line = office_proc.stdout.readline()
            info = json.loads(line) if line else {}
            port = info.get("port")
            check("office server starts and announces port", bool(port) and port > 1024,
                  line[:200])

            # HTTP GET /
            req = urllib.request.Request(f"http://127.0.0.1:{port}/")
            with urllib.request.urlopen(req, timeout=5) as res:
                body = res.read().decode("utf-8")
                check("office serves index.html",
                      res.status == 200 and "BRAIN OFFICE" in body and "<canvas" in body,
                      f"status={res.status} len={len(body)}")

            # HTTP GET /api/state
            req = urllib.request.Request(f"http://127.0.0.1:{port}/api/state")
            with urllib.request.urlopen(req, timeout=5) as res:
                data = json.loads(res.read().decode("utf-8"))
                check("office /api/state returns roster and governor",
                      len(data.get("employees", [])) >= 7 and "ram" in data,
                      f"employees={len(data.get('employees', []))}")

            # Static sprite delivery
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/assets/sprites/lead_pm/front-right.png"
            )
            with urllib.request.urlopen(req, timeout=5) as res:
                img_data = res.read()
                check("office serves character sprites",
                      res.status == 200 and len(img_data) > 1000,
                      f"status={res.status} bytes={len(img_data)}")
        finally:
            office_proc.terminate()
            try:
                office_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                office_proc.kill()

        # 14. startup latency (wall clock, includes interpreter)
        times = []
        for _ in range(3):
            start = time.perf_counter()
            run("init")
            times.append((time.perf_counter() - start) * 1000)
        best = round(min(times), 1)
        check("init startup < 400ms (wall, cold interpreter)", best < 400, f"{best}ms")

        # 10. bare search is safe (no FTS syntax crash)
        r = run("search", 'C++ "quoted" --weird')
        check("hostile query does not crash", r.returncode == 0, (r.stderr or "")[-200:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\nRESULT: {passed}/{len(results)} passed \u00b7 best init startup {best:.0f}ms")
    return 0 if passed == len(results) else 1


# -------------------------------------------------------------------------- main

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="brain",
        description="brain — hierarchical multi-agent workspace (SQLite FTS5, zero deps).",
    )
    parser.add_argument("--version", action="version", version=f"brain {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="compact context bootstrap (~300 tokens)")
    p.add_argument("--project-dir", default=None, help="remember the active project directory")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("ctx", help="measured context-window usage of the OpenCode session")
    p.add_argument("--session", default=None, help="ses_... id (default: newest in --dir)")
    p.add_argument("--dir", default=None, help="directory whose newest session to read")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ctx)

    p = sub.add_parser("reindex", help="scan skills/, vault/, tools/registry.json -> FTS5")
    p.add_argument("--force", action="store_true", help="reindex even when content is unchanged")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_reindex)

    p = sub.add_parser("search", help="ranked FTS5 search (bm25)")
    p.add_argument("query", nargs="+")
    p.add_argument("--category", default=None,
                   choices=["skill", "tool", "failure", "reference", "decision", "academic",
                          "project", "progress", "roadmap", "checkpoint", "handoff"])
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("vault", help="curated knowledge: failure / reference / decision /"
                                     " academic / project")
    vsub = p.add_subparsers(dest="vault_cmd", required=True)
    va = vsub.add_parser("add", help="write markdown + index into FTS5")
    va.add_argument("--category", required=True,
                    choices=["failure", "reference", "decision", "academic", "project"])
    va.add_argument("--title", required=True)
    va.add_argument("--tags", default="")
    va.add_argument("--project", default="auto",
                    help="project slug for routing tag p:<slug>; default: active project "
                         "from `brain init --project-dir`; pass 'none' to skip")
    va.add_argument("--parent", default=None,
                    help="parent project slug if this entry/card belongs to an umbrella project")
    va.add_argument("--subprojects", default=None,
                    help="comma-separated list of child subproject slugs (for parent project cards)")
    va.add_argument("--content", required=True, help="markdown body, or - to read stdin")
    va.add_argument("--json", action="store_true")
    vl = vsub.add_parser("list", help="list vault entries")
    vl.add_argument("--category", default=None,
                    choices=["failure", "reference", "decision", "academic", "project"])
    vl.add_argument("--limit", type=int, default=20)
    vl.add_argument("--json", action="store_true")
    vs = vsub.add_parser("show", help="print one entry in full")
    vs.add_argument("id")
    vs.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_vault)

    p = sub.add_parser("log", help="append one line to the project progression log "
                               "(or print it when no text is given)")
    p.add_argument("text", nargs="*", help="what happened; omit to read the log")
    p.add_argument("--project", default="auto",
                   help="project slug; default: active project from `brain init --project-dir`")
    p.add_argument("--date", default=None, help="YYYY-MM-DD (default: today, UTC)")
    p.add_argument("--source", default="brain log", help="provenance marker kept in the line")
    p.add_argument("--limit", type=int, default=10, help="entries printed in read mode")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_log)

    p = sub.add_parser("roadmap", help="per-project status board "
                                       "(TODO / DOING / DONE / BLOCKED)")
    rsub = p.add_subparsers(dest="roadmap_cmd", required=True)
    rs = rsub.add_parser("show", help="print the status board")
    rs.add_argument("slug")
    rs.add_argument("--json", action="store_true")
    rs = rsub.add_parser("set", help="overwrite the board from markdown")
    rs.add_argument("slug")
    rs.add_argument("--content", required=True, help="markdown body, or - to read stdin")
    rs.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_roadmap)

    p = sub.add_parser("project", help="bootstrap ritual: card + recent progress + "
                                       "roadmap + everything routed to the slug")
    p.add_argument("slug", help="project slug, e.g. jineomuk")
    p.add_argument("--limit", type=int, default=5,
                   help="routed entries / active roadmap items shown")
    p.add_argument("--progress", type=int, default=5, help="recent log lines shown")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_project)

    p = sub.add_parser("checkpoint", help="save/load anti-drift task state")
    csub = p.add_subparsers(dest="cp_cmd", required=True)
    cs = csub.add_parser("save")
    cs.add_argument("task_id")
    cs.add_argument("--goal", required=True)
    cs.add_argument("--done", default="")
    cs.add_argument("--next", default="")
    cs.add_argument("--files", default="")
    cs.add_argument("--project", default=None)
    cs.add_argument("--pct", type=int, default=None,
                    help="context percentage; omit to MEASURE it from the OpenCode session "
                         "(never guess: OpenCode auto-compacts, so a full window is not a wall)")
    cs.add_argument("--session", default=None,
                    help="ses_.. whose context to measure when --pct is omitted "
                         "(default: this session via OPENCODE_SESSION_ID)")
    cs.add_argument("--json", action="store_true")
    cl = csub.add_parser("load")
    cl.add_argument("task_id")
    cl.add_argument("--json", action="store_true")
    cn = csub.add_parser("list")
    cn.add_argument("--limit", type=int, default=10)
    cn.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_checkpoint)

    p = sub.add_parser("org", help="multi-agent roster, stateful dispatch, review, chat")
    osub = p.add_subparsers(dest="org_cmd", required=True)

    ol = osub.add_parser("list", help="roster with live status")
    ol.add_argument("--json", action="store_true")

    ost = osub.add_parser("status", help="RAM, governor verdict, active tasks")
    ost.add_argument("--json", action="store_true")

    oh = osub.add_parser("hire", help="add a specialist employee")
    oh.add_argument("emp_id")
    oh.add_argument("--name", default="")
    oh.add_argument("--role", default="Specialist")
    oh.add_argument("--department", default="engineering")
    oh.add_argument("--skills", default="", help="comma separated skill folder names")
    oh.add_argument("--weight", choices=["light", "heavy"], default="heavy")
    oh.add_argument("--project", default=None)

    oa = osub.add_parser("assign", help="create a task and dispatch a stateful worker")
    oa.add_argument("emp_id")
    oa.add_argument("brief", nargs="+")
    oa.add_argument("--project", default=None)
    oa.add_argument("--priority", type=int, choices=[1, 2, 3, 4, 5], default=3)
    oa.add_argument("--title", default=None)
    oa.add_argument("--dry-run", action="store_true", help="simulate the turn (no harness, no RAM)")
    oa.add_argument("--force", action="store_true", help="bypass the governor gate")
    oa.add_argument("--json", action="store_true")

    od = osub.add_parser("dispatch", help="(re)start a queued task")
    od.add_argument("task_id")
    od.add_argument("--force", action="store_true")
    od.add_argument("--json", action="store_true")

    orv = osub.add_parser("review", help="approve or send revision notes to the same session")
    orv.add_argument("task_id")
    orv.add_argument("--verdict", required=True, choices=["approve", "revise"])
    orv.add_argument("--notes", default="")
    orv.add_argument("--force", action="store_true", help="bypass governor gate when re-dispatching")
    orv.add_argument("--json", action="store_true")

    oc = osub.add_parser("chat", help="interactive chat with an employee's live session")
    oc.add_argument("emp_id")
    oc.add_argument("--message", default=None, help="single turn instead of interactive")

    for control in ("pause", "resume", "kill"):
        op = osub.add_parser(control)
        op.add_argument("emp_id")

    ow = osub.add_parser("_worker", help=argparse.SUPPRESS)
    ow.add_argument("task_id")
    p.set_defaults(func=cmd_org)

    p = sub.add_parser("pipeline", help="sequential Coding -> QA -> Media -> Publish handoff")
    psub = p.add_subparsers(dest="pipe_cmd", required=True)
    pc = psub.add_parser("create", help='brain pipeline create "name" --steps "emp:task -> emp:task"')
    pc.add_argument("name")
    pc.add_argument("--steps", required=True)
    pc.add_argument("--project", default=None)
    pc.add_argument("--priority", type=int, choices=[1, 2, 3, 4, 5], default=3)
    pc.add_argument("--dry-run", action="store_true")
    pc.add_argument("--force", action="store_true")
    pc.add_argument("--json", action="store_true")
    pl = psub.add_parser("list")
    pl.add_argument("--json", action="store_true")
    pst = psub.add_parser("status")
    pst.add_argument("pipeline_id", nargs="?", default=None)
    pst.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_pipeline)

    p = sub.add_parser("mcp", help="run the MCP stdio server (spawned by OpenCode)")
    p.set_defaults(func=cmd_mcp)

    p = sub.add_parser("office", help="launch the zero-dependency pixel office UI")
    p.add_argument("--port", type=int, default=None,
                   help="port to bind (default: config ui.port or next free)")
    p.add_argument("--no-open", action="store_true", help="do not auto-open browser")
    p.add_argument("--json", action="store_true", help="emit server url as json")
    p.set_defaults(func=cmd_office)

    p = sub.add_parser("install", help="symlink brain onto PATH and wire OpenCode MCP")
    p.add_argument("--bin-dir", default=None, help="default: ~/.local/bin")
    p.add_argument("--client", choices=["opencode", "none"], default="opencode",
                   help="wire the MCP server into this client (default: opencode)")
    p.add_argument("--config", default=None,
                   help="explicit opencode.json path (default: XDG config dir)")
    p.add_argument("--force", action="store_true", help="replace existing link / MCP entry")
    p.add_argument("--dry-run", action="store_true", help="print the plan, write nothing")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_install)

    p = sub.add_parser("selftest", help="run zero-dependency integration tests")
    p.set_defaults(func=cmd_selftest)
    return parser


def _force_utf8_stdio() -> None:
    """Windows consoles default to cp1252; our output is full of box-drawing
    and math symbols (⟦, ↳, ·) that crash it. Re-bind to UTF-8, never failing
    the CLI because a glyph is unencodable."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass


def main(argv=None) -> int:
    _force_utf8_stdio()
    args = build_parser().parse_args(argv)
    code = args.func(args)
    if os.environ.get("BRAIN_TIMING"):
        print(f"[brain] {int((time.perf_counter() - T0) * 1000)}ms", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
