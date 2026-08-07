"""Cross-platform runtime helpers: external binaries and fonts.

Everything here has to work identically on Windows, macOS and Linux, because the
same code runs on a laptop and on a Linux VPS. Two things differ per OS and are
centralised here so no other module has to care:

  * **ffmpeg / ffprobe** — resolved from an env var, then PATH, then the
    ``imageio-ffmpeg`` wheel, then the usual install locations per OS.
  * **fonts** — a logical family name (``"impact"``) resolves to a real file.
    Bundled fonts in ``fonts/`` win over system fonts so a style preset renders
    the same on every machine; system fonts are the fallback and are flagged as
    machine-specific.
"""
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence

PACKAGE_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_ROOT.parent
BUNDLED_FONTS_DIR = PROJECT_ROOT / "fonts"
BUNDLED_MODELS_DIR = PROJECT_ROOT / "models"

# sys.platform is "win32" / "darwin" / "linux" (also "freebsd*", treated as linux)
_OS_KEY = "win32" if sys.platform.startswith("win") else ("darwin" if sys.platform == "darwin" else "linux")


def os_key() -> str:
    """Normalised OS key: 'win32' | 'darwin' | 'linux'."""
    return _OS_KEY


# ── external binaries ────────────────────────────────────────────────────────

_BINARY_HINTS: Dict[str, Dict[str, Sequence[str]]] = {
    "ffmpeg": {
        "win32": (
            r"C:\ffmpeg\bin\ffmpeg.exe",
            r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
        ),
        "darwin": (
            "/opt/homebrew/bin/ffmpeg",   # Apple Silicon Homebrew
            "/usr/local/bin/ffmpeg",      # Intel Homebrew / manual
            "/opt/local/bin/ffmpeg",      # MacPorts
        ),
        "linux": (
            "/usr/bin/ffmpeg",
            "/usr/local/bin/ffmpeg",
            "/snap/bin/ffmpeg",
        ),
    },
    "ffprobe": {
        "win32": (
            r"C:\ffmpeg\bin\ffprobe.exe",
            r"C:\Program Files\ffmpeg\bin\ffprobe.exe",
        ),
        "darwin": (
            "/opt/homebrew/bin/ffprobe",
            "/usr/local/bin/ffprobe",
            "/opt/local/bin/ffprobe",
        ),
        "linux": (
            "/usr/bin/ffprobe",
            "/usr/local/bin/ffprobe",
            "/snap/bin/ffprobe",
        ),
    },
}

_ENV_OVERRIDES = {"ffmpeg": ("FFMPEG_BINARY", "FFMPEG_PATH"), "ffprobe": ("FFPROBE_BINARY", "FFPROBE_PATH")}

_binary_cache: Dict[str, str] = {}


def _from_imageio(name: str) -> Optional[str]:
    """imageio-ffmpeg ships a static ffmpeg wheel — a valid last resort."""
    if name != "ffmpeg":
        return None
    try:
        import imageio_ffmpeg  # type: ignore

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        return exe if exe and os.path.exists(exe) else None
    except Exception:
        return None


def find_binary(name: str) -> Optional[str]:
    """Locate ffmpeg/ffprobe across platforms. Returns None if unavailable."""
    if name in _binary_cache:
        return _binary_cache[name]

    for var in _ENV_OVERRIDES.get(name, ()):
        override = os.getenv(var, "").strip().strip('"')
        if override:
            # Accept either the binary itself or the directory containing it.
            candidate = Path(override)
            if candidate.is_dir():
                candidate = candidate / (name + (".exe" if _OS_KEY == "win32" else ""))
            if candidate.exists():
                _binary_cache[name] = str(candidate)
                return _binary_cache[name]

    on_path = shutil.which(name)
    if on_path:
        _binary_cache[name] = on_path
        return on_path

    for hint in _BINARY_HINTS.get(name, {}).get(_OS_KEY, ()):
        if os.path.exists(hint):
            _binary_cache[name] = hint
            return hint

    bundled = _from_imageio(name)
    if bundled:
        _binary_cache[name] = bundled
        return bundled

    return None


