"""
Web app Auto Clipper (Starlette). Jalan di HP lewat browser.

Env var:
  APP_PASSWORD      wajib. Login pakai username apa saja + password ini (HTTP Basic).
  ANTHROPIC_API_KEY opsional. Kalau ada, momen viral dipilih Claude.
  WHISPER_MODEL     default "base" (CPU server). Bisa "tiny" / "small".
  MAX_UPLOAD_MB     default 1500
  DATA_DIR          default ./jobs
  JOB_TTL_HOURS     default 6 (hasil dihapus otomatis setelah ini)
  YTDLP_COOKIES     opsional, path cookies.txt buat yt-dlp
"""
import base64
import json
import os
import queue
import re
import secrets
import shutil
import threading
import time
import uuid
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from starlette.routing import Route

from starlette.concurrency import run_in_threadpool

import clipper
import moments

APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "base")
MAX_UPLOAD = int(os.environ.get("MAX_UPLOAD_MB", "1500")) * 1024 * 1024
DATA_DIR = Path(os.environ.get("DATA_DIR", "jobs")).resolve()
TTL = float(os.environ.get("JOB_TTL_HOURS", "6")) * 3600
ALLOWED_EXT = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".mp3", ".wav", ".m4a"}
CLIP_FILE = re.compile(r"^\d{2}-[\w-]+\.(mp4|txt)$", re.UNICODE)

JOBS = {}
JOBS_LOCK = threading.Lock()
WORK_Q = queue.Queue()


# ---------- auth ----------
class BasicAuth(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if request.url.path == "/health":
            return PlainTextResponse("ok")
        if not APP_PASSWORD:
            return PlainTextResponse("Server belum siap: set env APP_PASSWORD dulu.", status_code=503)
        header = request.headers.get("authorization", "")
        if header.lower().startswith("basic "):
            try:
                _, _, pwd = base64.b64decode(header[6:]).decode("utf-8").partition(":")
                if secrets.compare_digest(pwd.encode(), APP_PASSWORD.encode()):
                    return await call_next(request)
            except Exception:  # noqa: BLE001
                pass
        return PlainTextResponse(
            "Login diperlukan", status_code=401,
            headers={"WWW-Authenticate": 'Basic realm="Auto Clipper"'},
        )


# ---------- pipeline ----------
def set_job(job, **kw):
    with JOBS_LOCK:
        job.update(kw)


def process(job):
    jdir = Path(job["dir"])
    p = job["params"]
    try:
        set_job(job, status="running", stage="Menyiapkan video", progress=3)
        if p["url"]:
            set_job(job, stage="Download video", progress=5)
            video = clipper.get_source(p["url"], jdir)
        else:
            video = Path(job["upload"])

        set_job(job, stage="Transkrip suara (bagian paling lama)", progress=15)
        segs = clipper.transcribe(video, jdir, WHISPER_MODEL, p["lang"] or None)
        if not segs:
            raise RuntimeError("Tidak ada suara yang terdeteksi di video.")

        set_job(job, stage="Cari momen terbaik", progress=60)
        moments = None
        if os.environ.get("ANTHROPIC_API_KEY"):
            moments = clipper.llm_moments(segs, p["n"], p["min_len"], p["max_len"], "claude-sonnet-5-5")
        if not moments:
            moments = clipper.heuristic_moments(segs, p["n"], p["min_len"], p["max_len"])
        if not moments:
            raise RuntimeError("Tidak ada momen yang cocok. Coba longgarin durasi min/max.")

        clips = []
        for i, m in enumerate(moments, 1):
            set_job(job, stage=f"Render klip {i} dari {len(moments)}",
                    progress=65 + int(33 * (i - 1) / len(moments)))
            f = clipper.render_clip(video, segs, m, i, jdir, p["mode"], p["subs"])
            clips.append({
                "file": f.name,
                "txt": f.with_suffix(".txt").name,
                "title": m.get("title", ""),
                "range": f"{clipper.fmt_ts(m['start'])}-{clipper.fmt_ts(m['end'])}",
            })
            set_job(job, clips=list(clips))
        # hapus video sumber supaya disk hemat
        for f in list(jdir.glob("source.*")) + list(jdir.glob("upload.*")):
            f.unlink(missing_ok=True)
        set_job(job, status="done", stage="Selesai", progress=100, finished=time.time())
    except SystemExit as e:  # clipper.run() / sys.exit(pesan)
        set_job(job, status="error", error=str(e.code)[-800:], finished=time.time())
    except Exception as e:  # noqa: BLE001
        set_job(job, status="error", error=f"{type(e).__name__}: {e}"[-800:], finished=time.time())


def worker():
    while True:
        job = WORK_Q.get()
        process(job)


def janitor():
    while True:
        time.sleep(600)
        now = time.time()
        with JOBS_LOCK:
            old = [k for k, j in JOBS.items() if now - j["created"] > TTL and j["status"] in ("done", "error")]
            for k in old:
                shutil.rmtree(JOBS[k]["dir"], ignore_errors=True)
                del JOBS[k]


@asynccontextmanager
async def lifespan(app):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for d in DATA_DIR.iterdir():  # sisa job dari restart sebelumnya sudah tidak terlacak
        shutil.rmtree(d, ignore_errors=True)
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=janitor, daemon=True).start()
    yield


