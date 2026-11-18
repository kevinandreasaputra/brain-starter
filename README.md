# brain-starter 🧠

Template workspace kosong untuk **brain** — sistem memori agent hierarkis berbasis
SQLite FTS5 + curated vault + CLI + MCP. Format & strukturnya matang; **isi memori,
kredensial, dan data pribadi dikosongkan 100%**.

Panggilan default agent di workspace ini: **Brain** (`config.json` → `displayName`).

## Isinya apa

```
brain.py            CLI utama (init/search/vault/checkpoint/org/mcp/install/selftest)
config.json         harness adapter + governor + displayName (TANPA key — kosongkan model)
core/               mesin stdlib-only: db, indexer, vault, checkpoint, governor, org, mcp, install
skills/<name>/      9 skill generik (memory-hygiene, deep_research, fullstack_dev, dll)
vault/              kerangka memori: failures/references/decisions/academic/projects/progress/roadmap
tools/              6 tool generik + registry.json (cdp, research, git_sync, vault_doctor, dll)
storage/            runtime (db dibuat otomatis; logs/cookies/profile di-ignore)
office_ui/          pixel office command center (port 8766)
plugins/            brain-autopersist (plugin OpenCode: jurnal prompt otomatis) — opsional
AGENTS.md           kontrak agent (baca sekali, pakai CLI)
ONBOARDING.md       langkah pertama dari 0 sampai jalan
```

## Yang TIDAK ada (dan memang tidak boleh ada)

- ❌ Isi memori (`*.db`, vault pribadi, checkpoints, logs)
- ❌ Key/token/cookie/session browser (`storage/` diabaikan `.gitignore`)
- ❌ Project, bots, dan bukti kerja pribadi
- ❌ Git history lama — repo ini dibuat dari nol (sekali commit bersih = bersih selamanya)

## Quickstart

```bash
git clone <repo-url> brain-starter && cd brain-starter
python3 brain.py init            # buat db memori (storage/brain_memory.db)
brain install                    # pasang CLI ke PATH + wiring MCP OpenCode
# restart OpenCode, lalu:
brain init                       # bootstrap ~300 token
brain search "cara menambah vault" --limit 3
```

Detail lengkap → **[ONBOARDING.md](ONBOARDING.md)**.

## Requirements

- Python 3.11+ (stdlib saja untuk core — tanpa pip install)
- [OpenCode](https://opencode.ai) sebagai harness agent (adapter lain bisa diubah di `config.json`)
- Opsional: Chromium untuk `tools/cdp_manager.py`, `gh` untuk push ke GitHub

## Lisensi / pemakaian

Repo private — dibagikan lewat undangan GitHub. Hormati privasi isinya kalau kamu fork.
