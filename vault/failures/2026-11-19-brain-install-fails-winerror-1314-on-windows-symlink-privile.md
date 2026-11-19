---
title: brain install fails WinError 1314 on Windows (symlink privilege)
category: failure
tags: windows, install, symlink, shim, failure
created_at: 2026-11-19T11:18:16Z
source: brain vault add
---

Symptom: `python brain.py install` raises `OSError: [WinError 1314] A required privilege is not held by the client` at `os.symlink(brain_py, target)`; MCP config was already written, so only the PATH link fails. Cause: creating symlinks on Windows needs Developer Mode or admin. Fix: `core/install.py` catches OSError (nt only) and writes two shims instead â€” `brain.cmd` for cmd/PowerShell and an extensionless `#!/bin/sh` script for Git Bash; `_launches()` matches the shim text (both backslash and forward-slash forms of the path) so re-runs report `link: unchanged`. Detect: `brain install --json` shows `link: shim` + `symlink_error` instead of a traceback. Note: CreateProcess cannot exec the extensionless shim (WinError 193) â€” launch it as `cmd /c brain.cmd`.
