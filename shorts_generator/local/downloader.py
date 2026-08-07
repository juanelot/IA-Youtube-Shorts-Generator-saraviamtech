"""Local YouTube download via yt-dlp.

Returns a local mp4 path so the rest of the local pipeline can read it
directly off disk.
"""
import os
import re
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
from typing import Callable, Optional

from ..workspace import cache_dir, find_cached_source


def _import_ytdlp():
    try:
        import yt_dlp  # type: ignore
    except ImportError as e:
        raise RuntimeError(
            "yt-dlp is required for --mode local. Install it with:\n"
            "    pip install -r requirements-local.txt"
        ) from e
    return yt_dlp


# YouTube challenges requests from datacenter IP ranges, which is every VPS.
# Cookies from a signed-in browser get past it for a few weeks at a time.
COOKIE_FILE_ENV = "YTDLP_COOKIES"
COOKIE_BROWSER_ENV = "YTDLP_COOKIES_FROM_BROWSER"

_BOT_CHECK_MARKERS = (
    "sign in to confirm",
    "not a bot",
    "confirm your age",
    "this content isn't available",
)


def cookie_options() -> dict:
    """yt-dlp cookie settings from the environment.

    ``YTDLP_COOKIES`` is a path to a Netscape cookies.txt — the form that works
    on a server, where there is no browser to read from. ``YTDLP_COOKIES_FROM_BROWSER``
    ("chrome", "firefox:default") is for a local run on a desktop.

    A path that does not exist is reported rather than ignored silently: a typo
    in a compose file would otherwise look exactly like the block it was meant
    to solve.
    """
    options: dict = {}

    cookie_file = os.getenv(COOKIE_FILE_ENV, "").strip().strip('"')
    if cookie_file:
        path = Path(cookie_file).expanduser()
        if path.is_file():
            options["cookiefile"] = str(path)
        else:
            print(f"[download/local] {COOKIE_FILE_ENV}={path} does not exist — ignoring", flush=True)

    browser = os.getenv(COOKIE_BROWSER_ENV, "").strip()
    if browser and "cookiefile" not in options:
        # yt-dlp wants a tuple: (browser, profile, keyring, container).
        options["cookiesfrombrowser"] = tuple(browser.split(":"))

    return options


def _is_bot_check(message: str) -> bool:
    lowered = message.lower()
    return any(marker in lowered for marker in _BOT_CHECK_MARKERS)


def _format_for(fmt: str) -> str:
    """Map our '720' / '1080' shorthand to a yt-dlp format selector."""
    try:
        height = int(fmt)
    except ValueError:
        height = 720
    return (
        f"bestvideo[height<={height}][ext=mp4]+bestaudio[ext=m4a]/"
        f"best[height<={height}][ext=mp4]/best"
    )


def _extract_youtube_video_id(source: str) -> Optional[str]:
    """Best-effort extraction of a YouTube video id from a URL."""
    parsed = urlparse(source)
    host = (parsed.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]

    if host in ("youtu.be", "www.youtu.be"):
        video_id = parsed.path.lstrip("/").split("/", 1)[0]
        return video_id or None

    if "youtube.com" in host:
        if parsed.path.startswith("/watch"):
            qs = parse_qs(parsed.query)
            video_id = qs.get("v", [""])[0]
            return video_id or None
        match = re.search(r"/(?:shorts|embed|live)/([^/?#&]+)", parsed.path)
        if match:
            return match.group(1)

    return None


def _resolve_local_path(source: str) -> Optional[str]:
    """Return a local filesystem path if the input already points at one."""
    parsed = urlparse(source)
    if parsed.scheme == "file":
        raw_path = unquote(parsed.path)
        if parsed.netloc and parsed.netloc not in ("", "localhost"):
            raw_path = f"//{parsed.netloc}{raw_path}"
        candidate = Path(raw_path).expanduser()
        if candidate.exists() and candidate.is_file():
            return str(candidate.resolve())
        raise RuntimeError(f"Local file URL does not exist: {source}")

    if parsed.scheme in ("http", "https"):
        return None

    candidate = Path(source).expanduser()
    if candidate.exists() and candidate.is_file():
        return str(candidate.resolve())

    if any(sep in source for sep in (os.sep, "/")) or source.startswith("~") or source.startswith("."):
        raise RuntimeError(f"Local file path does not exist: {source}")

    return None