# ---------- halaman ----------
STYLE = """
:root{color-scheme:dark light}
*{box-sizing:border-box}
body{font:16px/1.5 system-ui,sans-serif;margin:0;padding:16px;max-width:640px;margin-inline:auto;background:#0f1115;color:#e8eaed}
h1{font-size:1.4rem;margin:.2em 0 1em}
label{display:block;margin:.9em 0 .3em;font-weight:600}
input,select,button{width:100%;padding:12px;font-size:1rem;border-radius:10px;border:1px solid #3a3f4b;background:#1a1d24;color:inherit}
.row{display:grid;grid-template-columns:1fr 1fr;gap:10px}
button{background:#3b82f6;border:0;font-weight:700;margin-top:1.2em;cursor:pointer}
a.btn{display:inline-block;padding:8px 12px;border-radius:8px;background:#1f2937;color:#93c5fd;text-decoration:none;margin:4px 6px 0 0}
.card{background:#171a21;border:1px solid #2a2f3a;border-radius:12px;padding:12px;margin:12px 0}
.muted{color:#9aa0aa;font-size:.9rem}
.bar{height:10px;background:#242933;border-radius:6px;overflow:hidden;margin:10px 0}
.bar>div{height:100%;background:#3b82f6;width:0;transition:width .5s}
video{width:100%;max-height:60vh;border-radius:8px;background:#000}
.err{color:#fca5a5;white-space:pre-wrap}
.or{text-align:center;color:#9aa0aa;margin:.6em 0 0}
"""

INDEX = """<!doctype html><html lang="id"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Auto Clipper</title>
<style>%s</style></head><body>
<h1>Auto Clipper</h1>
<a class="btn" href="/moments">Mode Top 10 momen viral (tanpa download)</a>
<form method="post" action="/jobs" enctype="multipart/form-data">
<label>Upload video</label>
<input type="file" name="file" accept="video/*,audio/*">
<div class="or">atau</div>
<label>Link video</label>
<input type="url" name="url" placeholder="https://...">
<div class="muted">Link YouTube sering ditolak dari server. Kalau gagal, upload file langsung.</div>
<div class="row">
<div><label>Jumlah klip</label><input type="number" name="n" value="5" min="1" max="15"></div>
<div><label>Bahasa</label><select name="lang"><option value="id">Indonesia</option><option value="en">English</option><option value="">Auto</option></select></div>
</div>
<div class="row">
<div><label>Durasi min (dtk)</label><input type="number" name="min_len" value="25" min="10" max="90"></div>
<div><label>Durasi max (dtk)</label><input type="number" name="max_len" value="55" min="15" max="120"></div>
</div>
<label>Mode crop</label>
<select name="mode"><option value="crop">Crop tengah (penuh layar)</option><option value="blur">Video utuh + background blur</option></select>
<label><input type="checkbox" name="subs" value="1" checked style="width:auto;margin-right:8px">Subtitle otomatis</label>
<button type="submit">Mulai proses</button>
</form>
<p class="muted">Hasil dihapus otomatis setelah beberapa jam. Download klipnya langsung.</p>
</body></html>""" % STYLE

