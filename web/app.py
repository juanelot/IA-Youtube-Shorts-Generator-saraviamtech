"""FastAPI server: submit a URL, watch progress, browse the rendered clips.

Run it:
    python -m web            (or: uvicorn web.app:app --port 8000)

One process serves everything — JSON API under /api, rendered files under
/files, and the single-page frontend at /. Progress reaches the browser over
Server-Sent Events, which ride plain HTTP and reconnect on their own.
"""
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Optional

# The pipeline logs arrows and box characters from a worker thread. On Windows
# the default console encoding is cp1252 and those writes raise, killing the
# job. Applied here too so `uvicorn web.app:app` is as safe as `python -m web`.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

from shorts_generator import runtime, workspace

from . import auth
from .jobs import JobStore
from .styles_api import router as styles_router

WEB_ROOT = Path(__file__).resolve().parent
STATIC_DIR = WEB_ROOT / "static"

# One worker by default. A machine with spare cores can raise it, but two jobs
# on the same source would race on the download cache, so the store still
# serialises anything sharing a video.
MAX_WORKERS = max(1, int(os.getenv("SHORTS_MAX_WORKERS", "1")))

app = FastAPI(title="AI Shorts Generator", version="1.0.0")
store = JobStore(max_workers=MAX_WORKERS)


@app.middleware("http")
async def require_login(request: Request, call_next):
    """Gate everything behind a session when auth is enabled."""
    if not auth.config.enabled or auth.is_public(request.url.path):
        return await call_next(request)

    if request.session.get(auth.SESSION_KEY):
        return await call_next(request)

    # An API call gets a status it can act on; a browser gets the login page.
    if request.url.path.startswith(("/api/", "/files/")):
        return JSONResponse({"detail": "authentication required"}, status_code=401)
    return RedirectResponse("/login", status_code=303)


# Registered AFTER require_login on purpose. add_middleware() inserts at the
# front of the stack, so the last one added is the OUTERMOST — and the session
# has to be decoded before require_login reads request.session. With the two
# swapped, request.session raises "SessionMiddleware must be installed" and every
# protected page answers 500.
#
# That failure only appears once a password is configured: with auth disabled
# require_login returns on its first line and never touches the session, so a
# local run without SHORTS_PASSWORD_HASH looks perfectly healthy. Covered by
# scripts/test_web.py so it cannot come back.
app.add_middleware(
    SessionMiddleware,
    secret_key=auth.config.secret_key,
    session_cookie="shorts_session",
    https_only=auth.config.cookie_secure,
    same_site="lax",
    max_age=60 * 60 * 24 * 30,
)


class LoginRequest(BaseModel):
    username: str
    password: str


@app.post("/api/login")
def login(request: Request, credentials: LoginRequest) -> dict:
    if not auth.config.enabled:
        return {"ok": True, "auth": "disabled"}
    if auth.config.misconfigured:
        raise HTTPException(
            status_code=500,
            detail="Login is enabled but no password is configured. Set "
                   "SHORTS_PASSWORD_HASH (or SHORTS_PASSWORD) on the server.",
        )
    if not auth.config.check(credentials.username, credentials.password):
        raise HTTPException(status_code=401, detail="Usuario o contraseña incorrectos")
    request.session[auth.SESSION_KEY] = auth.config.username
    return {"ok": True, "user": auth.config.username}


