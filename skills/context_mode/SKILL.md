---
title: context_mode
tags: typescript, generated, repo, @clack/prompts, @mixmark-io/domino, @modelcontextprotocol/sdk, better-sqlite3, picocolors
---

# context_mode

Every MCP tool call dumps raw data into your context window. A Playwright snapshot costs 56 KB. Twenty GitHub issues cost 59 KB. One access log — 45 KB. After 30 minutes, 40% of your context is gone. And when the agent compacts the conversa

- Source: https://github.com/mksglu/context-mode
- License: Elastic License 2.0 (ELv2) (unclassified)
- Language: TypeScript
- Entry: `cli.bundle.mjs`
- Vendored: `tools/vendor/context_mode/`
- Wrapper: `tools/context_mode.py`
- Dependencies: @clack/prompts, @mixmark-io/domino, @modelcontextprotocol/sdk, better-sqlite3, picocolors, turndown, turndown-plugin-gfm, zod

## When to use
Use when a task needs the upstream capability described above and the vendored
snapshot is acceptable (no auto-updates, no upstream support).

## Commands
```bash
python3 tools/context_mode.py info            # what this is
python3 tools/context_mode.py analyze         # machine-readable metadata
python3 tools/context_mode.py run -- --help   # passthrough to the entrypoint
python3 tools/context_mode.py --self-test
```

## Rules
1. Read the vendored code before running it on real input; the wrapper only
   shells out to `cli.bundle.mjs` with the arguments you pass.
2. Do not edit inside `tools/vendor/context_mode/` — regeneration overwrites it.
3. Respect the upstream license (Elastic License 2.0 (ELv2) (unclassified)); keep this note attached.
4. Network/GPU/credential requirements are the upstream's, not brain's.

## Regenerate
```bash
python3 tools/repo_to_tool.py --repo https://github.com/mksglu/context-mode --name context_mode --force
```
