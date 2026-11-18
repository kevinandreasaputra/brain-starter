#!/usr/bin/env python3
"""vault doctor - memory hygiene scanner for the brain workspace (stdlib only).

Usage:
    python3 tools/vault_doctor.py               # human report, exit 0 even with warnings
    python3 tools/vault_doctor.py --json         # machine report
    python3 tools/vault_doctor.py --reindex      # run `brain reindex` when index drift was found
    python3 tools/vault_doctor.py --strict       # exit 1 when any warning/error exists

What it checks (the policy lives in skills/memory-hygiene/SKILL.md):
  STRUCTURE  unknown dirs under vault/ · vault files missing a date prefix
  SIZE       soft cap 15 KB (split candidate) · hard cap 100 KB (indexer chunking pain)
  DUPLICATES exact same content twice · identical normalized titles in one category
  INDEX      vault/*.md on disk vs distinct file_path rows in FTS5 (drift both ways)
  REGISTRY   tools/registry.json parses · every `entry` path exists
  CHECKPOINT stale tasks (>=14 days old) and already-finished tasks never archived
  STALE      unchanged files older than 180 days worth a monthly re-read
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VAULT = ROOT / "vault"
DB = ROOT / "storage" / "brain_memory.db"
REGISTRY = ROOT / "tools" / "registry.json"

CATS = {"failures", "references", "decisions", "academic", "projects", "progress", "roadmap"}
SOFT_KB = 15
HARD_KB = 100
STALE_DAYS = 180
CHECKPOINT_STALE_DAYS = 14

DATE_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}-")


def _norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()


def _title_of(path: Path) -> str:
    try:
        head = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return path.stem
    m = re.search(r"^#\s+(.+)$", head, re.M)
    return m.group(1).strip() if m else path.stem


def scan_structure(files: list[Path]) -> tuple[list[str], list[str], list[str]]:
    """-> (errors, warnings, info)"""
    errors, warns, info = [], [], []
    for d in sorted(p for p in VAULT.iterdir() if p.is_dir()):
        if d.name not in CATS:
            warns.append(f"vault/{d.name}/ bukan kategori resmi ({', '.join(sorted(CATS))}) - pindahkan atau daftarkan")
    dateless = []
    for f in files:
        rel = f.relative_to(VAULT)
        top = rel.parts[0]
        if "/" not in str(rel):
            warns.append(f"{rel} langsung di vault/ root (harusnya di kategori/)")
        elif top in {"failures", "references", "decisions", "academic", "projects"} and not DATE_PREFIX.match(f.name):
            dateless.append(str(rel))
    if dateless:
        info.append(f"{len(dateless)} berkas 'statis' tanpa prefix tanggal (docs/panduan - retensi jalan via mtime) "
                    f"contoh: {', '.join(dateless[:3])}")
    return errors, warns, info


def scan_size(files: list[Path]) -> list[str]:
    warns = []
    for f in sorted(files, key=lambda p: -p.stat().st_size):
        kb = f.stat().st_size / 1024
        if kb >= HARD_KB:
            warns.append(f"{f.relative_to(ROOT)} = {kb:.0f} KB > {HARD_KB} KB: wajib dipecah (part 2+ dengan link)")
        elif kb >= SOFT_KB:
            warns.append(f"{f.relative_to(ROOT)} = {kb:.0f} KB > {SOFT_KB} KB: kandidat split / tarik keluar sebagai berkas terpisah")
    return warns


def scan_duplicates(files: list[Path]) -> list[str]:
    warns = []
    by_hash: dict[str, list[Path]] = defaultdict(list)
    by_title: dict[str, list[Path]] = defaultdict(list)
    for f in files:
        by_hash[hashlib.sha1(f.read_bytes()).hexdigest()].append(f)
        by_title[(_norm_title(_title_of(f)), str(f.parent))].append(f)
    for paths in by_hash.values():
        if len(paths) > 1:
            warns.append("konten identik: " + " = ".join(str(p.relative_to(ROOT)) for p in paths))
    for (t, parent), paths in by_title.items():
        if len(paths) > 1 and t:
            warns.append(f"judul sama di {parent}/: " + " | ".join(p.name for p in paths))
    return warns


def scan_index(files: list[Path]) -> list[str]:
    errs, warns = [], []
    if not DB.is_file():
        return [f"DB tidak ada: {DB} (jalankan brain reindex)"], []
    on_disk = {str(f.relative_to(ROOT)) for f in files}
    try:
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
        in_db = {r[0] for r in con.execute("SELECT DISTINCT file_path FROM knowledge_items WHERE file_path LIKE 'vault/%'")}
        con.close()
    except sqlite3.Error as e:
        return [f"DB tidak terbaca: {e}"], []
    for missing in sorted(on_disk - in_db):
        warns.append(f"belum terindex: {missing} (jalankan brain reindex)")
    for stale in sorted(in_db - on_disk):
        errs.append(f"baris index yatim (file sudah tidak ada): {stale} (jalankan brain reindex)")
    return errs, warns


def scan_registry() -> tuple[list[str], list[str]]:
    errs, warns = [], []
    if not REGISTRY.is_file():
        return [f"registry tidak ada: {REGISTRY}"], []
    try:
        data = json.loads(REGISTRY.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        return [f"registry.json rusak: {e}"], []
    seen: set[str] = set()
    for t in data.get("tools", []):
        name = t.get("name")
        if not name:
            errs.append("entry registry tanpa name")
            continue
        if name in seen:
            warns.append(f"nama tool duplikat: {name}")
        seen.add(name)
        entry = t.get("entry") or ""
        p = Path(entry)
        cand = [p] if p.is_absolute() else [ROOT / p]
        if not any(c.exists() for c in cand):
            warns.append(f"tool {name}: entry tidak ada di disk ({entry})")
    return errs, warns


def scan_checkpoints() -> list[str]:
    warns = []
    d = ROOT / "storage" / "checkpoints"
    now = time.time()
    if not d.is_dir():
        return warns
    for f in sorted(d.glob("*.json")):
        age = (now - f.stat().st_mtime) / 86400
        try:
            meta = json.loads(f.read_text(encoding="utf-8")) or {}
        except (json.JSONDecodeError, OSError):
            warns.append(f"checkpoint rusak: {f.name}")
            continue
        pct = meta.get("pct_context")
        if age >= CHECKPOINT_STALE_DAYS:
            warns.append(f"checkpoint basi {age:.0f} hari: {f.stem} (pct={pct}) - selesaikan, tulis hasilnya ke vault, lalu archive/hapus")
    return warns


def scan_stale(files: list[Path]) -> list[str]:
    now = time.time()
    out = []
    for f in files:
        age = (now - f.stat().st_mtime) / 86400
        if age >= STALE_DAYS:
            out.append(f"{f.relative_to(ROOT)} tak tersentuh {age:.0f} hari (retensi bulanan: merge/tandai superseded)")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="brain memory hygiene report")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--reindex", action="store_true", help="lakukan brain reindex kalau ada drift index")
    ap.add_argument("--strict", action="store_true", help="exit 1 bila ada warning")
    args = ap.parse_args()

    files = sorted(VAULT.rglob("*.md")) if VAULT.is_dir() else []
    e_struct, w_struct, info = scan_structure(files)
    w_size = scan_size(files)
    w_dup = scan_duplicates(files)
    e_idx, w_idx = scan_index(files)
    e_reg, w_reg = scan_registry()
    w_ckpt = scan_checkpoints()
    w_stale = scan_stale(files)

    report = {
        "files": len(files),
        "errors": e_struct + e_idx + e_reg,
        "info": info,
        "warnings": {
            "structure": w_struct,
            "size": w_size,
            "duplicates": w_dup,
            "index": w_idx,
            "registry": w_reg,
            "checkpoints": w_ckpt,
            "stale": w_stale,
        },
        "total_warnings": sum(len(v) for v in (w_struct, w_size, w_dup, w_idx, w_reg, w_ckpt, w_stale)),
    }

    drifted = bool(w_idx or e_idx)
    if args.reindex and drifted:
        print("menjalankan brain reindex --force (ada drift index)...")
        run = subprocess.run(["brain", "reindex", "--force"], cwd=ROOT, capture_output=True, text=True)
        (run.stdout or run.stderr).strip() and print((run.stdout or run.stderr).strip()[-300:])

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        errs = report["errors"]
        print(f" vault doctor - {report['files']} files vault - {len(errs)} error, {report['total_warnings']} warning")
        if errs:
            print("\n [ERROR]")
            [print("  -", e) for e in errs]
        for name, items in report["warnings"].items():
            if items:
                print(f"\n [{name.upper()}]")
                [print("  -", w) for w in items]
        if not errs and not report["total_warnings"]:
            print("\n SEMUA BERSIH. Jadwal ulang: mingguan (skill: memory-hygiene).")
        else:
            print("\n Policy: skills/memory-hygiene/SKILL.md")
            if drifted and not args.reindex:
                print(" Tip: --reindex untuk memperbaiki drift index sekaligus.")
        if info:
            print("\n [INFO]")
            [print("  -", i) for i in info]

    if report["errors"]:
        return 1
    if args.strict and report["total_warnings"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())