def download_youtube_local(
    video_url: str,
    fmt: str = "720",
    out_dir: Optional[str] = None,
    on_progress: Optional[Callable[[float, str], None]] = None,
) -> str:
    """Download a remote URL or return a local file path unchanged.

    Downloads land in the shared cache dir (not a job dir) so re-running the
    pipeline on the same video never downloads twice. ``on_progress`` receives
    (percent 0-100, message) if supplied.
    """
    local_path = _resolve_local_path(video_url)
    if local_path:
        print(f"[download/local] using local file: {local_path}", flush=True)
        return local_path

    yt_dlp = _import_ytdlp()
    target_dir = Path(out_dir) if out_dir else cache_dir()
    target_dir.mkdir(parents=True, exist_ok=True)

    video_id = _extract_youtube_video_id(video_url)
    if video_id:
        cached = find_cached_source(video_id)
        if cached:
            print(f"[download/local] reusing cached download: {cached}", flush=True)
            return str(cached)

    print(f"[download/local] {video_url} @ {fmt}p → {target_dir}/", flush=True)
    ydl_opts = {
        "format": _format_for(fmt),
        "outtmpl": str(target_dir / "source_%(id)s.%(ext)s"),
        "merge_output_format": "mp4",
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
    }
    if on_progress is not None:
        ydl_opts["progress_hooks"] = [_progress_hook(on_progress)]

    cookies = cookie_options()
    if cookies:
        ydl_opts.update(cookies)
        print(f"[download/local] using cookies from {list(cookies)[0]}", flush=True)

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(video_url, download=True)
            path = ydl.prepare_filename(info)
            # merge_output_format may rename the extension after merge
            if not os.path.exists(path):
                stem, _ = os.path.splitext(path)
                for ext in (".mp4", ".mkv", ".webm"):
                    if os.path.exists(stem + ext):
                        path = stem + ext
                        break
    except Exception as exc:
        # yt-dlp's own message points at two wiki pages and never mentions the
        # actual cause, which is where the request came from. Say it plainly.
        if _is_bot_check(str(exc)):
            already_tried = " Las cookies configuradas no bastaron." if cookies else ""
            raise RuntimeError(
                "YouTube pidió verificación humana para esta descarga." + already_tried + "\n"
                "Es el bloqueo habitual a las IPs de centro de datos: el mismo enlace "
                "funciona desde una conexión doméstica, así que reintentar no ayuda.\n"
                "Opciones, de menos a más esfuerzo:\n"
                "  1. Pestaña «Subir archivo»: descarga el vídeo en tu equipo y súbelo. "
                "Siempre funciona y no depende de nada externo.\n"
                f"  2. Exporta las cookies de YouTube de tu navegador a un cookies.txt, "
                f"móntalo en el servidor y apunta {COOKIE_FILE_ENV} a su ruta. "
                "Caducan cada pocas semanas y hay que renovarlas.\n"
                "  3. Un proxy residencial de pago."
            ) from exc
        raise

    if not os.path.exists(path):
        raise RuntimeError(f"yt-dlp reported success but no file was written for {video_url}")

    print(f"[download/local] ready: {path}", flush=True)
    return path


def _progress_hook(on_progress: Callable[[float, str], None]):
    """Adapt yt-dlp's progress dict to a simple (percent, message) callback."""
    def hook(status: dict) -> None:
        if status.get("status") == "downloading":
            total = status.get("total_bytes") or status.get("total_bytes_estimate") or 0
            done = status.get("downloaded_bytes") or 0
            percent = (done / total * 100.0) if total else 0.0
            speed = status.get("speed") or 0
            message = f"downloading {percent:.0f}%" + (f" at {speed / 1_000_000:.1f} MB/s" if speed else "")
            on_progress(percent, message)
        elif status.get("status") == "finished":
            on_progress(100.0, "download finished, merging")
    return hook
