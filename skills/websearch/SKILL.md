---
title: websearch
tags: python, generated, repo, mcp, ddgs, readability-lxml, httpx, anyio
---

# websearch

A **free, uncapped web search** for MCP-capable agents (Claude Code, ZCode, and

- Source: https://github.com/ChHsiching/agent-web-search
- License: GPL-3.0
- Language: Python
- Entry: `scripts/smoke_test.py`
- Vendored: `tools/vendor/websearch/`
- Wrapper: `tools/websearch.py`
- Dependencies: mcp, ddgs, readability-lxml, httpx, anyio

## When to use
Use when a task needs the upstream capability described above and the vendored
snapshot is acceptable (no auto-updates, no upstream support).

## Commands
```bash
python3 tools/websearch.py info            # what this is
python3 tools/websearch.py analyze         # machine-readable metadata
python3 tools/websearch.py run -- --help   # passthrough to the entrypoint
python3 tools/websearch.py --self-test
```

## Rules
1. Read the vendored code before running it on real input; the wrapper only
   shells out to `scripts/smoke_test.py` with the arguments you pass.
2. Do not edit inside `tools/vendor/websearch/` — regeneration overwrites it.
3. Respect the upstream license (GPL-3.0); keep this note attached.
4. Network/GPU/credential requirements are the upstream's, not brain's.

## Regenerate
```bash
python3 tools/repo_to_tool.py --repo https://github.com/ChHsiching/agent-web-search --name websearch --force
```