@app.get("/logout", include_in_schema=False)
@app.post("/api/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


@app.get("/login", include_in_schema=False)
def login_page(request: Request):
    if not auth.config.enabled or request.session.get(auth.SESSION_KEY):
        return RedirectResponse("/", status_code=303)
    page = STATIC_DIR / "login.html"
    if not page.is_file():
        raise HTTPException(status_code=500, detail="login page missing")
    return FileResponse(page)


@app.get("/api/session")
def session_info(request: Request) -> dict:
    return {
        "auth_enabled": auth.config.enabled,
        "user": request.session.get(auth.SESSION_KEY),
    }


class JobRequest(BaseModel):
    url: str = Field(..., description="YouTube URL, file:// URL, or local path")
    num_clips: int = Field(3, ge=1, le=20)
    aspect_ratio: str = Field("9:16")
    download_format: str = Field("720")
    language: Optional[str] = None
    translate: Optional[str] = None
    clip_duration: Optional[str] = None
    output_height: Optional[int] = Field(None, ge=240, le=2160)
    llm_provider: Optional[str] = None
    llm_model: Optional[str] = None
    preset: Optional[str] = None
    style: Optional[dict] = None


class RerenderRequest(BaseModel):
    """Re-render existing clips with a new style and/or new trim boundaries."""
    clip_ids: Optional[list[str]] = None
    preset: Optional[str] = None
    style: Optional[dict] = None
    start_time: Optional[float] = Field(None, ge=0)
    end_time: Optional[float] = Field(None, ge=0)
    output_height: Optional[int] = Field(None, ge=240, le=2160)


@app.get("/api/health")
def health() -> dict:
    """Environment readiness — the same checks scripts/doctor.py runs."""
    ffmpeg = runtime.find_binary("ffmpeg")
    catalog = runtime.font_catalog()
    # The reframe cannot run without the detector, so a missing model is not
    # "degraded" — every clip would fail. It belongs in ok.
    face_model = runtime.has_model()
    return {
        "ok": bool(ffmpeg) and face_model,
        "os": runtime.os_key(),
        "ffmpeg": ffmpeg,
        "ffprobe": runtime.find_binary("ffprobe"),
        "output_root": str(workspace.output_root()),
        "face_tracking": face_model,
        "fonts": {
            "portable": len(catalog["portable"]),
            "families": [f["key"] for f in catalog["families"] if f["available"]],
        },
    }


@app.get("/api/fonts")
def fonts() -> dict:
    return runtime.font_catalog()


@app.get("/api/models")
def models() -> dict:
    """Providers usable on this machine, plus the environment default."""
    from shorts_generator import config
    from shorts_generator.local.llm import KNOWN_MODELS, active_model

    available = []
    if config.OPENAI_API_KEY:
        available.append("openai")
    if config.GEMINI_API_KEY:
        available.append("gemini")
    return {
        "default_provider": config.LLM_PROVIDER,
        "default_model": active_model(),
        "available_providers": available,
        "models": KNOWN_MODELS,
    }


UPLOAD_EXTENSIONS = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".mp3", ".m4a", ".wav"}
MAX_UPLOAD_BYTES = int(os.getenv("SHORTS_MAX_UPLOAD_MB", "4096")) * 1024 * 1024


@app.post("/api/upload")
async def upload_source(file: UploadFile = File(...)) -> dict:
    """Accept a video upload and return a path usable as a job's ``url``.

    This is not a convenience feature. YouTube frequently blocks datacenter IPs,
    so on a VPS ``yt-dlp`` can fail for reasons no amount of retrying fixes —
    uploading the file is the reliable path in.
    """
    name = Path(file.filename or "upload").name
    extension = Path(name).suffix.lower()
    if extension not in UPLOAD_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"unsupported file type '{extension}' — accepted: "
                   + ", ".join(sorted(UPLOAD_EXTENSIONS)),
        )

    uploads = workspace.output_root() / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    stem = workspace.safe_stem(Path(name).stem, "upload")
    target = uploads / f"{stem}_{workspace.new_clip_id()}{extension}"

    written = 0
    try:
        with open(target, "wb") as sink:
            while chunk := await file.read(1024 * 1024):
                written += len(chunk)
                if written > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"file exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit",
                    )
                sink.write(chunk)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    finally:
        await file.close()

    if written == 0:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="the uploaded file was empty")

    return {
        "path": str(target),
        "name": name,
        "size": written,
        "duration": runtime.probe_duration(str(target)),
    }


@app.post("/api/jobs")
def create_job(request: JobRequest) -> dict:
    if not request.url.strip():
        raise HTTPException(status_code=400, detail="url is required")
    job = store.submit(request.model_dump())
    return {"job_id": job.id, "status": job.status}


