# vault — curated memory (otak jangka panjang)

Isi vault = **pengetahuan reusable saja**. Percakapan tugas harian bukan di sini
(itu di `storage/checkpoints/`).

## Kategori

| Folder | Isi | Contoh judul |
|---|---|---|
| `failures/` | Gejala → penyebab → fix → cara deteksi ulang | "SQLite locked WAL: wal_checkpoint dulu" |
| `references/` | Fakta/angka/prosedur yang butuh sumber | "Harga API X 2026 — sumber resmi" |
| `decisions/` | Keputusan + alasan + alternatif yang ditolak | "Pilih Postgres bukan Mongo — alasan" |
| `academic/` | Ringkasan materi/paper/modul | "Ringkasan paper RAG chunking" |
| `projects/` | Kartu identitas project (slim, links out) | "Client/Name: repo, stack, kontak" |
| `progress/<slug>/YYYY-MM-DD.md` | Log progres append-only per project (`brain log`) | otomatis |
| `roadmap/<slug>.md` | Papan status TODO/DOING/DONE/BLOCKED (`brain roadmap`) | otomatis |

## Cara menulis

```bash
brain vault add --category failure \
  --title "Judul spesifik, bukan kalimat umum" \
  --tags "sqlite,fts5" \
  --content "Gejala / penyebab / fix / cara deteksi. Markdown."
```

Atau tulis file `vault/<kategori>/YYYY-MM-DD-judul-pendek.md` lalu `brain reindex`.

## Aturan

1. **Satu file = satu topik.** Judul deskriptif (di-hyphenate) supaya FTS5 rank bagus.
2. **Selalu ada gejala/bukti**, bukan opini kosong.
3. **Jangan simpan:** API key, cookie, token, data pribadi orang, password.
   `tools/git_sync.py` men-scan pola secret sebelum commit — tetap jangan mengandalkan itu.
4. Task chatter & progres sementara = checkpoint, bukan vault.
