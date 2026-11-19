---
title: select.select on pipes raises WinError 10093 on Windows
category: failure
tags: windows, select, mcp, stdio, failure
created_at: 2026-11-19T11:18:16Z
source: brain vault add
---

Symptom: the selftest MCP check failed with `OSError: [WinError 10093] Either the application has not called WSAStartup`. Cause: `select.select()` accepts sockets only on Windows, so polling a subprocess pipe for MCP stdio responses is not portable. Fix: in `cmd_selftest`, pump `proc.stdout` on a worker thread into a `queue.Queue` and `lines.get(timeout=...)` instead of `select`. Detect: WinError 10093 anywhere near select/pipe code â€” replace with a reader thread (works on POSIX too).
