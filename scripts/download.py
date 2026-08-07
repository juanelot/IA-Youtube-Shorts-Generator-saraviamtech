"""Download a video on this machine, ready to upload to the server.

YouTube challenges datacenter IPs, so a link that fails on the VPS downloads
fine from a home connection. This is the other half of the "Subir archivo" tab:
run it here, then drag the result into the web UI.

    python scripts/download.py "https://www.youtube.com/watch?v=..."
    python scripts/download.py "URL" --quality 720
    python scripts/download.py "URL" --out D:\\videos
    python scripts/download.py "URL" --info      # duration and size, no download

1080p is the default on purpose. The server crops 9:16 out of the middle and
scales to 1080x1920, so a 1080p source is upscaled far less than a 720p one and
the clips come out visibly sharper.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from shorts_generator.local.downloader import (  # noqa: E402
    _format_for,
    _import_ytdlp,
    download_youtube_local,
)

DEFAULT_DIR = Path(__file__).resolve().parent.parent / "downloads"


def human(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.0f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def show_info(url: str, quality: str) -> int:
    yt_dlp = _import_ytdlp()
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True,
                           "format": _format_for(quality)}) as ydl:
        info = ydl.extract_info(url, download=False)

    minutes, seconds = divmod(int(info.get("duration") or 0), 60)
    size = info.get("filesize_approx") or info.get("filesize") or 0
    print(f"\n  {info.get('title', '(sin título)')}")
    print(f"  canal      {info.get('uploader', '?')}")
    print(f"  duración   {minutes}:{seconds:02d}")
    if size:
        print(f"  descarga   ~{human(size)} a {quality}p")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Download a video locally so it can be uploaded to the server")
    parser.add_argument("url", help="YouTube URL")
    parser.add_argument("--quality", default="1080",
                        help="max source height: 2160 / 1440 / 1080 / 720 (default 1080)")
    parser.add_argument("--out", default=None,
                        help=f"destination folder (default {DEFAULT_DIR})")
    parser.add_argument("--info", action="store_true",
                        help="print duration and approximate size, download nothing")
    args = parser.parse_args()

    if args.info:
        return show_info(args.url, args.quality)

    target = Path(args.out).expanduser() if args.out else DEFAULT_DIR
    target.mkdir(parents=True, exist_ok=True)

    last = [-1]

    def progress(percent: float, message: str) -> None:
        # One line per 5% instead of per chunk, so a long download does not
        # scroll hundreds of lines past whatever else is on screen.
        step = int(percent // 5)
        if step != last[0]:
            last[0] = step
            print(f"  {message}", flush=True)

    try:
        path = download_youtube_local(args.url, fmt=args.quality,
                                      out_dir=str(target), on_progress=progress)
    except RuntimeError as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 1

    size = Path(path).stat().st_size
    print(f"\nListo: {path}  ({human(size)})")
    print("Súbelo en la pestaña «Subir archivo» de la app.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
