"""End-to-end orchestrator.

Two modes:
  * mode="api"   (default) — MuAPI does download / transcribe / LLM / autocrop.
                              Fast, no local deps, pay-per-call.
  * mode="local"            — yt-dlp + faster-whisper + OpenAI or Gemini + ffmpeg/opencv.
                              Self-hosted, LLM_PROVIDER selects OpenAI or Gemini.
"""
from pathlib import Path
from typing import Dict, List, Optional

from . import runtime
from .clipper import crop_highlights
from .downloader import download_youtube
from .highlights import call_muapi_llm, get_highlights
from .progress import NULL_PROGRESS, Progress
from .subtitles import SubtitleStyle
from .transcriber import transcribe
from .workspace import new_job_id

MIN_CLIP_SECONDS = 1.0


def clamp_highlights(highlights: List[Dict], duration: float) -> List[Dict]:
    """Keep highlight boundaries inside the real media.

    LLMs routinely emit an end_time past the end of the video (or a start past
    it entirely). Unclamped, that produced a zero-length cut and a misleading
    "could not open" error from OpenCV three stages later.
    """
    if duration <= 0:
        return highlights

    kept: List[Dict] = []
    for highlight in highlights:
        try:
            start = max(0.0, float(highlight["start_time"]))
            end = min(float(highlight["end_time"]), duration)
        except (KeyError, TypeError, ValueError):
            print(f"[pipeline] dropping highlight with invalid times: {highlight.get('title')!r}", flush=True)
            continue
        if end - start < MIN_CLIP_SECONDS:
            print(
                f"[pipeline] dropping out-of-range highlight {highlight.get('title')!r} "
                f"({start:.1f}s-{end:.1f}s vs {duration:.1f}s source)",
                flush=True,
            )
            continue
        if (start, end) != (highlight.get("start_time"), highlight.get("end_time")):
            highlight = {**highlight, "start_time": start, "end_time": end}
        kept.append(highlight)
    return kept


def _run_local(
    youtube_url: str,
    num_clips: int,
    aspect_ratio: str,
    download_format: str,
    language: Optional[str],
    clip_duration: Optional[str] = None,
    translate: Optional[str] = None,
    job_id: Optional[str] = None,
    output_height: Optional[int] = None,
    progress: Optional[Progress] = None,
    llm_provider: Optional[str] = None,
    llm_model: Optional[str] = None,
    style: Optional[SubtitleStyle] = None,
) -> Dict:
    from .local.clipper import crop_highlights_local
    from .local.downloader import download_youtube_local
    from .local.llm import active_model, make_llm
    from .local.transcriber import transcribe_local, translate_transcript

    progress = progress or NULL_PROGRESS
    style = style or SubtitleStyle()
    call_local_llm = make_llm(llm_provider, llm_model)
    model_name = active_model(llm_provider, llm_model)

    # Fail before the expensive stages rather than after transcription.
    runtime.preflight()
    job_id = job_id or new_job_id()

    progress.start("download", "resolving source")
    source_path = download_youtube_local(
        youtube_url,
        fmt=download_format,
        on_progress=lambda pct, msg: progress.emit("download", pct, msg),
    )
    progress.done("download", Path(source_path).name)

    transcript = transcribe_local(source_path, language=language, progress=progress)
    if not transcript["segments"]:
        raise RuntimeError(
            "Whisper produced no segments. The video may have no detectable speech."
        )

    if translate:
        progress.emit("transcribe", 100.0, f"translating subtitles to {translate}")
        transcript = translate_transcript(transcript, target_lang=translate)

    # Word-level timestamps for TikTok subtitles
    word_events: List[Dict] = transcript.get("words", [])
    if not word_events:
        print("[pipeline/local] transcript has no word timestamps — clips will have no subtitles", flush=True)

    progress.start("highlights", f"ranking viral moments with {model_name}", model=model_name)
    highlights_result = get_highlights(transcript, num_clips=num_clips, llm_fn=call_local_llm, clip_duration=clip_duration)
    all_highlights: List[Dict] = highlights_result.get("highlights", [])
    if not all_highlights:
        found = highlights_result.get("found", 0)
        if found and clip_duration:
            raise RuntimeError(
                f"{model_name} found {found} moments but every one fell outside the "
                f"'{clip_duration}' duration filter, so nothing was left to render. "
                f"Widen the range or turn the filter off. "
                f"Weak models tend to return very short clips — gpt-4o follows the "
                f"duration guidance far better than gpt-4o-mini."
            )
        raise RuntimeError(
            f"{model_name} returned no viral moments for this transcript. "
            f"Try a different video or a stronger model."
        )

    media_duration = runtime.probe_duration(source_path) or float(transcript.get("duration") or 0.0)
    all_highlights = clamp_highlights(all_highlights, media_duration)
    if not all_highlights:
        raise RuntimeError(
            f"Every highlight fell outside the {media_duration:.0f}s source. "
            "The transcript timestamps and the media may not match."
        )

    top = sorted(all_highlights, key=lambda h: int(h.get("score", 0)), reverse=True)[:num_clips]
    print(f"[pipeline/local] job {job_id}: cropping {len(top)} of {len(all_highlights)} candidates", flush=True)
    progress.done("highlights", f"{len(all_highlights)} candidates, keeping top {len(top)}",
                  candidates=len(all_highlights), selected=len(top))

    progress.start("render", f"rendering {len(top)} clips")
    total = len(top)

    def render_progress(index: int, percent: float, title: str) -> None:
        # Per-clip percent folded into an overall render percent.
        overall = ((index - 1) + percent / 100.0) / max(1, total) * 100.0
        progress.emit("render", overall, f"clip {index}/{total}: {title}",
                      clip_index=index, clip_total=total, clip_percent=percent)

    shorts = crop_highlights_local(
        source_path,
        top,
        aspect_ratio=aspect_ratio,
        word_events=word_events or None,
        job_id=job_id,
        output_height=output_height,
        on_progress=render_progress,
        style=style,
    )
    rendered = sum(1 for s in shorts if s.get("clip_url"))
    progress.done("render", f"{rendered} of {total} clips rendered")

    return {
        "mode": "local",
        "job_id": job_id,
        "model": model_name,
        "source_video_url": source_path,
        "transcript": transcript,
        "highlights": all_highlights,
        "shorts": shorts,
    }


