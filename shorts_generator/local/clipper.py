"""Local clipping: ffmpeg subclip + OpenCV face-aware vertical crop + TikTok subtitles.

Two stages per highlight:
  1. Cut the source to [start, end] with ffmpeg (input seeking, audio kept).
  2. Reframe to the target aspect ratio with face tracking, burn word-by-word
     subtitles, and encode straight to browser-playable H.264 by piping frames
     into ffmpeg — one encode, no intermediate silent file.

Runs identically on Windows, macOS and Linux: the ffmpeg binary and the subtitle
font are resolved through ``shorts_generator.runtime`` rather than hardcoded.
"""
import os
import subprocess
from typing import Callable, Dict, List, Optional, Tuple

from .. import captions, runtime, subtitles
from ..subtitles import SubtitleStyle
from ..workspace import (
    clip_filename,
    job_dir,
    new_clip_id,
    next_clip_version,
    read_json,
    relative_to_output,
    write_json,
)

# Encoding defaults. yuv420p + faststart are what make the result playable in a
# browser <video> tag; the previous code shipped MPEG-4 Part 2, which is not.
H264_PRESET = "veryfast"
H264_CRF = "20"
AUDIO_BITRATE = "128k"


class RenderCancelled(RuntimeError):
    """Raised from a progress callback to abort a render in flight."""


def _ratio(aspect_ratio: str) -> float:
    try:
        w, h = aspect_ratio.split(":")
        value = float(w) / float(h)
        if value <= 0:
            raise ValueError(aspect_ratio)
        return value
    except (ValueError, ZeroDivisionError):
        print(f"[clip/local] invalid aspect ratio {aspect_ratio!r}, using 9:16", flush=True)
        return 9.0 / 16.0


def _cut_subclip(source_path: str, start: float, end: float, out_path: str) -> str:
    """Cut [start, end] out of the source.

    ``-ss``/``-to`` go BEFORE ``-i`` (input seeking): ffmpeg jumps straight to the
    keyframe near ``start`` instead of decoding the whole file from zero, which
    is the difference between seconds and minutes on a long source.
    """
    runtime.run_ffmpeg(
        [
            "-y", "-loglevel", "error",
            "-ss", f"{start:.3f}",
            "-to", f"{end:.3f}",
            "-i", source_path,
            "-c:v", "libx264", "-preset", H264_PRESET, "-crf", "18",
            "-c:a", "aac", "-b:a", AUDIO_BITRATE,
            out_path,
        ],
        label=f"ffmpeg cut [{start:.1f}s-{end:.1f}s]",
    )
    return out_path


def compute_crop_box(src_w: int, src_h: int, aspect_ratio: str) -> Tuple[int, int]:
    """Crop dimensions for a target aspect ratio, forced even for H.264."""
    target_ratio = _ratio(aspect_ratio)
    if target_ratio < src_w / src_h:
        crop_h, crop_w = src_h, int(src_h * target_ratio)
    else:
        crop_w, crop_h = src_w, int(src_w / target_ratio)
    return max(2, crop_w - (crop_w % 2)), max(2, crop_h - (crop_h % 2))


