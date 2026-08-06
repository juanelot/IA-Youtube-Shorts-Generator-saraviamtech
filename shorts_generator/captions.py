"""Per-clip caption editing: fix Whisper's mistakes without touching the source.

The transcript in ``output/cache/`` is the canonical record of what the model
heard, and it stays immutable — it drives highlight selection and may be reused
by other jobs. When a clip's captions need correcting, the edited words are
saved *beside that clip* and take priority only for that clip's render.

Editing rules that matter in practice:

  * replacing one word with several splits its time slot evenly, so lip-sync
    survives ("teh" -> "the best" gives each half the original duration)
  * deleting a word leaves a gap rather than shifting later words
  * a word belongs to a trim range when its **midpoint** is inside it, so a
    boundary never chops a word in half
"""
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from .workspace import read_json, write_json

MIN_WORD_SECONDS = 0.04


def overrides_path(job_dir: Path, clip_id: str) -> Path:
    return Path(job_dir) / f"words_{clip_id}.json"


def load_overrides(job_dir: Path, clip_id: str) -> Optional[List[Dict]]:
    """Edited words for a clip, or None when it has never been edited."""
    data = read_json(overrides_path(job_dir, clip_id))
    if isinstance(data, dict) and isinstance(data.get("words"), list):
        return normalise(data["words"])
    return None


def save_overrides(job_dir: Path, clip_id: str, words: Sequence[Dict]) -> Path:
    return write_json(overrides_path(job_dir, clip_id), {
        "version": 1,
        "clip_id": clip_id,
        "words": normalise(words),
    })


def clear_overrides(job_dir: Path, clip_id: str) -> bool:
    path = overrides_path(job_dir, clip_id)
    if path.is_file():
        path.unlink()
        return True
    return False


def normalise(words: Sequence[Dict]) -> List[Dict]:
    """Keep only well-formed word events, sorted by start time."""
    cleaned: List[Dict] = []
    for entry in words or []:
        try:
            text = str(entry.get("word", "")).strip()
            start = float(entry["start"])
            end = float(entry["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if not text or end <= start:
            continue
        cleaned.append({"word": text, "start": start, "end": end})
    return sorted(cleaned, key=lambda w: w["start"])


def words_in_range(words: Sequence[Dict], start: float, end: float) -> List[Dict]:
    """Words whose midpoint falls inside [start, end].

    Midpoint rather than overlap: a word straddling the boundary belongs to the
    side it mostly sits on, so trimming never leaves half a word on screen.
    """
    selected = []
    for word in words or []:
        middle = (float(word["start"]) + float(word["end"])) / 2
        if start <= middle <= end:
            selected.append(word)
    return selected


def snap_to_word(words: Sequence[Dict], t: float, edge: str = "start") -> float:
    """Nearest word boundary to ``t`` — what a trim handle snaps to.

    ``edge='start'`` snaps to word starts (a clip should open on a word),
    ``edge='end'`` snaps to word ends (it should close after one).
    """
    key = "start" if edge == "start" else "end"
    candidates = [float(w[key]) for w in (words or [])]
    if not candidates:
        return t
    return min(candidates, key=lambda value: abs(value - t))


def apply_edits(original: Sequence[Dict], edited: Sequence[Dict]) -> List[Dict]:
    """Rebuild timed words from an edited list.

    ``edited`` entries may carry explicit ``start``/``end`` (untouched words) or
    only ``text`` plus the ``source`` index they replace. A replacement whose
    text became several words has its slot divided evenly between them.
    """
    result: List[Dict] = []
    for entry in edited or []:
        text = str(entry.get("word", entry.get("text", ""))).strip()
        if not text:
            continue  # deleted

        if entry.get("start") is not None and entry.get("end") is not None:
            start, end = float(entry["start"]), float(entry["end"])
        else:
            index = entry.get("source")
            if index is None or not (0 <= int(index) < len(original)):
                continue
            source = original[int(index)]
            start, end = float(source["start"]), float(source["end"])

        pieces = text.split()
        if len(pieces) <= 1:
            result.append({"word": text, "start": start, "end": end})
            continue

        # One slot became several words: divide the duration evenly so the
        # highlight still tracks speech instead of lagging behind it.
        span = max(MIN_WORD_SECONDS * len(pieces), end - start)
        step = span / len(pieces)
        for position, piece in enumerate(pieces):
            piece_start = start + step * position
            result.append({
                "word": piece,
                "start": round(piece_start, 3),
                "end": round(piece_start + step, 3),
            })

    return normalise(result)


def resolve_clip_words(
    job_dir: Path,
    clip_id: str,
    transcript_words: Sequence[Dict],
) -> List[Dict]:
    """Words to burn for a clip: its edited copy when present, else the source."""
    override = load_overrides(job_dir, clip_id)
    return override if override is not None else list(transcript_words or [])