JOB_PAGE = """<!doctype html><html lang="id"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Proses klip</title>
<style>%s</style></head><body>
<h1>Proses klip</h1>
<div class="card"><div id="stage" class="muted">Memuat...</div>
<div class="bar"><div id="bar"></div></div><div id="err" class="err"></div></div>
<div id="clips"></div>
<a class="btn" id="zip" href="#" style="display:none">Download semua (ZIP)</a>
<a class="btn" href="/">Buat lagi</a>
<script>
const id=location.pathname.split('/').pop();
const shown=new Set();
function el(tag,props,kids){const e=document.createElement(tag);Object.assign(e,props||{});(kids||[]).forEach(k=>e.append(k));return e}
async function tick(){
  let d;
  try{const r=await fetch('/api/jobs/'+id);if(r.status===404){document.getElementById('stage').textContent='Job tidak ditemukan (mungkin sudah dihapus).';return}d=await r.json()}catch(e){setTimeout(tick,3000);return}
  const label={queued:'Antre',running:d.stage,done:'Selesai',error:'Gagal'}[d.status]||d.status;
  document.getElementById('stage').textContent=label+(d.status==='queued'&&d.position?' (antrean ke-'+d.position+')':'');
  document.getElementById('bar').style.width=d.progress+'%%';
  (d.clips||[]).forEach(c=>{
    if(shown.has(c.file))return;shown.add(c.file);
    const base='/jobs/'+id+'/files/';
    const v=el('video',{controls:true,preload:'metadata',src:base+encodeURIComponent(c.file)});v.setAttribute('playsinline','');
    document.getElementById('clips').append(el('div',{className:'card'},[
      el('strong',{textContent:c.title||c.file}),el('div',{className:'muted',textContent:'Asal: '+c.range}),v,
      el('a',{className:'btn',href:base+encodeURIComponent(c.file),textContent:'Download video',download:c.file}),
      el('a',{className:'btn',href:base+encodeURIComponent(c.txt),textContent:'Caption + hashtag'})]));
  });
  if(d.status==='error'){document.getElementById('err').textContent=d.error;return}
  if(d.status==='done'){const z=document.getElementById('zip');z.href='/jobs/'+id+'/zip';z.style.display='inline-block';return}
  setTimeout(tick,2000);
}
tick();
</script></body></html>""" % STYLE


async def index(request):
    return HTMLResponse(INDEX)


def to_int(v, default, lo, hi):
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


async def create_job(request):
    form = await request.form()
    url = (form.get("url") or "").strip()
    upload = form.get("file")
    has_file = upload is not None and hasattr(upload, "filename") and upload.filename
    if not has_file and not url:
        return PlainTextResponse("Upload file atau isi link dulu.", status_code=400)
    if url and not re.match(r"^https?://", url):
        return PlainTextResponse("Link harus diawali http:// atau https://", status_code=400)

    min_len = to_int(form.get("min_len"), 25, 10, 90)
    max_len = to_int(form.get("max_len"), 55, 15, 120)
    if max_len < min_len + 5:
        max_len = min_len + 5
    lang = (form.get("lang") or "").strip().lower()
    if lang and not re.fullmatch(r"[a-z]{2}", lang):
        lang = ""
    mode = form.get("mode") if form.get("mode") in ("crop", "blur") else "crop"
    params = {
        "url": "" if has_file else url,
        "n": to_int(form.get("n"), 5, 1, 15),
        "min_len": min_len, "max_len": max_len,
        "lang": lang, "mode": mode,
        "subs": form.get("subs") == "1",
    }

    jid = uuid.uuid4().hex
    jdir = DATA_DIR / jid
    jdir.mkdir(parents=True)
    job = {
        "id": jid, "dir": str(jdir), "params": params, "status": "queued",
        "stage": "Antre", "progress": 0, "clips": [], "error": "",
        "created": time.time(), "upload": "",
    }
    if has_file:
        ext = Path(upload.filename).suffix.lower()
        if ext not in ALLOWED_EXT:
            shutil.rmtree(jdir, ignore_errors=True)
            return PlainTextResponse("Format file tidak didukung.", status_code=400)
        dest = jdir / f"upload{ext}"
        size = 0
        with open(dest, "wb") as out:
            while True:
                chunk = await upload.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_UPLOAD:
                    out.close()
                    shutil.rmtree(jdir, ignore_errors=True)
                    return PlainTextResponse(f"File terlalu besar (maks {MAX_UPLOAD // 1024 // 1024} MB).", status_code=413)
                out.write(chunk)
        job["upload"] = str(dest)
    with JOBS_LOCK:
        JOBS[jid] = job
    WORK_Q.put(job)
    return RedirectResponse(f"/jobs/{jid}", status_code=303)