def _install_hint() -> str:
    return {
        "win32": "winget install Gyan.FFmpeg   (or download from https://ffmpeg.org and add it to PATH)",
        "darwin": "brew install ffmpeg",
        "linux": "sudo apt install ffmpeg   (Debian/Ubuntu)  |  sudo dnf install ffmpeg  (Fedora)",
    }[_OS_KEY]


def require_binary(name: str) -> str:
    """Return the binary path or raise with an OS-appropriate install hint."""
    found = find_binary(name)
    if not found:
        env_var = _ENV_OVERRIDES.get(name, ("FFMPEG_BINARY",))[0]
        raise RuntimeError(
            f"{name} was not found on this system ({_OS_KEY}).\n"
            f"Install it with:  {_install_hint()}\n"
            f"Or point {env_var} at the executable in your .env file."
        )
    return found


def ffmpeg_path() -> str:
    return require_binary("ffmpeg")


def ffprobe_path() -> str:
    return require_binary("ffprobe")


def preflight(require_ffprobe: bool = False) -> Dict[str, str]:
    """Verify external tooling before a long job. Raises on the first problem."""
    found = {"ffmpeg": ffmpeg_path()}
    if require_ffprobe:
        found["ffprobe"] = ffprobe_path()
    return found


def run_ffmpeg(args: Sequence[str], *, label: str = "ffmpeg") -> None:
    """Run ffmpeg with the resolved binary, surfacing stderr when it fails.

    The old code called ``subprocess.run(["ffmpeg", ...], check=True)``, which on
    failure raised a CalledProcessError carrying no ffmpeg output at all.
    """
    cmd = [ffmpeg_path(), *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        tail = "\n".join(stderr.splitlines()[-15:]) if stderr else "(no stderr captured)"
        raise RuntimeError(f"{label} failed (exit {proc.returncode}):\n{tail}")


def probe_duration(media_path: str) -> Optional[float]:
    """Return media duration in seconds via ffprobe, or None if unavailable."""
    probe = find_binary("ffprobe")
    if not probe:
        return None
    try:
        proc = subprocess.run(
            [probe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", media_path],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if proc.returncode != 0:
            return None
        value = (proc.stdout or "").strip()
        return float(value) if value and value != "N/A" else None
    except (ValueError, OSError):
        return None


# ── fonts ────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class FontFamily:
    """A logical font family with a bundled file and per-OS system fallbacks."""
    key: str
    label: str
    bundled: Sequence[str] = field(default_factory=tuple)
    system: Dict[str, Sequence[str]] = field(default_factory=dict)


# Logical families a subtitle preset may reference. Bundled files (fetched by
# scripts/fetch_fonts.py) are preferred so a preset looks the same on Windows,
# macOS and the Linux VPS; system fonts keep things working before any fetch.
FONT_FAMILIES: Dict[str, FontFamily] = {
    "impact": FontFamily(
        key="impact",
        label="Impact / Anton — heavy condensed (classic TikTok caption)",
        bundled=("Anton-Regular.ttf",),
        system={
            "win32": (r"C:\Windows\Fonts\impact.ttf",),
            "darwin": (
                "/System/Library/Fonts/Supplemental/Impact.ttf",
                "/Library/Fonts/Impact.ttf",
            ),
            "linux": (
                "/usr/share/fonts/truetype/msttcorefonts/Impact.ttf",
                "/usr/share/fonts/truetype/anton/Anton-Regular.ttf",
            ),
        },
    ),
    "bold-sans": FontFamily(
        key="bold-sans",
        label="Bold sans — wide, high legibility",
        bundled=("ArchivoBlack-Regular.ttf",),
        system={
            "win32": (r"C:\Windows\Fonts\arialbd.ttf", r"C:\Windows\Fonts\segoeuib.ttf"),
            "darwin": (
                "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
                "/System/Library/Fonts/Helvetica.ttc",
            ),
            "linux": (
                "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            ),
        },
    ),
    "geometric": FontFamily(
        key="geometric",
        label="Geometric sans — clean, modern captions",
        bundled=("Poppins-Bold.ttf",),
        system={
            "win32": (r"C:\Windows\Fonts\segoeuib.ttf",),
            "darwin": ("/System/Library/Fonts/Supplemental/Futura.ttc",
                       "/System/Library/Fonts/SFNSRounded.ttf"),
            "linux": ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",),
        },
    ),
    "condensed": FontFamily(
        key="condensed",
        label="Condensed caps — fits long lines in a 9:16 frame",
        bundled=("BebasNeue-Regular.ttf",),
        system={
            "win32": (r"C:\Windows\Fonts\impact.ttf", r"C:\Windows\Fonts\ARIALNB.TTF"),
            "darwin": ("/System/Library/Fonts/Supplemental/Impact.ttf",),
            "linux": ("/usr/share/fonts/truetype/liberation/LiberationSansNarrow-Bold.ttf",),
        },
    ),
}

DEFAULT_FONT_FAMILY = "impact"

# Where each OS keeps user/system fonts — used to enumerate for the UI picker.
_SYSTEM_FONT_DIRS: Dict[str, Sequence[str]] = {
    "win32": (r"C:\Windows\Fonts", os.path.expanduser(r"~\AppData\Local\Microsoft\Windows\Fonts")),
    "darwin": ("/System/Library/Fonts", "/System/Library/Fonts/Supplemental", "/Library/Fonts",
               os.path.expanduser("~/Library/Fonts")),
    "linux": ("/usr/share/fonts", "/usr/local/share/fonts", os.path.expanduser("~/.local/share/fonts"),
              os.path.expanduser("~/.fonts")),
}

_FONT_EXTENSIONS = (".ttf", ".otf", ".ttc")


def bundled_fonts() -> List[Path]:
    """Font files shipped with the project (portable across machines)."""
    if not BUNDLED_FONTS_DIR.is_dir():
        return []
    return sorted(p for p in BUNDLED_FONTS_DIR.iterdir()
                  if p.suffix.lower() in _FONT_EXTENSIONS and p.is_file())


def system_fonts() -> List[Path]:
    """Font files installed on this machine (NOT portable to other machines)."""
    found: List[Path] = []
    seen = set()
    for directory in _SYSTEM_FONT_DIRS.get(_OS_KEY, ()):
        base = Path(directory)
        if not base.is_dir():
            continue
        try:
            for path in base.rglob("*"):
                if path.suffix.lower() in _FONT_EXTENSIONS and path.is_file():
                    key = path.name.lower()
                    if key not in seen:
                        seen.add(key)
                        found.append(path)
        except (OSError, PermissionError):
            continue
    return sorted(found, key=lambda p: p.name.lower())


def _first_existing(paths: Sequence[str]) -> Optional[str]:
    for candidate in paths:
        if candidate and os.path.exists(candidate):
            return candidate
    return None


def resolve_font(spec: Optional[str] = None) -> str:
    """Resolve a font spec to a real file path on this machine.

    ``spec`` may be:
      * a logical family key (``"impact"``) — portable, the recommended form
      * a bare filename present in ``fonts/`` (``"Anton-Regular.ttf"``) — portable
      * an absolute path — machine-specific, used verbatim when it exists
      * ``None`` — the default family

    Raises RuntimeError listing what was searched. The old code returned None and
    silently rendered clips with no subtitles at all.
    """
    spec = (spec or DEFAULT_FONT_FAMILY).strip()

    # Absolute (or explicitly relative) path to a real file — machine-specific.
    candidate = Path(spec).expanduser()
    if candidate.suffix.lower() in _FONT_EXTENSIONS and candidate.is_file():
        return str(candidate.resolve())

    # A file bundled with the project.
    bundled_match = BUNDLED_FONTS_DIR / spec
    if bundled_match.suffix.lower() in _FONT_EXTENSIONS and bundled_match.is_file():
        return str(bundled_match.resolve())

    family = FONT_FAMILIES.get(spec.lower())
    searched: List[str] = []
    if family:
        for filename in family.bundled:
            path = BUNDLED_FONTS_DIR / filename
            searched.append(str(path))
            if path.is_file():
                return str(path.resolve())
        system_candidates = list(family.system.get(_OS_KEY, ()))
        searched.extend(system_candidates)
        found = _first_existing(system_candidates)
        if found:
            return found
    else:
        searched.append(f"(unknown font family {spec!r})")

    # Last resort: any bundled font, then any known family's system font.
    for path in bundled_fonts():
        return str(path.resolve())
    for other in FONT_FAMILIES.values():
        found = _first_existing(list(other.system.get(_OS_KEY, ())))
        if found:
            return found

    raise RuntimeError(
        f"No usable font found for {spec!r} on {_OS_KEY}.\n"
        f"Searched:\n  " + "\n  ".join(searched) + "\n"
        f"Fix it with one of:\n"
        f"  * python scripts/fetch_fonts.py      (downloads portable open-source fonts)\n"
        f"  * drop any .ttf into {BUNDLED_FONTS_DIR}\n"
        f"  * set the style's font to an absolute path to a .ttf on this machine"
    )


# ── models ───────────────────────────────────────────────────────────────────

FACE_DETECTOR_MODEL = "face_detection_yunet_2023mar.onnx"


def resolve_model(filename: str = FACE_DETECTOR_MODEL) -> str:
    """Absolute path to a bundled ONNX model.

    ``SHORTS_MODELS_DIR`` overrides the location, which is how a deployment can
    mount models from a volume instead of baking them into the image.

    Raises RuntimeError naming the fix. The model is committed, so it going
    missing means a broken checkout or a Docker build that skipped ``models/`` —
    both worth failing loudly for, since the alternative is every clip silently
    falling back to a static centre crop.
    """
    override = os.getenv("SHORTS_MODELS_DIR", "").strip().strip('"')
    directories = [Path(override)] if override else []
    directories.append(BUNDLED_MODELS_DIR)

    searched: List[str] = []
    for directory in directories:
        candidate = directory / filename
        searched.append(str(candidate))
        if candidate.is_file():
            return str(candidate.resolve())

    raise RuntimeError(
        f"Face detection model {filename!r} not found.\n"
        f"Searched:\n  " + "\n  ".join(searched) + "\n"
        f"Fix it with:  python scripts/fetch_models.py"
    )


def has_model(filename: str = FACE_DETECTOR_MODEL) -> bool:
    """Whether the model is available, without raising. For health reporting."""
    try:
        resolve_model(filename)
        return True
    except RuntimeError:
        return False


def font_catalog() -> Dict[str, object]:
    """Fonts available here, for the web UI picker.

    ``portable`` entries render identically on every machine; ``system`` entries
    only exist here and will break a preset moved to another OS.
    """
    families = []
    for family in FONT_FAMILIES.values():
        try:
            resolved = resolve_font(family.key)
            available = True
        except RuntimeError:
            resolved, available = None, False
        families.append({
            "key": family.key,
            "label": family.label,
            "available": available,
            "resolved_path": resolved,
            "portable": bool(resolved) and BUNDLED_FONTS_DIR in Path(resolved).parents if resolved else False,
        })
    return {
        "os": _OS_KEY,
        "families": families,
        "portable": [{"name": p.name, "path": str(p)} for p in bundled_fonts()],
        "system": [{"name": p.name, "path": str(p)} for p in system_fonts()],
        "bundled_dir": str(BUNDLED_FONTS_DIR),
    }
