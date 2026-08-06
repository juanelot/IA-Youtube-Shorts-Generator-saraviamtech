"""Still-frame subtitle previews, rendered by the same code as the final burn.

The browser cannot reproduce PIL/FreeType glyph metrics, greedy wrapping or the
autoshrink loop, so a CSS mock-up would drift from the video. Instead the server
seeks the cached source, crops it exactly as the render would, and calls
``subtitles.draw`` — the same function the burn loop uses. What you see is what
gets encoded.

Cost is a seek plus one draw: roughly 100–300 ms, fast enough to refetch while a
colour picker is being dragged.
"""
import io
import os
import subprocess
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from . import runtime, subtitles
from .local.clipper import compute_crop_box
from .subtitles import SubtitleStyle

# Decoding one frame of a long AV1 source costs ~0.5 s, and a style editor asks
# for the same timestamp over and over while a colour or slider changes. Caching
# the decoded frame turns every style tweak after the first into a redraw, which
# is milliseconds. Bounded so a long session cannot grow without limit.
_FRAME_CACHE_SIZE = 24
_frame_cache: "OrderedDict[Tuple, object]" = OrderedDict()
_cache_lock = threading.Lock()


def _cache_get(key: Tuple):
    with _cache_lock:
        if key in _frame_cache:
            _frame_cache.move_to_end(key)
            return _frame_cache[key]
    return None


def _cache_put(key: Tuple, frame) -> None:
    with _cache_lock:
        _frame_cache[key] = frame
        _frame_cache.move_to_end(key)
        while len(_frame_cache) > _FRAME_CACHE_SIZE:
            _frame_cache.popitem(last=False)


def clear_frame_cache() -> None:
    with _cache_lock:
        _frame_cache.clear()


def probe_size(media_path: str) -> Tuple[int, int]:
    probe = runtime.find_binary("ffprobe")
    if probe:
        result = subprocess.run(
            [probe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height",
             "-of", "csv=p=0:s=x", str(media_path)],
            capture_output=True, text=True,
        )
        try:
            width, height = result.stdout.strip().split("x")[:2]
            return int(width), int(height)
        except (ValueError, IndexError):
            pass

    import cv2  # type: ignore
    capture = cv2.VideoCapture(str(media_path))
    size = (int(capture.get(cv2.CAP_PROP_FRAME_WIDTH)), int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT)))
    capture.release()
    if size[0] <= 0 or size[1] <= 0:
        raise RuntimeError(f"could not determine the frame size of {media_path}")
    return size