def get_job(jid):
    with JOBS_LOCK:
        return JOBS.get(jid)


async def job_page(request):
    if not get_job(request.path_params["jid"]):
        return PlainTextResponse("Job tidak ditemukan.", status_code=404)
    return HTMLResponse(JOB_PAGE)


async def job_status(request):
    job = get_job(request.path_params["jid"])
    if not job:
        return JSONResponse({"error": "not found"}, status_code=404)
    with JOBS_LOCK:
        pos = 0
        if job["status"] == "queued":
            order = list(WORK_Q.queue)
            pos = order.index(job) + 1 if job in order else 0
        data = {k: job[k] for k in ("status", "stage", "progress", "clips", "error")}
        data["position"] = pos
    return JSONResponse(data)


async def job_file(request):
    job = get_job(request.path_params["jid"])
    name = request.path_params["name"]
    if not job or not CLIP_FILE.match(name):
        return PlainTextResponse("Tidak ditemukan.", status_code=404)
    path = Path(job["dir"]) / name
    if not path.is_file():
        return PlainTextResponse("Tidak ditemukan.", status_code=404)
    return FileResponse(path, filename=name if name.endswith(".mp4") else None,
                        media_type="video/mp4" if name.endswith(".mp4") else "text/plain; charset=utf-8",
                        content_disposition_type="inline")


async def job_zip(request):
    job = get_job(request.path_params["jid"])
    if not job or job["status"] != "done":
        return PlainTextResponse("Belum selesai.", status_code=404)
    jdir = Path(job["dir"])
    zpath = jdir / "klip.zip"
    if not zpath.exists():
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED) as z:
            for f in sorted(jdir.iterdir()):
                if CLIP_FILE.match(f.name):
                    z.write(f, f.name)
    return FileResponse(zpath, filename="klip.zip", media_type="application/zip")


