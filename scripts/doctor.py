"""Check that this machine can run the local pipeline.

Run it after cloning on a new laptop or before deploying to the VPS:

    python scripts/doctor.py

Exits non-zero if anything required is missing, so it can gate a Docker build
or a CI step.
"""
import importlib.util
import os
import platform
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

OK, WARN, FAIL = "ok  ", "warn", "FAIL"
_results = []


def report(level: str, item: str, detail: str = "") -> None:
    _results.append(level)
    print(f"  [{level}] {item}" + (f" — {detail}" if detail else ""))


def check_python() -> None:
    print("\nPython")
    version = sys.version_info
    detail = f"{version.major}.{version.minor}.{version.micro} on {platform.system()} {platform.machine()}"
    if version >= (3, 10):
        report(OK, "interpreter", detail)
    else:
        report(FAIL, "interpreter", f"{detail} — 3.10+ required")


def check_packages() -> None:
    print("\nPackages")
    required = {
        "dotenv": "python-dotenv",
        "requests": "requests",
        "cv2": "opencv-python",
        "PIL": "Pillow",
        "numpy": "numpy",
        "yt_dlp": "yt-dlp",
        "faster_whisper": "faster-whisper",
    }
    optional = {"openai": "openai", "google.genai": "google-genai", "imageio_ffmpeg": "imageio-ffmpeg"}

    for module, package in required.items():
        found = importlib.util.find_spec(module) is not None
        report(OK if found else FAIL, package, "" if found else "pip install -r requirements-local.txt")
    for module, package in optional.items():
        found = importlib.util.find_spec(module) is not None
        report(OK if found else WARN, package, "" if found else "optional")


def check_binaries() -> None:
    print("\nExternal binaries")
    from shorts_generator import runtime

    ffmpeg = runtime.find_binary("ffmpeg")
    report(OK if ffmpeg else FAIL, "ffmpeg", ffmpeg or "not found — see requirements-local.txt")
    ffprobe = runtime.find_binary("ffprobe")
    report(OK if ffprobe else WARN, "ffprobe", ffprobe or "not found — duration clamping will be skipped")


def check_fonts() -> None:
    print("\nFonts")
    from shorts_generator import runtime

    catalog = runtime.font_catalog()
    portable = catalog["portable"]
    if portable:
        report(OK, f"{len(portable)} portable font(s)", catalog["bundled_dir"])
    else:
        report(WARN, "no portable fonts", "run python scripts/fetch_fonts.py — presets will not survive a move to another OS")

    for family in catalog["families"]:
        if not family["available"]:
            report(FAIL, f"family {family['key']}", "no usable font file")
        elif family["portable"]:
            report(OK, f"family {family['key']}", Path(family["resolved_path"]).name)
        else:
            report(WARN, f"family {family['key']}",
                   f"{Path(family['resolved_path']).name} (system font — not portable)")


def check_models() -> None:
    print("\nFace tracking")
    from shorts_generator import runtime

    try:
        path = runtime.resolve_model()
        report(OK, "detector model", Path(path).name)
    except RuntimeError as exc:
        report(FAIL, "detector model", str(exc).splitlines()[0] + " — run python scripts/fetch_models.py")
        return

    # Loading it is the check that matters: the file can be present and still be
    # a Git LFS pointer, which fails only when OpenCV tries to parse the graph.
    try:
        import cv2  # type: ignore

        cv2.FaceDetectorYN.create(path, "", (320, 320), 0.6, 0.3, 50)
        report(OK, "YuNet loads", f"opencv {cv2.__version__}")
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        report(FAIL, "YuNet loads", str(exc).splitlines()[0])


def check_config() -> None:
    print("\nConfiguration")
    from shorts_generator import config, workspace

    root = workspace.output_root()
    try:
        workspace.cache_dir()
        workspace.jobs_dir()
        report(OK, "output directory", str(root))
    except OSError as exc:
        report(FAIL, "output directory", f"{root} — {exc}")

    provider = config.LLM_PROVIDER
    if provider == "openai":
        has_key = bool(config.OPENAI_API_KEY)
        report(OK if has_key else FAIL, f"LLM_PROVIDER=openai ({config.OPENAI_MODEL})",
               "" if has_key else "OPENAI_API_KEY is not set")
    elif provider == "gemini":
        has_key = bool(config.GEMINI_API_KEY)
        report(OK if has_key else FAIL, f"LLM_PROVIDER=gemini ({config.GEMINI_MODEL})",
               "" if has_key else "GEMINI_API_KEY is not set")
    else:
        report(FAIL, "LLM_PROVIDER", f"{provider!r} is not 'openai' or 'gemini'")

    report(OK if config.MUAPI_API_KEY else WARN, "MUAPI_API_KEY",
           "" if config.MUAPI_API_KEY else "not set — --mode api unavailable (local mode does not need it)")
    report(OK, "whisper", f"model={config.LOCAL_WHISPER_MODEL} device={config.LOCAL_WHISPER_DEVICE}")


def main() -> int:
    print(f"shorts-generator doctor — {platform.platform()}")
    check_python()
    check_packages()
    check_binaries()
    check_fonts()
    check_models()
    check_config()

    failures = _results.count(FAIL)
    warnings = _results.count(WARN)
    print(f"\n{len(_results)} checks — {failures} failed, {warnings} warnings")
    if failures:
        print("Fix the FAIL items above before running the pipeline.")
        return 1
    print("Ready to run: python main.py \"<url>\" --mode local")
    return 0


if __name__ == "__main__":
    sys.exit(main())