def grab_frame(media_path: str, timestamp: float):
    """Decode a single BGR frame at ``timestamp`` seconds.

    Uses ffmpeg with input seeking (``-ss`` before ``-i``), which jumps to the
    nearest keyframe instead of decoding from zero — about 3x faster than
    OpenCV's positional seek on a long AV1 source.
    """
    import numpy as np  # type: ignore

    timestamp = max(0.0, float(timestamp))
    try:
        mtime = os.path.getmtime(media_path)
    except OSError as exc:
        raise RuntimeError(f"could not open {media_path}") from exc

    key = (str(media_path), mtime, round(timestamp, 2))
    cached = _cache_get(key)
    if cached is not None:
        return cached

    width, height = probe_size(media_path)
    result = subprocess.run(
        [runtime.ffmpeg_path(), "-v", "error",
         "-ss", f"{timestamp:.3f}", "-i", str(media_path),
         "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"],
        capture_output=True,
    )
    expected = width * height * 3
    if len(result.stdout) < expected:
        # Past the end of the file, or a gap: retry at the first frame.
        result = subprocess.run(
            [runtime.ffmpeg_path(), "-v", "error", "-i", str(media_path),
             "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"],
            capture_output=True,
        )
    if len(result.stdout) < expected:
        stderr = (result.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        detail = stderr[-1] if stderr else "no frame data returned"
        raise RuntimeError(f"could not read a frame at {timestamp:.2f}s from {media_path}: {detail}")

    frame = np.frombuffer(result.stdout[:expected], dtype=np.uint8).reshape(height, width, 3).copy()
    _cache_put(key, frame)
    return frame


def crop_frame(frame, aspect_ratio: str, center: Optional[Sequence[int]] = None):
    """Crop a frame the way the renderer would.

    ``center`` mirrors the tracked face position when it is known. Without it the
    crop is centred — the renderer's smoothed tracking cannot be reproduced from
    a single frame, so a preview's framing is indicative while its *subtitles*
    are exact.
    """
    src_h, src_w = frame.shape[:2]
    crop_w, crop_h = compute_crop_box(src_w, src_h, aspect_ratio)
    cx, cy = (center if center else (src_w // 2, src_h // 2))
    x0 = max(0, min(src_w - crop_w, int(cx) - crop_w // 2))
    y0 = max(0, min(src_h - crop_h, int(cy) - crop_h // 2))
    return frame[y0:y0 + crop_h, x0:x0 + crop_w], crop_w, crop_h


def render_preview(
    media_path: str,
    timestamp: float,
    aspect_ratio: str = "9:16",
    style: Optional[SubtitleStyle] = None,
    word_events: Optional[List[Dict]] = None,
    max_height: int = 720,
) -> bytes:
    """Return a PNG of one frame with subtitles drawn exactly as they will burn."""
    import cv2  # type: ignore
    import numpy as np  # type: ignore
    from PIL import Image  # type: ignore

    style = style or SubtitleStyle()
    frame = grab_frame(media_path, timestamp)
    cropped, crop_w, crop_h = crop_frame(frame, aspect_ratio)

    image = Image.fromarray(cv2.cvtColor(np.ascontiguousarray(cropped), cv2.COLOR_BGR2RGB))

    if style.enabled and word_events:
        groups = subtitles.build_groups(word_events, style.group_size)
        starts = [g["start"] for g in groups]
        group = subtitles.lookup(groups, starts, timestamp)
        if group:
            words = subtitles.sorted_words(word_events)
            active = subtitles.lookup(words, [w["start"] for w in words], timestamp)
            context = subtitles.make_context(style, crop_w, crop_h)
            subtitles.draw(image, group["words"], active["word"] if active else None, context)

    # Downscale for transport only — the layout above was computed at full size,
    # so what the user sees is a faithful scaled copy of the real frame.
    if max_height and image.height > max_height:
        ratio = max_height / image.height
        image = image.resize((max(1, int(image.width * ratio)), max_height), Image.LANCZOS)

    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=False, compress_level=1)
    return buffer.getvalue()


def pick_timestamps(
    start: float,
    end: float,
    word_events: Optional[List[Dict]] = None,
    count: int = 3,
) -> List[float]:
    """Choose representative moments inside a clip for the preview strip.

    Prefers times where subtitles are actually on screen — a preview of a silent
    gap tells you nothing about the caption style.
    """
    start, end = float(start), float(end)
    if end <= start:
        return [start]

    candidates: List[float] = []
    if word_events:
        groups = subtitles.build_groups(word_events)
        inside = [g for g in groups if g["end"] >= start and g["start"] <= end]
        if inside:
            # Widest groups first: the ones most likely to wrap onto two lines.
            ranked = sorted(inside, key=lambda g: len(" ".join(w["word"] for w in g["words"])), reverse=True)
            for group in ranked[:count]:
                middle = (max(group["start"], start) + min(group["end"], end)) / 2
                candidates.append(round(middle, 2))

    while len(candidates) < count:
        fraction = (len(candidates) + 1) / (count + 1)
        candidates.append(round(start + (end - start) * fraction, 2))

    return sorted(set(candidates))[:count]


def caption_track(
    word_events: Optional[List[Dict]],
    style: SubtitleStyle,
    crop_w: int,
    crop_h: int,
    start: float = 0.0,
    end: Optional[float] = None,
) -> Dict:
    """Pixel boxes for every caption group in a time range.

    The browser draws these on a <canvas> over the <video> for a live animated
    preview. Wrapping, sizing and positioning stay authoritative in Python; the
    canvas only paints boxes it was handed.
    """
    if not word_events or not style.enabled:
        return {"width": crop_w, "height": crop_h, "groups": []}

    context = subtitles.make_context(style, crop_w, crop_h)
    groups = subtitles.build_groups(word_events, style.group_size)
    payload = []
    for group in groups:
        if group["end"] < start or (end is not None and group["start"] > end):
            continue
        placement = subtitles.layout([w["word"] for w in group["words"]], context)
        payload.append({
            "start": group["start"],
            "end": group["end"],
            "words": [
                {**placed, "start": source["start"], "end": source["end"]}
                for placed, source in zip(placement["words"], group["words"])
            ],
            "block": placement["block"],
            "font_size": placement["font_size"],
            "stroke": placement["stroke"],
        })

    return {
        "width": crop_w,
        "height": crop_h,
        "font_url": "/api/fonts/file?spec=" + style.font,
        "font_size": context.font_size,
        "stroke": context.stroke,
        "groups": payload,
    }
