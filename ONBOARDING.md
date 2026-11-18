# ONBOARDING — dari 0 sampai Brain jalan (~10 menit)

## 0. Requirements

- Python 3.11+ (`python3 --version`)
- OpenCode CLI terpasang & bisa login (`opencode --version`)
- Semua command di bawah dijalankan **dari root repo ini**

## 1. Inisialisasi memori

```bash
python3 brain.py init        # membuat storage/brain_memory.db (WAL) — aman, di-gitignore
python3 brain.py init --json # versi parser
```

## 2. Pasang CLI + MCP

```bash
python3 brain.py install             # symlink ~/.local/bin/brain + wire OpenCode MCP
python3 brain.py install --dry-run --json   # lihat rencananya dulu (tidak menulis apa pun)
python3 brain.py install --client none      # kalau pakai client selain OpenCode: dapat snippet MCP
```

Verifikasi (setelah **restart OpenCode**):

```bash
brain --version && opencode mcp list   # server "brain" harus terdaftar
brain selftest                         # integration test di workspace temp terisolasi
```

## 3. Konfigurasi diri

Edit `config.json`:

| Field | Isi |
|---|---|
| `displayName` | Nama panggilan agent kamu (default: `Brain`) |
| `harness.model` | Model untuk worker `brain org` — kosong = default OpenCode. Contoh: `"anthropic/claude-sonnet-4-6"` |
| `governor.*` | Ambang RAM; naikkan kalau mesinmu lega (default dibuat untuk mesin 4GB) |
| `cdp.chromium_bin` | Path Chromium/Chrome kamu untuk browser bersama |

## 4. (Opsional) Auto-persist memori

Supaya prompt & akhir sesi otomatis terjurnal tanpa kerja sama model:

```bash
mkdir -p ~/.config/opencode/plugins
cp -r plugins/brain-autopersist ~/.config/opencode/plugins/
# lalu restart OpenCode
```

## 5. Ritual harian (paling penting)

```bash
brain init                      # SELALU sesi pertama — konteks ~300 token
brain search "<topik>" --limit 3          # cari sebelum bikin ulang
brain search "<gejala>" --category failure
brain vault add --category reference --title "Judul spesifik" --tags "tag1,tag2" --content "..."
brain checkpoint save <task_id> --goal "..." --done "..." --next "..."
python3 tools/git_sync.py --dry-run      # secret-scan + commit di akhir sesi
```

Baca `AGENTS.md` sekali — kontrak kerja agent (golden rules, handoff packet, layout).

## 6. Tools yang tersedia

```bash
python3 tools/deep_research.py search "query" --limit 5   # riset: Bing -> DuckDuckGo fallback
python3 tools/cdp_manager.py ensure                       # browser bersama (butuh Chromium)
python3 tools/repo_to_tool.py --repo <url> --name x --dry-run
python3 tools/vault_doctor.py --reindex                   # health check vault
python3 tools/git_sync.py --push                          # commit + push (remote di-set dulu)
```

Skill terkait ada di `skills/<nama>/SKILL.md` — dibaca on-demand oleh agent, jangan di-preload.

## 7. Checklist "sudah jalan"

- [ ] `brain init` menampilkan katalog (skills/tools tanpa error)
- [ ] `brain selftest` semua PASS
- [ ] `opencode mcp list` memuat server `brain`
- [ ] `brain search "memory-hygiene"` menemukan skill-nya
- [ ] `git status` bersih & `storage/` tidak ikut ter-commit

## Troubleshooting

| Gejala | Fix |
|---|---|
| `brain: command not found` | Pakai `python3 brain.py ...`, atau ulangi `brain install --force` |
| MCP tidak muncul di OpenCode | Restart OpenCode; cek `brain install --dry-run --json` |
| `database is locked` | Hanya satu proses brain yang boleh jalan; tutup sesi lain |
| Push ditolak secret-scan | Jangan pernah commit key — bersihkan, jangan di-bypass |
