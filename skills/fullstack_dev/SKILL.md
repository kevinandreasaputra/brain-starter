---
title: Full-Stack Developer
tags: python, sqlite, html, api, testing
---

# Full-Stack Developer

## Before touching code
```bash
brain search "<feature keywords>" --limit 3
brain search "<feature keywords>" --category failure
brain checkpoint load <task_id>       # if resuming
```
State the acceptance test in one sentence before writing anything.

## Build
- Smallest diff that satisfies the acceptance test; no drive-by refactors.
- Python: stdlib first. If a dependency is unavoidable, write it in the handoff warnings.
- SQLite: short transactions, WAL, parameterised SQL, no ORM.
- HTML/JS: one file is a feature, not a smell, for this project.
- UI: real states for empty / loading / error. No dead buttons.

## Verify (paste the command, not a promise)
```bash
python3 -m py_compile <files>
python3 <entrypoint> --help
<the actual acceptance test>
```

## Handoff packet
```json
{"summary": "...", "changed_files": ["..."], "warnings": ["migration needed"], "status": "DONE"}
```
`status` is `NEEDS_REVIEW` when you touched security-sensitive paths, otherwise `DONE`.

## Anti-patterns
- Claiming success without running the command.
- Adding a framework to solve a 40-line problem.
- Silent exception swallowing; log with context instead.
- Editing files outside the brief without listing them in `changed_files`.