@app.get("/api/jobs/{job_id}/clips")
def job_clips(job_id: str) -> dict:
    """Current rendered clips for a job, straight from clips.json.

    This is the source of truth for *files on disk*: a re-render writes a new
    version into the manifest, while the original job.json still records the
    result of its own run.
    """
    from shorts_generator.subtitles import SubtitleStyle, describe_style

    manifest = workspace.read_json(workspace.job_dir(job_id, create=False) / "clips.json")
    if not isinstance(manifest, dict):
        raise HTTPException(status_code=404, detail=f"job {job_id} has no rendered clips")
    manifest.setdefault("job_id", job_id)
    # Manifests written before styles existed carry no style — report the
    # defaults they were actually rendered with rather than omitting the key.
    manifest["style"] = describe_style(SubtitleStyle.from_dict(manifest.get("style")))
    return manifest


@app.post("/api/jobs/{job_id}/rerender")
def rerender_job(job_id: str, request: RerenderRequest) -> dict:
    """Re-render clips of a finished job — no download, transcription or LLM."""
    manifest = workspace.read_json(workspace.job_dir(job_id, create=False) / "clips.json")
    if not isinstance(manifest, dict):
        raise HTTPException(status_code=404, detail=f"job {job_id} has no rendered clips")
    job = store.submit_rerender(job_id, request.model_dump(exclude_none=True))
    return {"job_id": job.id, "status": job.status, "rerender_of": job_id}


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> dict:
    """Stop a running job at its next checkpoint (between stages, or every 30
    rendered frames). Clips already finished are kept."""
    if not store.cancel(job_id):
        raise HTTPException(status_code=409, detail="job is not running")
    return {"job_id": job_id, "cancelling": True}


@app.get("/api/jobs")
def list_jobs(limit: int = 50) -> dict:
    return {"jobs": store.history(limit=limit)}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    snapshot = store.get_snapshot(job_id)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="job not found")
    return snapshot


@app.get("/api/jobs/{job_id}/events")
async def job_events(job_id: str, request: Request) -> StreamingResponse:
    """Server-Sent Events stream. Supports Last-Event-ID replay on reconnect."""
    job = store.get(job_id)
    if job is None:
        if store.get_snapshot(job_id) is None:
            raise HTTPException(status_code=404, detail="job not found")

    try:
        last_id = int(request.headers.get("last-event-id", 0))
    except ValueError:
        last_id = 0

    async def stream():
        nonlocal last_id
        # Tell proxies not to buffer; without this SSE can stall behind nginx.
        yield ": stream open\n\n"
        while True:
            if await request.is_disconnected():
                break

            live = store.get(job_id)
            if live is None:
                snapshot = store.get_snapshot(job_id)
                payload = json.dumps({"stage": "finished", "status": snapshot.get("status", "done")
                                      if snapshot else "unknown"})
                yield f"event: state\ndata: {payload}\n\n"
                break

            for event in live.events_since(last_id):
                last_id = event["id"]
                yield f"id: {event['id']}\nevent: progress\ndata: {json.dumps(event)}\n\n"

            if live.status in ("done", "failed", "cancelled"):
                snapshot = store.get_snapshot(job_id)
                yield f"event: state\ndata: {json.dumps(snapshot)}\n\n"
                break

            await asyncio.sleep(0.3)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


app.include_router(styles_router)


# ── static: rendered files, then the SPA ─────────────────────────────────────

def _mount_static() -> None:
    output_root = workspace.output_root()
    output_root.mkdir(parents=True, exist_ok=True)
    app.mount("/files", StaticFiles(directory=str(output_root)), name="files")
    if STATIC_DIR.is_dir():
        app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="spa")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    index_file = STATIC_DIR / "index.html"
    if not index_file.is_file():
        raise HTTPException(status_code=500, detail=f"frontend not found at {index_file}")
    return FileResponse(index_file)


_mount_static()