MOMENTS_PAGE = """<!doctype html><html lang="id"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Top momen viral</title>
<style>%s textarea{width:100%%;min-height:110px;padding:12px;font-size:1rem;border-radius:10px;border:1px solid #3a3f4b;background:#1a1d24;color:inherit}
.rank{display:inline-block;background:#3b82f6;color:#fff;border-radius:6px;padding:2px 8px;font-weight:700;margin-right:6px}
.tag{color:#93c5fd}.cap{background:#10131a;border-radius:8px;padding:8px;margin:6px 0;white-space:pre-wrap}
button.small{width:auto;padding:6px 12px;margin:4px 6px 0 0;font-size:.9rem}</style></head><body>
<h1>Top momen viral</h1>
<form id="f">
<label>Link YouTube</label>
<input type="url" id="url" placeholder="https://youtu.be/...">
<div class="muted">Kalau YouTube menolak, tempel transkripnya di bawah (format SRT/VTT, atau baris "mm:ss teks").</div>
<label>Transkrip manual (opsional)</label>
<textarea id="paste" placeholder="00:12 ternyata rahasianya adalah..."></textarea>
<div class="row">
<div><label>Jumlah momen</label><input type="number" id="n" value="10" min="3" max="15"></div>
<div><label>Bahasa video</label><select id="lang"><option value="id">Indonesia</option><option value="en">English</option></select></div>
</div>
<div class="row">
<div><label>Durasi min (dtk)</label><input type="number" id="min" value="20" min="10" max="90"></div>
<div><label>Durasi max (dtk)</label><input type="number" id="max" value="55" min="15" max="120"></div>
</div>
<button type="submit" id="go">Cari momen viral</button>
</form>
<div id="status" class="muted" style="margin-top:12px"></div>
<div id="out"></div>
<p><a class="btn" href="/">Mode potong video</a></p>
<script>
function el(tag,props,kids){const e=document.createElement(tag);Object.assign(e,props||{});(kids||[]).forEach(k=>e.append(k));return e}
async function copy(t,btn){try{await navigator.clipboard.writeText(t);const o=btn.textContent;btn.textContent='Tersalin';setTimeout(()=>btn.textContent=o,1200)}catch(e){prompt('Salin manual:',t)}}
document.getElementById('f').addEventListener('submit',async ev=>{
  ev.preventDefault();
  const st=document.getElementById('status'),out=document.getElementById('out'),go=document.getElementById('go');
  out.textContent='';st.textContent='Memproses... bisa sampai satu menit.';go.disabled=true;
  try{
    const r=await fetch('/api/moments',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
      url:document.getElementById('url').value.trim(),paste:document.getElementById('paste').value,
      n:+document.getElementById('n').value,lang:document.getElementById('lang').value,
      min_len:+document.getElementById('min').value,max_len:+document.getElementById('max').value})});
    const d=await r.json();
    if(!r.ok){st.textContent='';out.append(el('div',{className:'card err',textContent:d.error||'Gagal'}));return}
    st.textContent='Metode: '+d.engine+(d.notes.length?' | '+d.notes.join(' '):'');
    d.moments.forEach(m=>{
      const caption=m.caption+(m.hashtags.length?'\\n'+m.hashtags.join(' '):'');
      const kids=[
        el('div',{},[el('span',{className:'rank',textContent:'#'+m.rank}),el('strong',{textContent:m.start+' - '+m.end+'  ('+m.duration+' dtk)'})]),
        el('div',{textContent:m.title}),
        el('div',{className:'cap',textContent:caption}),
        el('div',{className:'muted',textContent:m.reason})];
      const cb=el('button',{className:'small',type:'button',textContent:'Salin caption'});cb.onclick=()=>copy(caption,cb);
      const row=el('div',{},[cb]);
      if(m.link)row.append(el('a',{className:'btn',href:m.link,target:'_blank',rel:'noopener',textContent:'Buka di menit ini'}));
      kids.push(row);
      out.append(el('div',{className:'card'},kids));
    });
  }catch(e){st.textContent='';out.append(el('div',{className:'card err',textContent:'Gagal terhubung ke server.'}))}
  finally{go.disabled=false}
});
</script></body></html>""" % STYLE


async def moments_page(request):
    return HTMLResponse(MOMENTS_PAGE)


async def moments_api(request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"error": "Permintaan tidak valid."}, status_code=400)
    url = str(body.get("url") or "").strip()
    paste = str(body.get("paste") or "")
    if not url and not paste.strip():
        return JSONResponse({"error": "Isi link YouTube atau tempel transkrip."}, status_code=400)
    if url and not re.match(r"^https?://", url):
        return JSONResponse({"error": "Link harus diawali http:// atau https://"}, status_code=400)
    n = to_int(body.get("n"), 10, 3, 15)
    min_len = to_int(body.get("min_len"), 20, 10, 90)
    max_len = max(to_int(body.get("max_len"), 55, 15, 120), min_len + 5)
    lang = str(body.get("lang") or "id")
    langs = [lang, "en"] if lang != "en" else ["en"]

    def work():
        segs = moments.parse_pasted(paste) if paste.strip() else moments.fetch_youtube_transcript(url, langs)
        if not segs:
            raise ValueError("Transkrip tidak terbaca. Cek formatnya (SRT/VTT atau baris 'mm:ss teks').")
        return moments.find_top(segs, n, min_len, max_len, url or None)

    try:
        result = await run_in_threadpool(work)
    except (ValueError, RuntimeError) as e:
        return JSONResponse({"error": str(e)}, status_code=422)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"Terjadi kesalahan: {type(e).__name__}"}, status_code=500)
    return JSONResponse(result)


routes = [
    Route("/", index),
    Route("/moments", moments_page),
    Route("/api/moments", moments_api, methods=["POST"]),
    Route("/jobs", create_job, methods=["POST"]),
    Route("/jobs/{jid}", job_page),
    Route("/api/jobs/{jid}", job_status),
    Route("/jobs/{jid}/files/{name}", job_file),
    Route("/jobs/{jid}/zip", job_zip),
]

app = Starlette(routes=routes, middleware=[Middleware(BasicAuth)], lifespan=lifespan)
