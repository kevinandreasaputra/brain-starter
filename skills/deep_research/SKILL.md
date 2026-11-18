---
title: Deep Research
tags: research, search, markdown, vault, bing, duckduckgo
---

# Deep Research

Search the web, extract readable text, and store only what is reusable.
No API keys, no browser required for the text path.

## Commands
```bash
python3 tools/deep_research.py search "sqlite fts5 bm25" --limit 5
python3 tools/deep_research.py fetch https://example.com --out page.md
python3 tools/deep_research.py extract --file saved.html
python3 tools/deep_research.py research "celeron n4020 sqlite tuning" --limit 3 --save
```

- `search` uses Bing first, DuckDuckGo as fallback (`--engine auto|bing|ddg`).
- `fetch` strips nav/scripts/styles and caps output (`--max-chars`).
- `extract` converts a local HTML file; use it when the network is blocked.
- `research --save` writes `vault/references/<date>-research-*.md` and indexes it, so
  `brain search "<topic>" --category reference` finds it later.

## Rules
1. Keep the source URL and retrieval date in every note.
2. Treat fetched text as raw material, not verified fact.
3. Summarise before saving when the page is long; the vault is for decisions,
   not for mirroring the web.
4. Rate limit: `research` already sleeps ~0.7s between pages. Do not loop searches.
5. If every engine fails, fall back to `fetch` on a URL you already trust, then
   `extract`; report the failure instead of inventing an answer.

## Anti-patterns
- Saving raw HTML to the vault.
- Running `research` inside a loop with no dedupe.
- Trusting snippets as ground truth.
