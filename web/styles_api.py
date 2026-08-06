"""Style, preview and re-render endpoints.

Everything visual goes through ``shorts_generator.subtitles``, so a preview and
the encoded video cannot disagree.
"""
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field

from shorts_generator import preview as preview_mod
from shorts_generator import captions, runtime, styles, subtitles, workspace
from shorts_generator.local.clipper import compute_crop_box
from shorts_generator.subtitles import SubtitleStyle

router = APIRouter()

MEDIA_EXTENSIONS = (".mp4", ".mkv", ".webm")


# ── helpers ──────────────────────────────────────────────────────────────────

def _job_manifest(job_id: str) -> Dict:
    manifest = workspace.read_json(workspace.job_dir(job_id, create=False) / "clips.json")
    if not isinstance(manifest, dict):
        raise HTTPException(status_code=404, detail=f"no clips manifest for job {job_id}")
    return manifest


def _resolve_under_output(relative: str) -> Path:
    """Resolve a manifest path, refusing anything outside the output root."""
    root = workspace.output_root()
    candidate = (root / relative).resolve()
    if root not in candidate.parents and candidate != root:
        raise HTTPException(status_code=400, detail="path escapes the output directory")
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail=f"file not found: {relative}")
    return candidate


def _clip_entry(manifest: Dict, clip_id: str) -> Dict:
    for clip in manifest.get("clips", []):
        if clip.get("clip_id") == clip_id:
            return clip
    raise HTTPException(status_code=404, detail=f"clip {clip_id} not found in this job")


def _word_events(source_path: Path) -> List[Dict]:
    data = workspace.read_json(workspace.transcript_paths(str(source_path))["json"])
    if isinstance(data, dict):
        return data.get("words") or []
    return []


def _source_of(manifest: Dict) -> Path:
    return _resolve_under_output(manifest.get("source", ""))


# ── presets ──────────────────────────────────────────────────────────────────

class PresetRequest(BaseModel):
    name: str
    label: Optional[str] = None
    style: Dict = Field(default_factory=dict)


@router.get("/api/styles")
def list_styles() -> dict:
    return {
        "presets": styles.list_presets(),
        "defaults": subtitles.describe_style(SubtitleStyle()),
        "fonts": runtime.font_catalog(),
    }


@router.post("/api/styles")
def create_style(request: PresetRequest) -> dict:
    try:
        return styles.save_preset(request.name, SubtitleStyle.from_dict(request.style), request.label)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/api/styles/{name}")
def remove_style(name: str) -> dict:
    try:
        deleted = styles.delete_preset(name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail=f"preset {name} not found")
    return {"deleted": name}


@router.get("/api/fonts/file")
def font_file(spec: str = "impact") -> Response:
    """Serve the resolved TTF so a canvas overlay can use the very same font."""
    try:
        path = Path(runtime.resolve_font(spec))
    except RuntimeError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(
        content=path.read_bytes(),
        media_type="font/ttf",
        headers={"Cache-Control": "public, max-age=86400",
                 "Content-Disposition": f'inline; filename="{path.name}"'},
    )


# ── preview ──────────────────────────────────────────────────────────────────

class PreviewRequest(BaseModel):
    job_id: str
    clip_id: Optional[str] = None
    timestamps: Optional[List[float]] = None
    count: int = Field(3, ge=1, le=6)
    style: Dict = Field(default_factory=dict)
    preset: Optional[str] = None


@router.post("/api/preview/frames")
def preview_frames(request: PreviewRequest) -> dict:
    """Which moments to preview, and the caption boxes for a live canvas overlay."""
    manifest = _job_manifest(request.job_id)
    source = _source_of(manifest)
    style = styles.resolve_style(request.preset, request.style)
    words = _word_events(source)

    if request.clip_id:
        clip = _clip_entry(manifest, request.clip_id)
        start, end = float(clip["start_time"]), float(clip["end_time"])
    else:
        clips = manifest.get("clips", [])
        if not clips:
            raise HTTPException(status_code=404, detail="job has no clips")
        start, end = float(clips[0]["start_time"]), float(clips[0]["end_time"])

    timestamps = request.timestamps or preview_mod.pick_timestamps(start, end, words, request.count)

    src_w, src_h = preview_mod.probe_size(str(source))
    crop_w, crop_h = compute_crop_box(src_w, src_h, manifest.get("aspect_ratio", "9:16"))

    return {
        "start": start,
        "end": end,
        "timestamps": timestamps,
        "crop": {"width": crop_w, "height": crop_h},
        "style": subtitles.describe_style(style),
        "captions": preview_mod.caption_track(words, style, crop_w, crop_h, start, end),
    }