def _reframe_vertical(
    in_path: str,
    out_path: str,
    aspect_ratio: str,
    word_events: Optional[List[Dict]] = None,
    clip_start_offset: float = 0.0,
    output_height: Optional[int] = None,
    on_progress: Optional[Callable[[float], None]] = None,
    style: Optional[SubtitleStyle] = None,
) -> str:
    """Crop to the target aspect ratio with face tracking, burn subtitles, encode."""
    try:
        import cv2  # type: ignore
        import numpy as np  # type: ignore
    except ImportError as e:
        raise RuntimeError(
            "opencv-python and numpy are required for --mode local.\n"
            "    pip install -r requirements-local.txt"
        ) from e

    from PIL import Image  # type: ignore

    style = style or SubtitleStyle()
    target_ratio = _ratio(aspect_ratio)
    cap = cv2.VideoCapture(in_path)
    if not cap.isOpened():
        raise RuntimeError(f"could not open {in_path}")

    src_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    src_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    if src_w <= 0 or src_h <= 0:
        cap.release()
        raise RuntimeError(f"{in_path} reported an invalid frame size ({src_w}x{src_h})")

    crop_w, crop_h = compute_crop_box(src_w, src_h, aspect_ratio)

    face_cascade = cv2.CascadeClassifier(
        cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
    )

    # ── subtitle setup (metrics resolved once, reused for every frame) ───────
    groups = subtitles.build_groups(word_events or [], style.group_size) if style.enabled else []
    group_starts = [g["start"] for g in groups]
    words_sorted = subtitles.sorted_words(word_events or [])
    word_starts = [w["start"] for w in words_sorted]

    context = None
    if groups:
        # Resolve loudly: a missing font used to mean clips silently shipped
        # without any subtitles at all.
        context = subtitles.make_context(style, crop_w, crop_h)

    def _draw_subtitle(frame_bgr, group_words, highlight_word):
        image = Image.fromarray(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB))
        subtitles.draw(image, group_words, highlight_word, context)
        return cv2.cvtColor(np.array(image), cv2.COLOR_RGB2BGR)

    # ── encode: pipe frames straight into ffmpeg (single H.264 encode) ────────
    video_filters = []
    if output_height:
        # Derive the width from the *requested* ratio, not from the rounded crop,
        # so 9:16 at 1920 is exactly 1080x1920 rather than 1076x1920.
        out_h = output_height - (output_height % 2)
        out_w = int(round(out_h * target_ratio))
        out_w -= out_w % 2
        video_filters.append(f"scale={out_w}:{out_h}:flags=lanczos")

    command = [
        runtime.ffmpeg_path(), "-y", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "bgr24",
        "-s", f"{crop_w}x{crop_h}", "-r", f"{fps:.6f}", "-i", "pipe:0",
        "-i", in_path,
        "-map", "0:v:0", "-map", "1:a:0?",
        *( ["-vf", ",".join(video_filters)] if video_filters else [] ),
        "-c:v", "libx264", "-preset", H264_PRESET, "-crf", H264_CRF,
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        "-c:a", "aac", "-b:a", AUDIO_BITRATE,
        "-shortest", out_path,
    ]
    encoder = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                               stderr=subprocess.PIPE)

    last_center: Optional[Tuple[int, int]] = None
    target_center: Optional[Tuple[int, int]] = None
    smoothing = 0.02
    deadzone_px = max(40, crop_w // 5)
    detect_every = 5
    frame_idx = 0
    broken_pipe = False
    cancelled = False

    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break

            if frame_idx % detect_every == 0:
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                faces = face_cascade.detectMultiScale(
                    gray, scaleFactor=1.1, minNeighbors=5, minSize=(40, 40)
                )
                if len(faces) > 0:
                    if target_center is not None:
                        tx, ty = target_center
                        x, y, w, h = min(
                            faces,
                            key=lambda f: (f[0] + f[2] // 2 - tx) ** 2 + (f[1] + f[3] // 2 - ty) ** 2,
                        )
                    else:
                        x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
                    cx, cy = x + w // 2, y + h // 2
                    if (target_center is None
                            or abs(cx - target_center[0]) > deadzone_px
                            or abs(cy - target_center[1]) > deadzone_px):
                        target_center = (cx, cy)

            if target_center is not None:
                if last_center is None:
                    last_center = target_center
                else:
                    lx, ly = last_center
                    tx2, ty2 = target_center
                    last_center = (
                        int(lx + (tx2 - lx) * smoothing),
                        int(ly + (ty2 - ly) * smoothing),
                    )
            if last_center is None:
                last_center = (src_w // 2, src_h // 2)

            cx2, cy2 = last_center
            x0 = max(0, min(src_w - crop_w, cx2 - crop_w // 2))
            y0 = max(0, min(src_h - crop_h, cy2 - crop_h // 2))
            cropped = frame[y0:y0 + crop_h, x0:x0 + crop_w]

            if context is not None:
                t_abs = clip_start_offset + frame_idx / fps
                group = subtitles.lookup(groups, group_starts, t_abs)
                if group:
                    active = subtitles.lookup(words_sorted, word_starts, t_abs)
                    cropped = _draw_subtitle(
                        cropped,
                        group["words"],
                        active["word"] if active else None,
                    )

            if not cropped.flags["C_CONTIGUOUS"]:
                cropped = np.ascontiguousarray(cropped)
            try:
                encoder.stdin.write(cropped.tobytes())
            except (BrokenPipeError, OSError):
                broken_pipe = True
                break

            frame_idx += 1
            if on_progress is not None and total_frames > 0 and frame_idx % 30 == 0:
                # A cancelling caller raises RenderCancelled from here; the
                # finally block below kills ffmpeg instead of waiting it out.
                on_progress(min(100.0, frame_idx / total_frames * 100.0))
    except RenderCancelled:
        cancelled = True
        raise
    finally:
        cap.release()
        try:
            if encoder.stdin and not encoder.stdin.closed:
                encoder.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        if cancelled:
            encoder.kill()
            stderr = ""
        else:
            stderr = encoder.stderr.read().decode("utf-8", errors="replace") if encoder.stderr else ""
        encoder.wait()

    if encoder.returncode != 0 or broken_pipe:
        tail = "\n".join(stderr.strip().splitlines()[-15:]) or "(no stderr captured)"
        raise RuntimeError(f"ffmpeg encode failed (exit {encoder.returncode}):\n{tail}")
    if frame_idx == 0:
        raise RuntimeError(f"no frames were decoded from {in_path} — the cut may be empty")

    if on_progress is not None:
        on_progress(100.0)
    return out_path


def crop_clip_local(
    source_path: str,
    start_time: float,
    end_time: float,
    aspect_ratio: str,
    out_path: str,
    word_events: Optional[List[Dict]] = None,
    output_height: Optional[int] = None,
    on_progress: Optional[Callable[[float], None]] = None,
    style: Optional[SubtitleStyle] = None,
) -> str:
    """Render one clip. Safe to call on its own for a re-trim / re-render."""
    if end_time <= start_time:
        raise ValueError(f"end_time ({end_time}) must be greater than start_time ({start_time})")

    cut_path = out_path + ".cut.mp4"
    try:
        _cut_subclip(source_path, start_time, end_time, cut_path)
        _reframe_vertical(
            cut_path, out_path, aspect_ratio,
            word_events=word_events,
            clip_start_offset=start_time,
            output_height=output_height,
            on_progress=on_progress,
            style=style,
        )
    finally:
        if os.path.exists(cut_path):
            try:
                os.remove(cut_path)
            except OSError:
                pass
    return out_path


def crop_highlights_local(
    source_path: str,
    highlights: List[Dict],
    aspect_ratio: str = "9:16",
    out_dir: Optional[str] = None,
    word_events: Optional[List[Dict]] = None,
    job_id: Optional[str] = None,
    output_height: Optional[int] = None,
    on_progress: Optional[Callable[[int, float, str], None]] = None,
    style: Optional[SubtitleStyle] = None,
) -> List[Dict]:
    """Render every highlight into a job directory and write a clips.json manifest.

    Each clip gets a stable id and a versioned filename, so a second run never
    overwrites the first (the old code wrote short_01.mp4 every time).
    """
    from pathlib import Path

    target_dir = Path(out_dir) if out_dir else job_dir(job_id or "default")
    target_dir.mkdir(parents=True, exist_ok=True)

    results: List[Dict] = []
    for index, highlight in enumerate(highlights, 1):
        clip_id = highlight.get("clip_id") or new_clip_id()
        version = next_clip_version(target_dir, clip_id)
        out_path = target_dir / clip_filename(clip_id, version)
        title = highlight.get("title", "(untitled)")
        print(f"[clip/local] {index}/{len(highlights)}: {title}", flush=True)

        def report(percent: float, _index=index, _title=title) -> None:
            if on_progress is not None:
                on_progress(_index, percent, _title)

        # A clip whose captions were edited carries its own word list; it wins
        # over the shared transcript for this clip only.
        clip_words = highlight.get("word_events")
        if clip_words is None:
            clip_words = captions.load_overrides(target_dir, clip_id)
        if clip_words is None:
            clip_words = word_events

        entry = {k: v for k, v in highlight.items() if k != "word_events"}
        entry.update({"clip_id": clip_id, "version": version})
        try:
            crop_clip_local(
                source_path,
                float(highlight["start_time"]),
                float(highlight["end_time"]),
                aspect_ratio,
                str(out_path),
                word_events=clip_words,
                output_height=output_height,
                on_progress=report,
                style=style,
            )
            entry.update({
                "clip_url": str(out_path),
                "clip_path": relative_to_output(out_path),
                "error": None,
            })
        except RenderCancelled:
            # Persist whatever finished before aborting, so a cancelled run does
            # not throw away completed clips.
            print(f"[clip/local] cancelled at clip {index}/{len(highlights)}", flush=True)
            if os.path.exists(out_path):
                try:
                    os.remove(out_path)
                except OSError:
                    pass
            _update_manifest(target_dir, source_path, aspect_ratio, output_height, style, results)
            raise
        except Exception as exc:
            print(f"[clip/local] {index} failed: {exc}", flush=True)
            entry.update({"clip_url": None, "clip_path": None, "error": str(exc)})
        results.append(entry)

    _update_manifest(target_dir, source_path, aspect_ratio, output_height, style, results)
    return results


def _update_manifest(
    target_dir,
    source_path: str,
    aspect_ratio: str,
    output_height: Optional[int],
    style: Optional[SubtitleStyle],
    results: List[Dict],
) -> None:
    """Merge freshly rendered clips into the job manifest.

    A partial re-render (one clip restyled) must not drop the clips it did not
    touch — the manifest is the gallery's source of truth for what exists.
    """
    from pathlib import Path

    manifest_path = Path(target_dir) / "clips.json"
    existing = read_json(manifest_path) if manifest_path.is_file() else None
    previous: List[Dict] = list(existing.get("clips", [])) if isinstance(existing, dict) else []

    by_id = {clip.get("clip_id"): index for index, clip in enumerate(previous) if clip.get("clip_id")}
    merged = list(previous)
    for clip in results:
        index = by_id.get(clip.get("clip_id"))
        if index is None:
            merged.append(clip)
        else:
            merged[index] = clip

    write_json(manifest_path, {
        "version": 1,
        "source": relative_to_output(source_path),
        "aspect_ratio": aspect_ratio,
        "output_height": output_height,
        "style": (style or SubtitleStyle()).to_dict(),
        "clips": merged,
    })
