---
title: CLI crashes UnicodeEncodeError on Windows console (cp1252)
category: failure
tags: windows, encoding, utf8, cp1252, failure
created_at: 2026-11-19T11:18:16Z
source: brain vault add
---

Symptom: `brain search`, `brain project`, and any output containing âŸ¦ â†³ Â· âŸ¶ dies with `UnicodeEncodeError: 'charmap' codec can't encode character '\u27e6'` from `encodings/cp1252.py`, and several selftest checks failed with empty detail because stdout was empty. Cause: Windows stdout defaults to the locale codec (cp1252) when not a TTY; our output is full of box-drawing/math glyphs. Fix: `brain.py::_force_utf8_stdio()` calls `stream.reconfigure(encoding='utf-8', errors='replace')` on stdout/stderr at the top of `main()`. Same class of bug in subprocess capture: pass `text=True, encoding='utf-8', errors='replace'` â€” decoding UTF-8 child output as cp1252 raises on bytes like 0x81. Detect: any `charmap ... \u27e6` traceback from a brain command.