# ── captions & trim ──────────────────────────────────────────────────────────

class CaptionSaveRequest(BaseModel):
    """Edited words for one clip.

    Each entry carries the displayed text plus either explicit start/end times
    or the index of the source word whose slot it replaces.
    """
    words: List[Dict] = Field(default_factory=list)


@router.get("/api/jobs/{job_id}/clips/{clip_id}/captions")
def get_captions(job_id: str, clip_id: str) -> dict:
    """Words inside a clip — the edited copy when it exists, else the transcript."""
    manifest = _job_manifest(job_id)
    clip = _clip_entry(manifest, clip_id)
    source = _source_of(manifest)
    job_directory = workspace.job_dir(job_id, create=False)

    transcript_words = _word_events(source)
    start, end = float(clip["start_time"]), float(clip["end_time"])

    override = captions.load_overrides(job_directory, clip_id)
    words = override if override is not None else captions.words_in_range(transcript_words, start, end)

    return {
        "job_id": job_id,
        "clip_id": clip_id,
        "start_time": start,
        "end_time": end,
        "edited": override is not None,
        "words": words,
        # Everything available for trimming, so a handle can extend the clip
        # past its current bounds and still snap to real speech.
        "trim_window": _trim_window(transcript_words, start, end),
    }


def _trim_window(words: List[Dict], start: float, end: float, padding: float = 20.0) -> dict:
    """Words around a clip, for trim handles to snap onto."""
    low, high = max(0.0, start - padding), end + padding
    nearby = [w for w in words if float(w["end"]) >= low and float(w["start"]) <= high]
    return {
        "min": low,
        "max": high,
        "words": nearby,
    }


@router.put("/api/jobs/{job_id}/clips/{clip_id}/captions")
def put_captions(job_id: str, clip_id: str, request: CaptionSaveRequest) -> dict:
    """Save edited captions for a clip. The source transcript is never touched."""
    manifest = _job_manifest(job_id)
    clip = _clip_entry(manifest, clip_id)
    source = _source_of(manifest)
    job_directory = workspace.job_dir(job_id, create=False)

    original = captions.words_in_range(
        _word_events(source), float(clip["start_time"]), float(clip["end_time"]))
    words = captions.apply_edits(original, request.words)
    if not words:
        raise HTTPException(status_code=400, detail="the edit would leave no captions at all")

    captions.save_overrides(job_directory, clip_id, words)
    return {"clip_id": clip_id, "words": words, "edited": True}


@router.delete("/api/jobs/{job_id}/clips/{clip_id}/captions")
def reset_captions(job_id: str, clip_id: str) -> dict:
    """Discard edits and fall back to the original transcript."""
    _clip_entry(_job_manifest(job_id), clip_id)
    cleared = captions.clear_overrides(workspace.job_dir(job_id, create=False), clip_id)
    return {"clip_id": clip_id, "reset": cleared}


@router.get("/api/jobs/{job_id}/clips/{clip_id}/snap")
def snap_trim(job_id: str, clip_id: str, t: float, edge: str = "start") -> dict:
    """Nearest word boundary to a trim handle."""
    manifest = _job_manifest(job_id)
    _clip_entry(manifest, clip_id)
    words = _word_events(_source_of(manifest))
    return {"t": t, "edge": edge, "snapped": captions.snap_to_word(words, t, edge)}


@router.get("/api/preview/frame.png")
def preview_frame(
    job_id: str,
    t: float,
    style: Optional[str] = None,
    preset: Optional[str] = None,
    height: int = 640,
) -> Response:
    """One frame with subtitles drawn by the renderer itself.

    ``style`` is a JSON object, url-encoded — the browser sends the whole style
    so a preview never depends on server-side session state.
    """
    import json

    manifest = _job_manifest(job_id)
    source = _source_of(manifest)

    overrides: Dict = {}
    if style:
        try:
            overrides = json.loads(style)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"style is not valid JSON: {exc}") from exc

    resolved = styles.resolve_style(preset, overrides)
    try:
        png = preview_mod.render_preview(
            str(source),
            timestamp=t,
            aspect_ratio=manifest.get("aspect_ratio", "9:16"),
            style=resolved,
            word_events=_word_events(source),
            max_height=max(160, min(1920, height)),
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    return Response(content=png, media_type="image/png",
                    headers={"Cache-Control": "no-store"})
