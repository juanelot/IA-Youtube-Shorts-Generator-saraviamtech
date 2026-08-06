"""Filesystem layout for cached sources, transcripts and per-job output.

Layout (all paths absolute, identical on Windows / macOS / Linux):

    <LOCAL_OUTPUT_DIR>/
      cache/                       shared across jobs — expensive to rebuild
        source_<video_id>.mp4      downloaded source
        source_<video_id>.words.json  transcript WITH word timestamps (canonical)
        source_<video_id>.srt      derived subtitle export
      jobs/
        <job_id>/
          job.json                 status + progress events
          clips.json               manifest of rendered clips
          clip_<clip_id>_v001.mp4  rendered short (versioned — never overwritten)
      styles/                      saved subtitle presets

Why the split: downloads and transcripts are keyed by *source*, so a second run
on the same video must reuse them. Rendered clips are keyed by *job*, so a second
run must NOT overwrite the first — the old code wrote ``short_01.mp4`` every time
and clobbered previous results.
"""
import json
import os
import re
import tempfile
import uuid
from pathlib import Path
from typing import Dict, List, Optional

from .config import LOCAL_OUTPUT_DIR

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def output_root() -> Path:
    """Absolute output root. Relative LOCAL_OUTPUT_DIR resolves against the
    project, not the current working directory — a web server started from
    anywhere must land on the same folder the CLI uses."""
    configured = Path(LOCAL_OUTPUT_DIR).expanduser()
    root = configured if configured.is_absolute() else (PROJECT_ROOT / configured)
    return root.resolve()


def cache_dir() -> Path:
    path = output_root() / "cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def jobs_dir() -> Path:
    path = output_root() / "jobs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def styles_dir() -> Path:
    path = output_root() / "styles"
    path.mkdir(parents=True, exist_ok=True)
    return path


def legacy_dirs() -> List[Path]:
    """Pre-layout locations still searched when looking for a cached file."""
    return [output_root()]


# ── ids ──────────────────────────────────────────────────────────────────────

def new_job_id() -> str:
    """Short, filesystem-safe, sortable enough for a local tool."""
    return uuid.uuid4().hex[:12]


def new_clip_id() -> str:
    return uuid.uuid4().hex[:8]


_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def safe_stem(value: str, fallback: str = "media") -> str:
    """Filesystem-safe stem — Windows forbids characters Linux allows."""
    cleaned = _UNSAFE.sub("_", (value or "").strip()).strip("._-")
    return cleaned[:60] or fallback


def job_dir(job_id: str, create: bool = True) -> Path:
    path = jobs_dir() / safe_stem(job_id, "job")
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def clip_filename(clip_id: str, version: int = 1) -> str:
    return f"clip_{safe_stem(clip_id, 'clip')}_v{version:03d}.mp4"


def next_clip_version(directory: Path, clip_id: str) -> int:
    """Next free version for a clip, so re-renders never overwrite the old file
    (and browsers never serve a stale cached video)."""
    pattern = re.compile(rf"^clip_{re.escape(safe_stem(clip_id, 'clip'))}_v(\d{{3}})\.mp4$")
    highest = 0
    if directory.is_dir():
        for entry in directory.iterdir():
            match = pattern.match(entry.name)
            if match:
                highest = max(highest, int(match.group(1)))
    return highest + 1


# ── cache paths ──────────────────────────────────────────────────────────────

def source_cache_path(video_id: str, ext: str = ".mp4") -> Path:
    return cache_dir() / f"source_{safe_stem(video_id, 'video')}{ext}"


def find_cached_source(video_id: str, extensions=(".mp4", ".mkv", ".webm")) -> Optional[Path]:
    """Look in the cache dir, then legacy locations, for an already-downloaded
    source. Migration is free: an old ``output/source_<id>.mp4`` is still used."""
    stem = f"source_{safe_stem(video_id, 'video')}"
    for directory in [cache_dir(), *legacy_dirs()]:
        for ext in extensions:
            candidate = directory / f"{stem}{ext}"
            if candidate.exists():
                return candidate
    return None


def transcript_paths(media_path: str) -> Dict[str, Path]:
    """Canonical (.words.json) and derived (.srt) transcript paths for a media file."""
    stem = Path(media_path).stem
    base = cache_dir() / safe_stem(stem, "transcript")
    return {
        "json": base.with_suffix(".words.json"),
        "srt": base.with_suffix(".srt"),
    }


def find_legacy_transcript(media_path: str) -> Optional[Path]:
    """An .srt written by the pre-layout code, next to the media file or in the
    output root. Segments only — no word timestamps."""
    stem = safe_stem(Path(media_path).stem, "transcript")
    for directory in legacy_dirs():
        candidate = directory / f"{stem}.srt"
        if candidate.exists():
            return candidate
    return None


# ── atomic json ──────────────────────────────────────────────────────────────

def write_json(path: Path, payload) -> Path:
    """Write JSON atomically — a crash mid-write must not corrupt a manifest.

    os.replace is atomic on POSIX and on Windows (unlike os.rename, which fails
    there if the destination exists).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.exists(tmp_name):
            try:
                os.remove(tmp_name)
            except OSError:
                pass
        raise
    return path


def read_json(path: Path, default=None):
    try:
        with open(path, encoding="utf-8") as stream:
            return json.load(stream)
    except (OSError, json.JSONDecodeError):
        return default


def relative_to_output(path) -> str:
    """Path relative to the output root, with forward slashes — the form the web
    layer serves under /files/ and the only form safe to store in a manifest
    that may be read on a different OS."""
    try:
        return Path(path).resolve().relative_to(output_root()).as_posix()
    except (ValueError, OSError):
        return Path(path).as_posix()
