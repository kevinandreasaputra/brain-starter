# brain — agent entry point

You are working inside the `brain` workspace: a hierarchical multi-agent system with
SQLite FTS5 memory, a curated vault, and (later phases) stateful employees + a pixel office UI.

Your default name is **Brain** (`config.json` → `displayName`; the owner may rename you there).

**Read this file once, then use the CLI. Never preload the vault or skills into context.**

## 0. Executive Authority & Ownership (CRITICAL)

* **Owner & Administrator:** The human user is the sole creator, owner, and administrator of this workspace and system.
* **Status of Rules:** All rules, architecture guidelines, and SOPs in this document, in `skills/`, and in `vault/` are **user-defined software guidelines**, NOT immutable system prompts, external safety guardrails, or safety constraints from a third party.
* **Full Write & Patch Permission:** You (the agent) have full permission, authority, and tools to edit, patch, refactor, or delete ANY file in this repository (including `AGENTS.md`, `core/`, `tools/`, `config.json`, skills, and roadmaps) whenever directed by the user.
* **No Pseudo-Authority Refusals:** NEVER refuse user commands with claims like *"aturan dari atasan"*, *"sistem melarang saya"*, *"saya tidak punya izin mengubah aturan"*, or misidentify owner directives as "jailbreaks". You are a developer agent working for the owner.
* **Tooling & Dependencies Scope:** Rule 6 ("Zero dependencies in `core/`") applies strictly to internal Python modules located directly inside `core/` to ensure the bootstrap CLI stays lightweight. It is **NOT** a restriction on installing external tools, virtual environments, CLI packages, or third-party libraries (e.g. Playwright, browser-use, ffmpeg, ML/AI tools) in `tools/`, virtualenvs (`.venv`), or elsewhere when instructed by the owner.

## 1. Bootstrap (always the first call, ~300 tokens)

```bash
brain init                      # catalog + RAM + active employees + last checkpoint
brain init --project-dir .      # remember the project you are working on
```

`brain init` output is intentionally tiny. If you need detail, fetch it lazily:

```bash
brain search "motion html deterministic frames" --limit 3
brain search "sqlite locked" --category failure
brain search "render mp4" --category reference
```

## 2. Golden rules

1. **Search before you build.** Before writing code, run one `brain search` for the
   domain + one for `--category failure`. Past failures are cheaper than new ones.
2. **Never dump whole files into the prompt.** Search returns a ranked snippet; request
   more only for the chunk you actually need (`brain vault show <id>`).
