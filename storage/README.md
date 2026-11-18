# storage — runtime (semua di sini TIDAK di-commit)

| Path | Isi | Git |
|---|---|---|
| `brain_memory.db*` | SQLite FTS5 memory (dibuat `brain init`) | ❌ ignored |
| `checkpoints/*.json` | anti-drift state — **sengaja di-track** agar bisa dipindah mesin | ✅ |
| `logs/`, `journal/` | log proses + jurnal prompt autopersist | ❌ ignored |
| `cookies*`, `browser-profile/`, `whatsapp/`, `downloads/` | kredensial & data berat | ❌ ignored |

Aturan keras: **tidak pernah** me-remove entry `.gitignore` yang melindungi
cookies/profile/db. Secret-scan `tools/git_sync.py` adalah lapis kedua, bukan izin.
