"""``python -m web`` — start the server with sensible local defaults.

Works the same on Windows, macOS and Linux. In Docker, bind 0.0.0.0.
"""
import argparse
import os
import sys
import webbrowser
from pathlib import Path

# Windows consoles default to cp1252, which cannot encode the arrows and box
# characters this and the pipeline print. Same guard main.py uses.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> int:
    parser = argparse.ArgumentParser(description="AI Shorts Generator — web UI")
    parser.add_argument("--host", default=os.getenv("SHORTS_HOST", "127.0.0.1"),
                        help="bind address (use 0.0.0.0 in Docker / on a VPS)")
    parser.add_argument("--port", type=int, default=int(os.getenv("SHORTS_PORT", "8000")))
    parser.add_argument("--reload", action="store_true", help="auto-reload on code changes (development)")
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser window")
    args = parser.parse_args()

    try:
        import uvicorn
    except ImportError:
        print("uvicorn is not installed. Run:\n    pip install -r requirements-web.txt", file=sys.stderr)
        return 1

    from shorts_generator import runtime

    if not runtime.find_binary("ffmpeg"):
        print("WARNING: ffmpeg was not found — jobs will fail. Run scripts/doctor.py for details.",
              file=sys.stderr)

    url = f"http://{'localhost' if args.host in ('0.0.0.0', '127.0.0.1') else args.host}:{args.port}"
    print(f"AI Shorts Generator → {url}")
    if not args.no_browser and args.host in ("127.0.0.1", "localhost"):
        try:
            webbrowser.open(url)
        except Exception:
            pass

    uvicorn.run("web.app:app", host=args.host, port=args.port, reload=args.reload, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