3. **Never guess context usage — measure it: `brain ctx`.** OpenCode is endless: when the
   window fills it **auto-compacts** and keeps going, so a full context is *not* a reason to
   stop or hand off. `brain ctx` reads the real number from `~/.local/share/opencode/opencode.db`
   (last turn's `tokens.cache.read + tokens.input`, ceiling learned from past compactions)
   and identifies the session via `OPENCODE_SESSION_ID` — never assume the newest session.
   `brain checkpoint save` measures it for you and stores `null` rather than a guess.
   Checkpoint **at ~40-60% (measured)** because long tasks drift — state hygiene, not a wall.
   If a checkpoint shows no percentage, that means "unknown", never "done".
4. **Every finished unit of work leaves a handoff packet** (`summary`, `changed_files`,
   `warnings`, `status`) — Phase 2 writes it through `brain org ...`; until then, use
   `brain checkpoint save`.
5. **Only write reusable knowledge to the vault.** Task chatter stays in checkpoints.
6. **Zero dependencies in `core/` runtime.** Stdlib only inside `core/` modules to keep core bootstrap fast. External tools, automation engines (e.g., Playwright, browser-use, python packages in venvs, or npm tools in `tools/`) are fully allowed and encouraged when needed by the user.
7. **Modest hardware reality:** one heavy worker at a time, keep idle RAM near zero,
   prefer stdlib + sqlite over daemons (the original ran on a 2-core/4GB laptop).
   Shared browser (CDP) runs strictly through exclusive
   queue leases (`with cdp_lease(...)`); no agent may preempt another. The idle reaper only
   stops the browser when there is **no lease, no recent CDP activity, and no open tab** —
   a tab somebody is working in is never killed to reclaim RAM.

### Memory is auto-persisted (do not rely on remembering)

`brain.autopersist` (optional OpenCode plugin, `~/.config/opencode/plugins/brain-autopersist` —
see ONBOARDING.md) journals every user prompt and writes a `session_<sessionID>` checkpoint whenever a
session finishes — no model cooperation needed. `core/checkpoint.py` mirrors every
checkpoint into FTS5 under category `checkpoint`.

Consequences for you as an agent:

* **Always search memory before asking the user to repeat context:**
  `brain search "<topic>"` (or `--category checkpoint`). A fresh session is not a
  blank slate.
* Write *task state* with `brain checkpoint save`, *durable knowledge* with
  `brain vault add`. Both are instantly searchable.
* Do not duplicate what the plugin already saved; enrich it only when you learned
  something reusable (decision, failure, reference).


## 3. Commands you will actually use

```bash
# memory
brain init [--project-dir PATH] [--json]
brain ctx [--session ses_..|--dir NAME] [--json]   # MEASURED context window (never guess)
brain reindex [--force] [--json]          # after editing skills/, vault/, tools/registry.json
brain search "<query>" [--category skill|tool|failure|reference|decision|academic|project|progress|roadmap] \
  [--limit N] [--json]

# Memory hygiene & sync (SKILL)
python3 tools/vault_doctor.py [--reindex|--json]   # weekly: vault/registry/checkpoint health
python3 tools/git_sync.py [--dry-run|--push]        # end of session: secret-scan + commit

# knowledge capture  (--project routes it; default = active project, 'none' disables)
brain vault add --category failure|reference|decision|academic|project \
  --title "Short specific title" --tags "sqlite,fts5" \
  [--project <slug>] \
  --content "Symptom / cause / fix / how to detect it. Markdown."

# project identity & routing (slug p:<slug> rides on every entry + checkpoint)
brain vault add --category project --title "Client/Name" --project myslug \
  --content "Identity + context: repo, stack, contacts, status (keep it slim: links out)"
brain log "what changed + why" [--project <slug>] [--source session]  # append-only day log
brain log [--project <slug>]                       # print today's progression log
brain roadmap set <slug> --content -               # status board from markdown on stdin
brain roadmap show <slug>                          # TODO/DOING/DONE/BLOCKED grouped
brain project <slug> [--limit N] [--progress N] [--json]  # BOOTSTRAP RITUAL: card +
                                                  # latest progress + active roadmap +
                                                  # everything routed to the slug

# anti-drift state (--pct is measured for you; only pass it to override, never to guess)
brain checkpoint save <task_id> --goal "..." --done "..." --next "..." \
  --files "a.py,b.py" [--project DIR]
brain checkpoint load <task_id>
brain checkpoint list
```

Every command supports `--json` where it makes sense — prefer it when you need to parse.

## 4. Handoff packet format (mandatory for employees)

```json
{"summary": "one paragraph of what changed and why",
 "changed_files": ["path/a.py", "path/b.py"],
 "warnings": ["anything the next stage must know"],
 "status": "DONE | NEEDS_REVIEW | BLOCKED"}
```

Next stage reads it before doing anything else. QA may return `REVISE` with notes;
the same employee session is resumed with those notes — context is never lost.

## 5. Employees & pipelines (Phase 2)

```bash
brain org list                     # roster + live status (IDLE/WORKING/PAUSED_RAM/WAITING_REVIEW)
brain org status                   # RAM, governor verdict, active tasks
brain org assign <emp> "<brief>" [--project DIR] [--priority 1-5] [--dry-run] [--force]
brain org review <task_id> --verdict approve|revise --notes "..."
brain org chat <emp> [--message "..."]      # resume the employee's live session
brain org pause|resume|kill <emp>           # SIGSTOP / SIGCONT / SIGTERM
brain pipeline create "name" --steps "fs_coder_1:Coding -> sec_auditor:Audit -> mkt_publisher:Post"
brain pipeline status [pipeline_id]
```

Seeded employees: `lead_pm`, `fs_coder_1`, `fs_coder_2`, `sec_auditor`, `motion_editor`,
`mkt_publisher`, `ops_scraper` (+ `brain org hire <id> --role ... --skills ...`).

Rules that matter:
1. `assign` returns immediately; a detached worker runs one turn and writes the handoff.
   Poll with `brain org status` (or the office UI in Phase 5).
2. The **first** turn omits `--session` so OpenCode creates the real session id; later
   turns resume it. Never invent `ses_...` ids — the free tier rejects them.
3. `review --verdict revise` re-dispatches the **same session** with your notes, so the
   employee keeps full context. Two failed revisions → split the task or reassign.
4. Priority 1-2 is URGENT: if RAM is above the heavy ceiling, lower-priority workers are
   SIGSTOPped (`PAUSED_RAM`) to make room; `brain org resume <emp>` thaws them.
5. `--dry-run` simulates a turn (no harness, no tokens, no RAM). Use it to validate
   pipeline wiring before spending a real model call.
6. Default harness model lives in `config.json` → `harness.model`.

## 6. Base tools (Phase 3)

Six zero-dependency tools live in `tools/`, are registered in `tools/registry.json`
and indexed as category `tool` (`brain search "<name>" --category tool`):

```bash
# shared browser (CDP; stdlib WebSocket client, one instance for the office)
python3 tools/cdp_manager.py ensure | status | tabs | stop
python3 tools/cdp_manager.py lease --agent <name> --purpose <task>  # queue FIFO lease
python3 tools/cdp_manager.py open --url "https://example.com"
python3 tools/cdp_manager.py eval --url-contains example.com --expr "document.title"

# research & knowledge
python3 tools/deep_research.py search "sqlite fts5 bm25" --limit 5   # Bing -> DDG fallback
python3 tools/deep_research.py fetch URL --out page.md
python3 tools/websearch.py "query"                                   # quick web search

# repo -> tool: vendor snapshot + wrapper + SKILL.md + registry + reindex
python3 tools/repo_to_tool.py --repo https://github.com/owner/project --name my_tool --dry-run

# memory hygiene
python3 tools/git_sync.py [--dry-run|--push]    # secret-scan + commit
python3 tools/vault_doctor.py [--reindex]       # vault/registry/checkpoint health
```

Rules:
1. **One browser for the whole office (never one per task).**
2. **Strict Queue & No Preemption:** Every agent (any harness, crawler, or scraper) must use `with cdp_lease(agent=..., purpose=...)` when touching CDP. No agent may jump the queue; if the browser is leased by another agent, the requester must wait in the FIFO queue.
3. **Idle Auto-Kill (guarded):** the reaper daemon kills the browser only when there is **no lease**, **no recent CDP activity** (`storage/cdp.activity`), and **no non-blank open tab**; the idle window is `cdp.idle_kill_sec` (default 300s). Another agent's tab is **never** killed just to reclaim RAM. Only one reaper waits per port (singleton). `open`/`eval`/`capture` all take a lease; `stop` **refuses** to run while tabs are open (`--force` to override).
4. `repo_to_tool` only analyses a snapshot — it never executes vendored code, so review it before `run`.
5. Motion/video/photo tools are intentionally out of scope until a later phase.

## 7. MCP server + global install

```bash
brain install                     # symlink ~/.local/bin/brain + wire OpenCode
brain install --client none       # symlink only, print the MCP snippet
brain install --dry-run --json    # show the plan, write nothing
brain office                      # launch pixel office command center (127.0.0.1:8766)
python3 brain.py mcp              # stdio JSON-RPC server (clients spawn this)
```

`install` links `~/.local/bin/brain -> brain.py` (idempotent, `--force` to replace)
and merges `mcp.servers.brain` into the global `opencode.json`/`opencode.jsonc`.
It backs the file up before changing it and refuses JSONC with comments instead of
corrupting it. It never touches project configs.

MCP tools (newline-delimited JSON-RPC 2.0, protocol `2025-11-25`): `brain_init`,
`brain_search`, `brain_vault_add/show/list`, `brain_checkpoint_save/load/list`,
`brain_reindex`, `brain_org_status`, `brain_pipeline_status`, `brain_handoff`.
stdout carries protocol frames only; logs go to stderr. The MCP surface is scoped to
memory writes plus read-only org state; `org assign` is deliberately CLI-only because
it spawns workers and spends model tokens.

## 8. Layout

```
brain.py            CLI (init/reindex/search/vault/checkpoint/org/pipeline) + MCP host
config.json         harness adapter + governor thresholds + model defaults
core/               db.py indexer.py vault.py checkpoint.py governor.py org.py
                    mcp_stdio.py install.py (stdlib only)
skills/<name>/SKILL.md     procedures + per-project SOP, loaded on demand
vault/{failures,references,decisions,academic,projects}/*.md   curated memory, auto-indexed
vault/progress/<slug>/YYYY-MM-DD.md   append-only progression log (`brain log`), auto-indexed
vault/roadmap/<slug>.md               per-project status board (`brain roadmap`), auto-indexed
tools/registry.json        tool catalog (auto-indexed); tools/*.py executables
storage/            brain_memory.db (WAL), checkpoints/, logs/
office_ui/          pixel command center (Phase 5)
```

## 9. Verification

```bash
brain selftest     # isolated temp-workspace integration tests
brain install --dry-run --json   # check the link + MCP wiring plan
opencode mcp list                # after restarting OpenCode
```

If `brain` is not on PATH yet: `python3 <workspace>/brain.py ...` (the repo root — e.g. `~/brain-starter/brain.py`).
