#!/usr/bin/env python3
"""
Auto Clipper: video panjang -> klip vertikal 9:16 + subtitle, siap upload.

Alur:
  1. Download (URL) atau pakai file lokal
  2. Transkrip + timestamp per kata (faster-whisper)
  3. Cari momen terbaik (Claude kalau ada ANTHROPIC_API_KEY, kalau tidak pakai heuristik)
  4. Potong, ubah ke 9:16, bakar subtitle karaoke (ffmpeg)
  5. Simpan klip + caption/hashtag

Contoh:
  python clipper.py "https://youtu.be/xxxx" -n 8
  python clipper.py podcast.mp4 -n 5 --min 25 --max 55 --mode blur
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HOOK_WORDS = [
    "rahasia", "ternyata", "gila", "parah", "jangan", "kesalahan", "bohong",
    "uang", "juta", "miliar", "cuan", "gagal", "sukses", "penting", "fakta",
    "secret", "mistake", "never", "always", "crazy", "money", "truth", "why",
    "how", "worst", "best", "insane", "million", "billion", "stop",
]


# ---------- util ----------
def run(cmd, cwd=None):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    if p.returncode != 0:
        sys.exit(f"Gagal jalanin: {' '.join(map(str, cmd))}\n{p.stderr[-1500:]}")
    return p.stdout


def check_ffmpeg():
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            sys.exit(f"'{tool}' belum terpasang. Install ffmpeg dulu (lihat README).")


def fmt_ts(sec):
    sec = int(sec)
    return f"{sec // 60:02d}:{sec % 60:02d}"


def ass_ts(sec):
    sec = max(sec, 0)
    cs = int(round(sec * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def slugify(text):
    text = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE).strip().lower()
    return re.sub(r"[\s_-]+", "-", text)[:50] or "clip"


# ---------- 1. sumber video ----------
def get_source(src, workdir):
    if os.path.exists(src):
        return Path(src).resolve()
    if not re.match(r"https?://", src):
        sys.exit(f"File tidak ditemukan: {src}")
    out = workdir / "source.%(ext)s"
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "-f", "bv*[height<=1080]+ba/b",
        "--merge-output-format", "mp4",
        "--no-playlist",
        "-o", str(out),
    ]
    cookies = os.environ.get("YTDLP_COOKIES")  # path cookies.txt (opsional, buat YouTube yang nolak server)
    if cookies and os.path.exists(cookies):
        cmd += ["--cookies", cookies]
    run(cmd + [src])
    found = list(workdir.glob("source.*"))
    if not found:
        sys.exit("Download gagal, file tidak ditemukan.")
    return found[0].resolve()


# ---------- 2. transkrip ----------
def transcribe(video, workdir, model_size, lang):
    cache = workdir / "transcript.json"
    if cache.exists():
        print("Pakai transkrip cache.")
        return json.loads(cache.read_text(encoding="utf-8"))
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        sys.exit("Install dulu: pip install faster-whisper")
    print(f"Transkrip (model {model_size})... ini bagian paling lama.")
    model = WhisperModel(model_size, compute_type="int8")
    gen, info = model.transcribe(
        str(video), word_timestamps=True, vad_filter=True, language=lang
    )
    segs = []
    for s in gen:
        words = [{"w": w.word.strip(), "s": w.start, "e": w.end} for w in (s.words or []) if w.word.strip()]
        if words:
            segs.append({"start": s.start, "end": s.end, "text": s.text.strip(), "words": words})
    cache.write_text(json.dumps(segs, ensure_ascii=False), encoding="utf-8")
    return segs


# ---------- 3. cari momen ----------
def score_text(text, dur):
    t = text.lower()
    score = sum(2 for w in HOOK_WORDS if w in t)
    score += t.count("?") * 2 + t.count("!") * 2
    score += len(re.findall(r"\d+", t))
    wps = len(t.split()) / max(dur, 1)
    score += 3 if 2.2 <= wps <= 3.8 else 0  # tempo bicara enak
    return score


def heuristic_moments(segs, n, min_len, max_len):
    cands = []
    for i, first in enumerate(segs):
        start = first["start"]
        j = i
        while j < len(segs) and segs[j]["end"] - start < min_len:
            j += 1
        if j >= len(segs):
            break
        while j + 1 < len(segs) and segs[j]["end"] - start < max_len and not re.search(r"[.?!]$", segs[j]["text"]):
            j += 1
        end = segs[j]["end"]
        if end - start > max_len:
            continue
        text = " ".join(s["text"] for s in segs[i:j + 1])
        cands.append({
            "start": start, "end": end,
            "score": score_text(text, end - start),
            "title": segs[i]["text"][:70],
            "reason": "heuristik",
        })
    cands.sort(key=lambda c: c["score"], reverse=True)
    picked = []
    for c in cands:
        if all(c["end"] <= p["start"] or c["start"] >= p["end"] for p in picked):
            picked.append(c)
        if len(picked) >= n:
            break
    return sorted(picked, key=lambda c: c["start"])


def llm_moments(segs, n, min_len, max_len, model_name):
    try:
        import anthropic
    except ImportError:
        print("Paket 'anthropic' belum ada, pakai heuristik.")
        return None
    transcript = "\n".join(f"[{s['start']:.1f}] {s['text']}" for s in segs)[:300000]
    prompt = f"""Ini transkrip video panjang dengan timestamp detik di awal tiap baris.
