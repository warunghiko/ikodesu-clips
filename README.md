# Auto Clipper

Video panjang (podcast, stream, wawancara) jadi klip vertikal 9:16 dengan subtitle karaoke, siap upload ke TikTok / Reels / Shorts.

Ada dua cara pakai:

1. **Web app** (`app.py`): buka dari HP lewat browser, di-host di Railway.
2. **Command line** (`clipper.py`): jalan di laptop Windows/Mac/Linux.

---

## A. Web app di Railway (bisa dari HP)

### 1. Push ke GitHub

1. Buat repo baru di GitHub (private lebih aman).
2. Taruh semua file di folder ini ke repo, lalu:
   ```
   git init
   git add .
   git commit -m "auto clipper"
   git branch -M main
   git remote add origin https://github.com/USERNAME/NAMA-REPO.git
   git push -u origin main
   ```
   Atau upload file lewat tombol "Add file > Upload files" di GitHub kalau nggak mau pakai git.

### 2. Deploy di Railway

1. Login ke railway.com pakai GitHub, klik **New Project > Deploy from GitHub repo**, pilih repo tadi.
2. Railway otomatis kebaca `Dockerfile` dan `railway.json`. Build pertama agak lama (download ffmpeg dan model Whisper).
3. Buka tab **Variables**, tambah:
   - `APP_PASSWORD` = password bebas (**wajib**; tanpa ini halaman menolak semua akses)
   - `ANTHROPIC_API_KEY` = kunci API lo (opsional; tanpa ini momen dipilih pakai heuristik)
   - `WHISPER_MODEL` = `base` (default) atau `tiny` kalau mau lebih cepat, `small` kalau mau lebih akurat tapi lebih lambat dan butuh RAM lebih besar
4. Tab **Settings > Networking > Generate Domain** untuk dapat link publik.
5. Buka link itu di HP. Username isi apa saja, password sesuai `APP_PASSWORD`.

### Cara pakai

Upload video atau tempel link, atur jumlah klip, klik **Mulai proses**. Halaman nunjukin progress; klip yang udah jadi langsung bisa diputar dan di-download. Satu job diproses per waktu, sisanya antre.

### Catatan penting

- **Biaya**: Railway bayar sesuai pemakaian CPU/RAM. Transkrip dan render itu berat, jadi cek halaman pricing Railway dan pantau usage.
- **Lambat**: server cuma CPU. Video 1 jam bisa belasan menit. Mulai dari video pendek buat ngetes.
- **Link YouTube**: sering ditolak dari IP server. Upload file langsung paling bisa diandalkan. Kalau mau tetap coba, ekspor `cookies.txt` dari browser, simpan di tempat yang aman, dan set env `YTDLP_COOKIES` ke path-nya (hati-hati, cookies itu setara akses ke akun).
- **File sementara**: hasil dihapus otomatis setelah 6 jam (`JOB_TTL_HOURS`) dan hilang kalau service restart. Download klipnya langsung.
- **RAM**: kalau build/proses crash karena memori, turunkan `WHISPER_MODEL` ke `tiny` atau naikkan plan.

Env lain: `MAX_UPLOAD_MB` (default 1500), `JOB_TTL_HOURS` (default 6).

### Mode Top 10 momen viral (tanpa download video)

Buka `/moments` (ada tombolnya di halaman utama). Tempel link YouTube, hasilnya 10 momen dengan menit:detik, saran caption, hashtag, dan tombol "Buka di menit ini". Potong sendiri di CapCut atau app lain.

- Yang diambil cuma transkrip/subtitle video, bukan videonya. Video tanpa subtitle, atau yang transkripnya diblokir YouTube dari server, bakal gagal. Solusinya: tempel transkrip manual di kolom yang tersedia (format SRT/VTT atau baris `mm:ss teks`).
- Tanpa API key AI, momen dipilih pakai penilaian sederhana dan caption-nya template. Hasil terbaik kalau ada AI:
  - `GEMINI_API_KEY` (dari Google AI Studio, ada paket gratis dengan batas; cek batas terbarunya), atau
  - `ANTHROPIC_API_KEY` (berbayar).
  - Opsional: `GEMINI_MODEL` kalau nama model default sudah tidak tersedia.

### Coba di laptop dulu

```
pip install -r requirements-web.txt
# butuh ffmpeg terpasang
set APP_PASSWORD=rahasia          (Windows)
export APP_PASSWORD=rahasia       (Mac/Linux)
uvicorn app:app --port 8000
```
Buka http://localhost:8000

---

## B. Command line (Windows/Mac/Linux)

1. Install Python 3.10+ dan ffmpeg
   - Windows: `winget install ffmpeg`
   - Mac: `brew install ffmpeg`
   - Linux: `sudo apt install ffmpeg`
2. `pip install -r requirements.txt`
3. (Opsional) `ANTHROPIC_API_KEY` supaya Claude yang cari momen.
   - Windows: `setx ANTHROPIC_API_KEY "kunci-lo"` lalu buka terminal baru
   - Mac/Linux: `export ANTHROPIC_API_KEY="kunci-lo"`

```
python clipper.py "https://youtu.be/xxxx" -n 8
python clipper.py podcast.mp4 -n 5 --min 25 --max 55 --mode blur --lang id
```

| Opsi | Fungsi |
|---|---|
| `-n` | jumlah klip |
| `--min` / `--max` | durasi klip (detik) |
| `--mode crop` | potong tengah, penuh layar (default) |
| `--mode blur` | video utuh di tengah, background blur |
| `--lang id` | paksa bahasa Indonesia |
| `--whisper` | tiny/base/small/medium/large-v3 |
| `--no-subs` | tanpa subtitle |
| `--no-llm` | paksa heuristik |

Hasil di folder `output/`: file `.mp4` per klip + `.txt` berisi judul, hashtag, dan timestamp asal.

---

## Tips cuan clipper campaign

- Baca aturan campaign dulu: banyak yang mewajibkan format tertentu, tag akun kreator, dan durasi minimum.
- Cuma klip dari sumber yang memang diizinkan campaign. Ngeklip konten orang tanpa izin bisa kena takedown/strike.
- Selalu cek hasil sebelum upload: kadang potongan kurang pas atau subtitle salah kata.
- Konsisten itu kunci: 3-5 klip per hari ke beberapa akun biasanya lebih efektif.
- Tes hook 3 detik pertama; kalau views stuck, bikin lebih banyak klip dan pilih yang paling kuat.