def _run_api(
    youtube_url: str,
    num_clips: int,
    aspect_ratio: str,
    download_format: str,
    language: Optional[str],
    clip_duration: Optional[str] = None,
) -> Dict:
    source_url = download_youtube(youtube_url, fmt=download_format)

    transcript = transcribe(source_url, language=language)
    if not transcript["segments"]:
        raise RuntimeError(
            "Whisper produced no segments. The video may have no detectable speech."
        )

    highlights_result = get_highlights(transcript, num_clips=num_clips, llm_fn=call_muapi_llm, clip_duration=clip_duration)
    all_highlights: List[Dict] = highlights_result.get("highlights", [])
    if not all_highlights:
        raise RuntimeError("Highlight generator returned zero clips.")

    top = sorted(all_highlights, key=lambda h: int(h.get("score", 0)), reverse=True)[:num_clips]
    print(f"[pipeline] cropping {len(top)} of {len(all_highlights)} candidates", flush=True)

    shorts = crop_highlights(source_url, top, aspect_ratio=aspect_ratio)

    return {
        "mode": "api",
        "source_video_url": source_url,
        "transcript": transcript,
        "highlights": all_highlights,
        "shorts": shorts,
    }


def generate_shorts(
    youtube_url: str,
    num_clips: int = 3,
    aspect_ratio: str = "9:16",
    download_format: str = "720",
    language: Optional[str] = None,
    mode: str = "api",
    clip_duration: Optional[str] = None,
    translate: Optional[str] = None,
    job_id: Optional[str] = None,
    output_height: Optional[int] = None,
    progress: Optional[Progress] = None,
    llm_provider: Optional[str] = None,
    llm_model: Optional[str] = None,
    style: Optional[SubtitleStyle] = None,
) -> Dict:
    """Run the full pipeline and return a structured result.

    Args:
        youtube_url: source URL.
        num_clips: how many shorts to render.
        aspect_ratio: e.g. "9:16", "1:1".
        download_format: source resolution ("360" / "480" / "720" / "1080").
        language: ISO-639-1 to force Whisper language detection.
        mode: "api" (default, MuAPI) or "local" (yt-dlp + faster-whisper +
            OpenAI or Gemini + ffmpeg).
        job_id: local mode only — reuse an id so output lands in a known folder.
        output_height: local mode only — scale the rendered short to this height
            (e.g. 1920 for a full-resolution 9:16 export).

    Returns:
        {
          "mode": "api" | "local",
          "job_id": str,             # local mode only
          "source_video_url": str,   # hosted URL (api) or local path (local)
          "transcript": {...},
          "highlights": [...],       # all candidates ranked
          "shorts": [...],           # top `num_clips` with clip_url / local path
        }
    """
    mode = (mode or "api").lower()
    if mode == "local":
        return _run_local(
            youtube_url, num_clips, aspect_ratio, download_format, language,
            clip_duration=clip_duration, translate=translate,
            job_id=job_id, output_height=output_height, progress=progress,
            llm_provider=llm_provider, llm_model=llm_model, style=style,
        )
    if mode == "api":
        return _run_api(youtube_url, num_clips, aspect_ratio, download_format, language, clip_duration=clip_duration)
    raise ValueError(f"Unknown mode: {mode!r}. Use 'api' or 'local'.")