Pilih {n} momen terbaik untuk dijadikan klip short-form (TikTok/Reels/Shorts) yang berpotensi viral.
Aturan:
- Tiap klip {min_len}-{max_len} detik, mulai dengan hook kuat, selesai di akhir kalimat/pikiran yang utuh.
- Klip tidak boleh tumpang tindih.
- Utamakan: opini kontroversial, cerita emosional, fakta mengejutkan, tip praktis, momen lucu.
Balas HANYA JSON array, tanpa teks lain, format:
[{{"start": 12.5, "end": 55.0, "title": "judul singkat", "hashtags": ["#tag1", "#tag2"], "reason": "alasan singkat", "score": 8}}]

TRANSKRIP:
{transcript}"""
    client = anthropic.Anthropic()
    try:
        msg = client.messages.create(
            model=model_name, max_tokens=4000,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = msg.content[0].text
        data = json.loads(re.search(r"\[.*\]", raw, re.S).group(0))
    except Exception as e:  # noqa: BLE001
        print(f"LLM gagal ({e}), pakai heuristik.")
        return None
    return snap(data, segs, min_len, max_len)


def snap(moments, segs, min_len, max_len):
    """Rapikan batas klip ke batas segmen terdekat."""
    starts = [s["start"] for s in segs]
    ends = [s["end"] for s in segs]
    out = []
    for m in moments:
        try:
            st = min(starts, key=lambda x: abs(x - float(m["start"])))
            en = min(ends, key=lambda x: abs(x - float(m["end"])))
        except (KeyError, ValueError, TypeError):
            continue
        if en - st < min_len * 0.6 or en - st > max_len * 1.3:
            continue
        m.update(start=st, end=en)
        out.append(m)
    out.sort(key=lambda c: c["start"])
    cleaned = []
    for m in out:
        if not cleaned or m["start"] >= cleaned[-1]["end"]:
            cleaned.append(m)
    return cleaned


# ---------- 4. subtitle + render ----------
def build_ass(segs, start, end, path, words_per_line=3):
    words = [w for s in segs for w in s["words"] if w["s"] >= start - 0.05 and w["e"] <= end + 0.05]
    header = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 2\n\n"
        "[V4+ Styles]\n"
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,"
        "Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,"
        "Alignment,MarginL,MarginR,MarginV,Encoding\n"
        # Primary = kuning (kata aktif), Secondary = putih (kata belum diucap)
        "Style: Default,Arial,78,&H0000E5FF,&H00FFFFFF,&H00000000,&H64000000,"
        "1,0,0,0,100,100,0,0,1,6,2,2,60,60,520,1\n\n"
        "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n"
    )
    lines = []
    for i in range(0, len(words), words_per_line):
        grp = words[i:i + words_per_line]
        t0 = grp[0]["s"] - start
        t1 = grp[-1]["e"] - start
        text = ""
        for w in grp:
            dur_cs = max(int(round((w["e"] - w["s"]) * 100)), 1)
            text += f"{{\\k{dur_cs}}}{w['w'].upper()} "
        lines.append(f"Dialogue: 0,{ass_ts(t0)},{ass_ts(t1)},Default,,0,0,0,,{text.strip()}")
    Path(path).write_text(header + "\n".join(lines) + "\n", encoding="utf-8")


def render_clip(video, segs, m, idx, outdir, mode, subs):
    name = f"{idx:02d}-{slugify(m.get('title', 'clip'))}"
    start, end = m["start"], m["end"]
    ass_name = f"{name}.ass"
    vf = []
    if mode == "blur":
        vf.append(
            "split[a][b];[a]scale=1080:1920:force_original_aspect_ratio=increase,"
            "crop=1080:1920,boxblur=30:5[bg];[b]scale=1080:-2[fg];"
            "[bg][fg]overlay=(W-w)/2:(H-h)/2"
        )
    else:
        vf.append("crop=trunc(ih*9/16/2)*2:ih,scale=1080:1920")
    if subs:
        build_ass(segs, start, end, outdir / ass_name)
        vf.append(f"ass={ass_name}")
    out_file = outdir / f"{name}.mp4"
    run([
        "ffmpeg", "-y", "-ss", f"{start:.2f}", "-i", str(video), "-t", f"{end - start:.2f}",
        "-vf", ",".join(vf),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", out_file.name,
    ], cwd=str(outdir))  # cwd = outdir supaya path subtitle aman di Windows
    # video sumber harus absolut karena cwd berubah
    tags = " ".join(m.get("hashtags", [])) or "#fyp #viral #shorts"
    (outdir / f"{name}.txt").write_text(
        f"{m.get('title', '')}\n\n{tags}\n\nAlasan dipilih: {m.get('reason', '-')}\n"
        f"Waktu di video asli: {fmt_ts(start)} - {fmt_ts(end)}\n",
        encoding="utf-8",
    )
    if subs:
        (outdir / ass_name).unlink(missing_ok=True)
    return out_file


# ---------- main ----------
def main():
    ap = argparse.ArgumentParser(description="Auto clipper video panjang -> klip 9:16")
    ap.add_argument("source", help="URL video atau path file lokal")
    ap.add_argument("-n", type=int, default=6, help="jumlah klip (default 6)")
    ap.add_argument("--min", type=int, default=25, dest="min_len", help="durasi min klip (detik)")
    ap.add_argument("--max", type=int, default=55, dest="max_len", help="durasi max klip (detik)")
    ap.add_argument("--mode", choices=["crop", "blur"], default="crop",
                    help="crop = potong tengah, blur = video utuh + background blur")
    ap.add_argument("--whisper", default="small", help="tiny/base/small/medium/large-v3")
    ap.add_argument("--lang", default=None, help="kode bahasa, mis. id atau en (default: auto)")
    ap.add_argument("--no-subs", action="store_true", help="tanpa subtitle")
    ap.add_argument("--no-llm", action="store_true", help="paksa pakai heuristik")
    ap.add_argument("--llm-model", default="claude-sonnet-5-5")
    ap.add_argument("-o", "--out", default="output", help="folder output")
    args = ap.parse_args()

    check_ffmpeg()
    outdir = Path(args.out).resolve()
    outdir.mkdir(parents=True, exist_ok=True)

    video = get_source(args.source, outdir)
    segs = transcribe(video, outdir, args.whisper, args.lang)
    if not segs:
        sys.exit("Transkrip kosong, tidak ada suara yang terdeteksi.")

    moments = None
    if not args.no_llm and os.environ.get("ANTHROPIC_API_KEY"):
        print("Cari momen pakai Claude...")
        moments = llm_moments(segs, args.n, args.min_len, args.max_len, args.llm_model)
    if not moments:
        print("Cari momen pakai heuristik...")
        moments = heuristic_moments(segs, args.n, args.min_len, args.max_len)
    if not moments:
        sys.exit("Tidak ada momen yang cocok. Coba longgarin --min/--max.")

    for i, m in enumerate(moments, 1):
        print(f"[{i}/{len(moments)}] {fmt_ts(m['start'])}-{fmt_ts(m['end'])}  {m.get('title', '')[:50]}")
        f = render_clip(video, segs, m, i, outdir, args.mode, not args.no_subs)
        print(f"    -> {f.name}")
    print(f"\nSelesai. Hasil ada di: {outdir}")


if __name__ == "__main__":
    main()
