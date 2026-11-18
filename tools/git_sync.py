#!/usr/bin/env python3
"""git_sync - secret-scan lalu commit rutin untuk workspace brain (stdlib only).

Usage:
    python3 tools/git_sync.py                 # scan + stage + commit (pesan otomatis)
    python3 tools/git_sync.py --dry-run       # lihat rencana saja, tidak menulis
    python3 tools/git_sync.py -m "pesan"      # pesan commit manual
    python3 tools/git_sync.py --push          # commit lalu push origin (butuh kredensial)
    python3 tools/git_sync.py --allow-secret  # paksa commit file yang tersandung pola rahasia

Aturan:
  * Hanya file yang muncul di `git status` (yang sudah ter-ignore seperti
    storage/journal, *.db, browser-profile tidak pernah tersentuh - kalau suatu
    saat muncul, itu BUG di .gitignore: perbaiki .gitignore dulu).
  * Pola rahasia (sk-, AIza, ghp_, private key, Bearer ey, ...) -> file itu
    DIKELUARKAN dari stage dan dilaporkan; commit tetap jalan untuk sisanya.
  * Tidak ada kredensial remote -> lokal saja; --push bersifat opt-in.
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SECRET_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("OpenAI/Anthropic sk-key", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}")),
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}")),
    ("Slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private key block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("bearer jwt", re.compile(r"\bBearer\s+eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")),
    ("jwt mungil (Supabase dsb)", re.compile(r"\beyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9\.[A-Za-z0-9_\-]{20,}")),
    ("password/secret assignment",
     re.compile(r"(?i)\b(?:password|passwd|secret|api_?key)\s*[:=]\s*[\"'][^\"'\s]{8,}[\"']")),
]

TEXT_SUFFIXES = {".md", ".py", ".json", ".jsonc", ".js", ".ts", ".html", ".css", ".sh",
                 ".go", ".yml", ".yaml", ".toml", ".txt", ".env", ".ini", ".cfg"}
MAX_SCAN_BYTES = 2 * 1024 * 1024


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=check)


def changed_paths() -> list[str]:
    out = git("status", "--porcelain").stdout
    paths: list[str] = []
    for line in out.splitlines():
        entry = line[3:].strip()
        if not entry:
            continue
        if " -> " in entry:                      # rename: "old -> new"
            entry = entry.split(" -> ", 1)[1]
        entry = entry.strip().strip('"')
        if entry:
            paths.append(entry)
    return paths


def scan(paths: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
    """-> (cleared, [(path, alasannya)])  Hanya file teks yang discan."""
    cleared, hits = [], []
    for rel in paths:
        p = ROOT / rel
        if not p.is_file():
            continue                              # path dihapus / direktori: biarkan git yang urus
        if p.suffix not in TEXT_SUFFIXES or p.stat().st_size > MAX_SCAN_BYTES:
            cleared.append(rel)
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        hit = next((label for label, pat in SECRET_PATTERNS if pat.search(text)), None)
        (hits.append((rel, hit)) if hit else cleared.append(rel))
    return cleared, hits


def build_message(paths: list[str]) -> str:
    day = dt.date.today().isoformat()
    buckets: Counter[str] = Counter()
    for rel in paths:
        head = rel.split("/", 1)[0]
        if head == "vault" and rel.count("/") > 1:
            buckets[f"vault/{rel.split('/')[1]}"] += 1
        elif head in {"skills", "tools", "core", "ai-router", "office_ui"}:
            buckets[head] += 1
        elif rel == "brain.py":
            buckets["core"] += 1
        elif "/" not in rel:
            buckets["root"] += 1
        else:
            buckets[head] += 1
    detail = ", ".join(f"{v} {k}" for k, v in buckets.most_common(6))
    return f"sync {day}: {detail}" if detail else f"sync {day}"


def main() -> int:
    ap = argparse.ArgumentParser(description="secret-scan + commit rutin brain workspace")
    ap.add_argument("-m", "--message")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--allow-secret", action="store_true")
    args = ap.parse_args()

    if subprocess.run(["git", "rev-parse", "--git-dir"], cwd=ROOT, capture_output=True).returncode != 0:
        print("bukan git repository:", ROOT, file=sys.stderr)
        return 1

    paths = changed_paths()
    if not paths:
        print("clean - tidak ada yang berubah.")
        return 0

    cleared, hits = scan(paths)
    blocked = {p for p, _ in hits} if not args.allow_secret else set()

    print(f"{len(paths)} path berubah | {len(cleared)} lolos scan | {len(hits)} indikasi rahasia")
    for rel, why in hits:
        tag = "DIPAKSA (--allow-secret)" if rel in blocked and args.allow_secret else "DIBLOKIR"
        print(f"  [{tag}] {rel}: {why}")

    if hits and not args.allow_secret:
        print("  -> file di atas TIDAK ikut commit (pakai --allow-secret bila pola false-positive).")

    stage = paths if args.allow_secret else [p for p in paths if p not in blocked]
    if not stage:
        print("semua path terblokir; perbaiki file dulu atau pakai --allow-secret bila pola false-positive.")
        return 2

    msg = args.message or build_message(stage)
    if args.dry_run:
        print(f"\n[dry-run] git add -A -- {' '.join(stage[:8])}{' ...' if len(stage) > 8 else ''}")
        print(f"[dry-run] pesan: {msg}")
        return 2 if hits else 0

    git("add", "-A", "--", *stage)
    if git("diff", "--cached", "--quiet", check=False).returncode == 0:
        print("tidak ada perbedaan ter-stage (semuanya ter-ignore?).")
        return 0

    r = git("commit", "-m", msg, check=False)
    if r.returncode != 0:
        print((r.stdout or "") + (r.stderr or ""), file=sys.stderr)
        return r.returncode
    last = (r.stdout or "").strip().splitlines()
    print(last[-1] if last else f"committed: {msg}")

    if args.push:
        p = git("push", "origin", "HEAD", check=False)
        if p.returncode != 0:
            print("push GAGAL (remote private/tanpa kredensial?). Commit lokal tetap aman:", file=sys.stderr)
            print((p.stderr or p.stdout or "").strip()[:400], file=sys.stderr)
        else:
            print("pushed to origin.")
    return 0


if __name__ == "__main__":
    sys.exit(main())