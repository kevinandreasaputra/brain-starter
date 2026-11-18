---
title: Repo to Tool
tags: github, extraction, tooling, wrapper, skill
---

# Repo to Tool

Convert a GitHub repo or local folder into a small, governed tool in `tools/`.
The goal is *capability*, not vendoring a whole project.

## Pipeline
```bash
python3 tools/repo_to_tool.py --repo https://github.com/owner/project --name my_tool
python3 tools/repo_to_tool.py --path ./vendored/project --name my_tool --dry-run
```
The script: download a zip or shallow-clone -> detect language, entrypoints,
dependencies and license -> vendor a snapshot into `tools/vendor/<name>/` ->
generate `tools/<name>.py` (info / analyze / run passthrough) -> write
`skills/<name>/SKILL.md` -> register in `tools/registry.json` -> `brain reindex`.

## Selection rules
- Prefer a pure function with no network/GPU requirement.
- Reject repos with heavy native builds unless the binary already exists locally.
- Keep the wrapper <= 150 lines; it shells out or imports the vendored code only.
- Record the upstream URL + commit SHA inside the generated file header.

## Always do after generation
```bash
python3 tools/my_tool.py --help
python3 tools/my_tool.py --self-test      # when the wrapper supports it
brain search "my_tool" --category tool
```

## Anti-patterns
- Copying an entire framework to use one helper.
- Ignoring the LICENSE (record it in the SKILL.md; no license = no vendoring).
- Auto-running the generated tool with untrusted input before reviewing the wrapper.
- Skipping `brain reindex` so nobody can find the new tool.
