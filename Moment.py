"""
Mode "Top momen viral": link YouTube (atau transkrip yang ditempel) -> 10 momen
dengan menit:detik, saran caption, dan hashtag. Tidak download video.

LLM opsional (urutan): ANTHROPIC_API_KEY, lalu GEMINI_API_KEY. Tanpa keduanya
dipakai heuristik + caption template.
"""
import json
import os
import re
import urllib.error
import urllib.request
from collections import Counter

import clipper

GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
GEMINI_BASE = os.environ.get("GEMINI_BASE", "https://generativelanguage.googleapis.com/v1beta")
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")

STOPWORDS = set("""yang dan di ke dari itu ini untuk dengan pada adalah juga tidak ya aja sih dong kan
nya gue lo gua kita kami mereka dia saya aku bisa jadi karena kalau kalo udah sudah akan ada apa
the a an and of to in is it that for on you i we they this with are was be have not but so just
like what about there their will can do if at as my me your gak nggak ga yg sama banget lagi""".split())


# ---------- transkrip ----------
def video_id(url):
    m = re.search(r"(?:youtu\.be/|v=|/shorts/|/embed/|/live/)([A-Za-z0-9_-]{11})", url)
    return m.group(1) if m else None


def fetch_youtube_transcript(url, langs):
    vid = video_id(url)
    if not vid:
        raise ValueError("Link YouTube tidak dikenali.")
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
    except ImportError:
        raise RuntimeError("Paket youtube-transcript-api belum terpasang.")
    try:
        if hasattr(YouTubeTranscriptApi, "get_transcript"):  # versi lama
            raw = YouTubeTranscriptApi.get_transcript(vid, languages=langs)
            items = [(r["start"], r.get("duration", 0), r["text"]) for r in raw]
        else:  # versi baru
            fetched = YouTubeTranscriptApi().fetch(vid, languages=langs)
            items = [(s.start, s.duration, s.text) for s in fetched]
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(
            "Gagal ambil transkrip dari YouTube (video tanpa subtitle, atau YouTube memblokir server). "
            f"Alternatif: tempel transkripnya manual. Detail: {type(e).__name__}"
        )
    return to_segments(items)


def to_segments(items):
    segs = []
    for start, dur, text in items:
        text = re.sub(r"\s+", " ", str(text)).strip()
        if text:
            segs.append({"start": float(start), "end": float(start) + max(float(dur), 0.5), "text": text})
    return segs


def _ts_to_sec(ts):
    ts = ts.replace(",", ".")
    parts = [float(p) for p in ts.split(":")]
    sec = 0.0
    for p in parts:
        sec = sec * 60 + p
    return sec


