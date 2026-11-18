---
title: memory-hygiene
tags: neurologi, vault, fts5, dedup, retensi, git, commit, reindex, doctor, hygiene, ritual
---

# memory-hygiene

Kebijakan menjaga memori brain tetap ramping, terindeks, dan aman di git.
Dua perintah menjalankan semuanya:

```bash
python3 tools/vault_doctor.py            # laporan kesehatan (structure/size/dup/index/registry/ckpt)
python3 tools/vault_doctor.py --reindex  # + perbaiki drift index
python3 tools/git_sync.py [--dry-run|-m "pesan"] [--push]   # secret-scan lalu commit
```

## Aturan menulis (cegah sampah sejak awal)

1. **Search dulu, tulis belakangan.** `brain search "<topik>"` — kalau sudah ada, *perpanjang* entri itu; jangan bikin entri baru yang nyaris sama.
2. **Satu entri = satu fakta** yang layak dicari ulang. Chatter/obrol tetap di checkpoint, bukan vault.
3. **Pilih tempat dengan tepat:**

   | Jenis | Tempat | Perintah |
   |---|---|---|
   | keadaan tugas (lama, tumpang tindih) | checkpoint | `brain checkpoint save` |
   | perubahan sehari-hari (linimasa) | progress log | `brain log "apa + kenapa"` |
   | pengetahuan abadi (kegagalan/keputusan) | vault | `brain vault add --category ...` |
   | status board per proyek | roadmap | `brain roadmap set <slug> --content -` |
   | rutinitas yang dipakai berulang | skill | `skills/<nama>/SKILL.md` |

4. **Format berkas**: `YYYY-MM-DD-judul-pendek.md` di kategori yang benar (`failures`, `references`, `decisions`, `academic`, `projects`) + routing tag `p:<slug>` + `--project <slug>` supaya bisa ditemukan dari `brain project <slug>`.
5. **Ukuran**: target ≤ 15 KB; **> 100 KB = wajib dipecah** (jangan tahan-nahan sampai muncul api "part 2"; potong isu yang luas menjadi beberapa entri ber-embed link pendek, bukan satu berkas raksasa).

## Retensi (jalanankan bulanan, idealnya hari Jumat pertama)

- **failures**: entri ≥ 180 hari yang sudah ada solusi permanen → merge ke satu entry cara-benarnya, sisakan satu baris "simptom lama → fix"; hapus kasus yang sudah tidak bisa terjadi (indeks terganti, dependensi lama, dst).
- **decisions**: sudah digantikan? Tambahkan satu baris bentrok — `> SUPERSEDED 2026-10-29 oleh <link>` — jangan hapus (riwayat berharga untuk menjawab "kenapa dulu begini").
- **academic**: satu domain satu file bila memungkinkan; buang berkas yang duplikat / tidak pernah dicari dalam 90 hari.
- **projects**: kartu ramping, outside link ke data besar daripada menempelkan.
- **checkpoints**: ≥ 14 hari yang belum ada kelanjutannya → jadikan `brain log` hasil akhirnya, lalu hapus checkpoint-nya.

Setelah seluruh perbaikan manual (edit vault/skills/registry dengan tangan):
`brain reindex --force` — indeks FTS5 adalah hanya jalan indes; tanpa reindex isi baru invisible.

## Ritual (jadwal)

| Frekuensi | Aksi |
|---|---|
| Setiap penulisan manual | `brain reindex` |
| Akhir setiap sesi/milestone | `python3 tools/git_sync.py --dry-run` lalu tanpa dry-run |
| Mingguan (delay) | `python3 tools/vault_doctor.py --reindex` → perbaiki semua warning |
| Mingguan | `git_sync.py --push` kalau kredensial remote sudah ada (remote-nya PASTIKAN privat) |
| Bulanan | Retensi (bagian di atas) + `git log -p vault/ | head` untuk audit apa yang membludak |
| Setelah menambah skill baru | `brain reindex --force` (atau `brain reindex` sudah cukup — indexer memang ini) |

## Aturan keamanan git

- **Jangan pernah commit**: `.env`, API key, isi `storage/journal/` (semua prompt user), `storage/whatsapp/`, `storage/browser-profile/`, `*.db`.
- `git_sync.py` men-scan pola rahasia (`sk-`, `AIza`, `ghp_`, private key, JWT, `password=`) dan mengeluarkan file tersangka dari stage — **perhati outputnya**; kalau no. hits, memang ada yang harus dibersihkan, BUKAN paksa commit.
- `.gitignore` adalah baris pertahanan pertama; kalau file sensitif masih muncul di `git status`, perbaiki `.gitignore` dulu, baru commit (jangan commit file-nya lalu mematikan).
- `--push` opt-in: your own repository remote → make sure it is **private** before pushing (the vault may contain client/student data).

## Verifikasi

```bash
python3 tools/vault_doctor.py --strict     # exit 0 = bersih total
git log --oneline -3                       # sync terakhir
brain search "kegagalan" --category failure # sanity check FTS masih connect
```

## Referensi

- Kategori FTS: `skill|tool|failure|reference|decision|academic|project|progress|roadmap`
- Detail sistem: `AGENTS.md` §1 memory, §3 commands, §8 layout