def parse_pasted(text):
    """Terima SRT/VTT atau baris 'mm:ss teks' / '[mm:ss] teks'."""
    segs = []
    # SRT / VTT
    for m in re.finditer(
        r"(\d{1,2}:\d{2}(?::\d{2})?[.,]\d{1,3})\s*-->\s*(\d{1,2}:\d{2}(?::\d{2})?[.,]\d{1,3})[^\n]*\n(.*?)(?:\n\s*\n|\Z)",
        text, re.S,
    ):
        segs.append({"start": _ts_to_sec(m.group(1)), "end": _ts_to_sec(m.group(2)),
                     "text": re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", m.group(3))).strip()})
    if segs:
        return [s for s in segs if s["text"]]
    # baris bertimestamp
    rows = []
    for line in text.splitlines():
        m = re.match(r"^\s*\[?(\d{1,2}:\d{2}(?::\d{2})?)\]?\s*[-–]?\s*(.+)$", line)
        if m:
            rows.append((_ts_to_sec(m.group(1)), m.group(2).strip()))
    for i, (t, s) in enumerate(rows):
        end = rows[i + 1][0] if i + 1 < len(rows) else t + 5
        segs.append({"start": t, "end": min(max(end, t + 1), t + 30), "text": s})
    return segs


# ---------- heuristik ----------
def keywords(text, k=3):
    words = [w for w in re.findall(r"[A-Za-z]{4,}", text.lower()) if w not in STOPWORDS]
    return [w for w, _ in Counter(words).most_common(k)]


def template_caption(text):
    sent = re.split(r"(?<=[.!?])\s+", text.strip())
    hook = sent[0][:110].rstrip(" ,") if sent else text[:110]
    tags = ["#" + w for w in keywords(text)] + ["#fyp", "#viral"]
    return hook, tags


def heuristic_top(segs, n, min_len, max_len):
    ms = clipper.heuristic_moments(segs, n * 3, min_len, max_len)
    ms.sort(key=lambda m: m["score"], reverse=True)
    top = ms[:n]
    for m in top:
        text = " ".join(s["text"] for s in segs if s["start"] >= m["start"] - 0.01 and s["end"] <= m["end"] + 0.01)
        m["caption"], m["hashtags"] = template_caption(text)
        m["reason"] = "Banyak kata hook, angka, atau tanda tanya/seru dengan tempo bicara enak (penilaian otomatis sederhana)."
    return top


# ---------- LLM ----------
def build_prompt(segs, n, min_len, max_len):
    transcript = "\n".join(f"[{s['start']:.0f}] {s['text']}" for s in segs)[:300000]
    return f"""Ini transkrip video dengan timestamp detik di awal tiap baris.
Pilih {n} momen terbaik untuk klip short-form (TikTok/Reels/Shorts) yang paling berpotensi viral.
Aturan:
- Tiap momen {min_len}-{max_len} detik, mulai dengan hook kuat, selesai di akhir pikiran yang utuh.
- Momen tidak boleh tumpang tindih. Urutkan dari potensi viral tertinggi.
- Utamakan opini kontroversial, cerita emosional, fakta mengejutkan, tip praktis, momen lucu.
- Untuk tiap momen tulis caption posting dalam bahasa video (maks 150 karakter, ada hook), 4-6 hashtag, dan alasan singkat kenapa berpotensi viral.
Balas HANYA JSON array, tanpa teks lain:
[{{"start": 12.5, "end": 55.0, "title": "judul singkat", "caption": "caption", "hashtags": ["#a", "#b"], "reason": "alasan", "score": 9}}]

TRANSKRIP:
{transcript}"""


def _extract_json(raw):
    return json.loads(re.search(r"\[.*\]", raw, re.S).group(0))


def llm_claude(prompt):
    import anthropic
    client = anthropic.Anthropic()
    msg = client.messages.create(model=CLAUDE_MODEL, max_tokens=6000,
                                 messages=[{"role": "user", "content": prompt}])
    return _extract_json(msg.content[0].text)


def llm_gemini(prompt):
    body = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }).encode()
    req = urllib.request.Request(
        f"{GEMINI_BASE}/models/{GEMINI_MODEL}:generateContent", data=body,
        headers={"Content-Type": "application/json", "x-goog-api-key": os.environ["GEMINI_API_KEY"]},
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        data = json.loads(r.read().decode())
    return _extract_json(data["candidates"][0]["content"]["parts"][0]["text"])


def llm_top(segs, n, min_len, max_len):
    prompt = build_prompt(segs, n, min_len, max_len)
    errors = []
    for name, env, fn in (("Claude", "ANTHROPIC_API_KEY", llm_claude), ("Gemini", "GEMINI_API_KEY", llm_gemini)):
        if not os.environ.get(env):
            continue
        try:
            data = fn(prompt)
            ms = clipper.snap(data, segs, min_len, max_len)
            if ms:
                for m in ms:
                    m.setdefault("hashtags", [])
                    m.setdefault("caption", m.get("title", ""))
                ms.sort(key=lambda m: float(m.get("score") or 0), reverse=True)
                return ms[:n], name, errors
            errors.append(f"{name}: hasil kosong")
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name}: {type(e).__name__}")
    return None, None, errors


# ---------- entry point ----------
def fmt(sec):
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def find_top(segs, n=10, min_len=20, max_len=55, url=None):
    if not segs:
        raise ValueError("Transkrip kosong.")
    ms, engine, errors = llm_top(segs, n, min_len, max_len)
    notes = []
    if ms is None:
        ms = heuristic_top(segs, n, min_len, max_len)
        engine = "Penilaian otomatis sederhana"
        if errors:
            notes.append("AI gagal dipakai (" + "; ".join(errors) + "), jadi pakai penilaian sederhana.")
        else:
            notes.append("Belum ada API key AI, jadi pakai penilaian sederhana. Caption masih template; edit sendiri.")
    vid = video_id(url) if url else None
    out = []
    for i, m in enumerate(ms, 1):
        tags = m.get("hashtags") or []
        out.append({
            "rank": i,
            "start": fmt(m["start"]), "end": fmt(m["end"]),
            "duration": int(round(m["end"] - m["start"])),
            "title": str(m.get("title", ""))[:120],
            "caption": str(m.get("caption", ""))[:300],
            "hashtags": [str(t) for t in tags][:8],
            "reason": str(m.get("reason", ""))[:300],
            "link": f"https://youtu.be/{vid}?t={int(m['start'])}" if vid else "",
        })
    return {"engine": engine, "notes": notes, "moments": out}
