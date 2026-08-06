"""Local transcription via faster-whisper.

Reads a local media file and returns:
    {duration, segments[start, end, text], words[word, start, end]}

``words`` carries the word-level timestamps the subtitle burner needs. It is
cached in a ``.words.json`` file; the ``.srt`` written alongside is a derived
export for other tools. Caching only the .srt (what the previous version did)
silently dropped the word timestamps, so any run that hit the cache rendered
clips with no subtitles at all.
"""
import json
import os
import re
from pathlib import Path
from typing import Dict, List, Optional

from ..config import LOCAL_WHISPER_DEVICE, LOCAL_WHISPER_MODEL
from ..progress import NULL_PROGRESS, Progress
from ..workspace import find_legacy_transcript, transcript_paths, write_json


def _transcript_cache_path(media_path: str) -> Path:
    """Return the .srt cache path for a media file (derived export)."""
    return transcript_paths(media_path)["srt"]


def _format_srt_timestamp(seconds: float) -> str:
    total_ms = max(0, int(round(seconds * 1000)))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _parse_srt_timestamp(value: str) -> float:
    match = re.fullmatch(r"(\d{2}):(\d{2}):(\d{2}),(\d{3})", value.strip())
    if not match:
        raise ValueError(f"Invalid SRT timestamp: {value!r}")
    hours, minutes, seconds, millis = map(int, match.groups())
    return hours * 3600 + minutes * 60 + seconds + (millis / 1000.0)


def _write_transcript_cache(media_path: str, transcript: Dict) -> Path:
    """Write the canonical .words.json plus the derived .srt. Returns the json path."""
    paths = transcript_paths(media_path)
    write_json(paths["json"], {
        "version": 1,
        "source": Path(media_path).name,
        "duration": float(transcript.get("duration", 0.0)),
        "segments": transcript.get("segments", []),
        "words": transcript.get("words", []),
    })
    _write_srt_cache(media_path, transcript)
    return paths["json"]


def _load_transcript_cache(cache_path: Path) -> Optional[Dict]:
    """Load a .words.json cache, or None if it is unusable."""
    try:
        with open(cache_path, encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, json.JSONDecodeError):
        return None
    segments = data.get("segments")
    if not isinstance(segments, list):
        return None
    return {
        "duration": float(data.get("duration") or 0.0),
        "segments": segments,
        "words": data.get("words") or [],
    }


def _write_srt_cache(media_path: str, transcript: Dict) -> Path:
    cache_path = _transcript_cache_path(media_path)
    lines = []
    for idx, segment in enumerate(transcript.get("segments", []), start=1):
        start = _format_srt_timestamp(float(segment["start"]))
        end = _format_srt_timestamp(float(segment["end"]))
        text = str(segment.get("text", "")).strip().replace("\r", "").replace("\n", " ")
        lines.append(str(idx))
        lines.append(f"{start} --> {end}")
        lines.append(text)
        lines.append("")

    cache_path.write_text("\n".join(lines), encoding="utf-8")
    return cache_path


def _load_srt_cache(cache_path: Path) -> Dict:
    content = cache_path.read_text(encoding="utf-8-sig").strip()
    if not content:
        return {"duration": 0.0, "segments": []}

    segments = []
    for block in re.split(r"\n\s*\n", content):
        lines = [line.strip("\ufeff") for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        if "-->" not in lines[0] and len(lines) > 1 and "-->" in lines[1]:
            lines = lines[1:]
        if not lines or "-->" not in lines[0]:
            continue
        start_raw, end_raw = [part.strip() for part in lines[0].split("-->", 1)]
        text = "\n".join(lines[1:]).strip()
        segments.append(
            {
                "start": _parse_srt_timestamp(start_raw),
                "end": _parse_srt_timestamp(end_raw),
                "text": text,
            }
        )

    duration = segments[-1]["end"] if segments else 0.0
    return {"duration": duration, "segments": segments}


def _resolve_device() -> str:
    if LOCAL_WHISPER_DEVICE != "auto":
        return LOCAL_WHISPER_DEVICE
    try:
        import torch  # type: ignore
        return "cuda" if torch.cuda.is_available() else "cpu"
    except ImportError:
        return "cpu"


_LANGUAGE_NAMES = {
    "es": "Spanish", "en": "English", "fr": "French", "de": "German",
    "it": "Italian", "pt": "Portuguese", "ja": "Japanese", "ko": "Korean",
    "zh": "Chinese", "ar": "Arabic", "ru": "Russian", "hi": "Hindi",
}


def translate_transcript(transcript: Dict, target_lang: str) -> Dict:
    """Translate words and segments to target_lang using the configured LLM.

    Timestamps are preserved exactly — only the text changes.
    """
    from .llm import call_local_llm

    lang_name = _LANGUAGE_NAMES.get(target_lang.lower(), target_lang)
    words: List[Dict] = transcript.get("words", [])
    segments: List[Dict] = transcript.get("segments", [])

    if not words and not segments:
        return transcript

    print(f"[translate] translating to {lang_name} ({len(words)} words, {len(segments)} segments)...", flush=True)

    # Translate in batches of 80 words to stay within token limits
    batch_size = 80
    translated_words: List[Dict] = []
    for i in range(0, len(words), batch_size):
        batch = words[i:i + batch_size]
        word_list = [w["word"] for w in batch]
        prompt = (
            f"Translate the following list of words/tokens from their original language to {lang_name}. "
            f"These are speech transcript tokens so preserve short fragments, filler words, and contractions naturally. "
            f"Return ONLY a JSON array of strings with exactly {len(word_list)} translated items, one per original token. "
            f"Do not add explanations.\n\n"
            f"Original tokens: {json.dumps(word_list, ensure_ascii=False)}"
        )
        try:
            raw = call_local_llm(prompt)
            raw = raw.strip()
            raw = re.sub(r"^```(?:json)?\s*", "", raw)
            raw = re.sub(r"\s*```$", "", raw)
            translated_list = json.loads(raw)
            if not isinstance(translated_list, list):
                raise ValueError("response is not a list")
            # Pad or trim to match batch size — GPT sometimes splits/merges tokens
            if len(translated_list) < len(batch):
                translated_list += word_list[len(translated_list):]
            elif len(translated_list) > len(batch):
                translated_list = translated_list[:len(batch)]
        except Exception as e:
            print(f"[translate] batch {i//batch_size + 1} failed ({e}), keeping original", flush=True)
            translated_list = word_list

        for w, tw in zip(batch, translated_list):
            translated_words.append({**w, "word": str(tw)})

    # Translate segments as full sentences (better quality for subtitle groups)
    translated_segments: List[Dict] = []
    seg_texts = [s["text"] for s in segments]
    seg_prompt = (
        f"Translate the following list of sentences to {lang_name}. "
        f"Return ONLY a JSON array of strings with exactly {len(seg_texts)} translated sentences. "
        f"Do not add explanations.\n\n"
        f"Original sentences: {json.dumps(seg_texts, ensure_ascii=False)}"
    )
    try:
        raw = call_local_llm(seg_prompt)
        raw = raw.strip()
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
        translated_seg_texts = json.loads(raw)
        if not isinstance(translated_seg_texts, list) or len(translated_seg_texts) != len(segments):
            raise ValueError("segment count mismatch")
    except Exception as e:
        print(f"[translate] segment translation failed ({e}), keeping original", flush=True)
        translated_seg_texts = seg_texts

    for s, tt in zip(segments, translated_seg_texts):
        translated_segments.append({**s, "text": str(tt)})

    print(f"[translate] done.", flush=True)
    return {**transcript, "words": translated_words, "segments": translated_segments}


def _cache_is_fresh(cache_path: Path, media_path: str) -> bool:
    try:
        return cache_path.exists() and cache_path.stat().st_mtime >= os.path.getmtime(media_path)
    except OSError:
        return False


def transcribe_local(
    media_path: str,
    language: Optional[str] = None,
    progress: Optional["Progress"] = None,
) -> Dict:
    """Run faster-whisper on a local file, caching segments AND word timestamps."""
    progress = progress or NULL_PROGRESS
    paths = transcript_paths(media_path)

    if _cache_is_fresh(paths["json"], media_path):
        cached = _load_transcript_cache(paths["json"])
        if cached is not None:
            print(f"[transcribe/local] reusing cached transcript: {paths['json']}", flush=True)
            print(
                f"[transcribe/local] {len(cached['segments'])} cached segments, "
                f"{len(cached['words'])} words, {cached['duration']:.0f}s of audio",
                flush=True,
            )
            progress.done("transcribe", f"reused cached transcript ({len(cached['segments'])} segments)")
            return cached
        print(f"[transcribe/local] cache unreadable, re-transcribing: {paths['json']}", flush=True)

    # Legacy .srt-only cache (or one written before word timestamps were cached):
    # usable for highlight ranking, but it cannot drive word-by-word subtitles,
    # so re-transcribe instead of silently rendering clips with no captions.
    legacy = paths["srt"] if _cache_is_fresh(paths["srt"], media_path) else find_legacy_transcript(media_path)
    if legacy is not None and _cache_is_fresh(legacy, media_path):
        print(
            f"[transcribe/local] found legacy .srt cache without word timestamps ({legacy.name}); "
            f"re-transcribing so subtitles can be burned",
            flush=True,
        )

    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError as e:
        raise RuntimeError(
            "faster-whisper is required for --mode local. Install it with:\n"
            "    pip install -r requirements-local.txt"
        ) from e

    device = _resolve_device()
    compute_type = "float16" if device == "cuda" else "int8"
    print(f"[transcribe/local] faster-whisper model={LOCAL_WHISPER_MODEL} device={device}", flush=True)
    progress.start("transcribe", f"loading whisper model {LOCAL_WHISPER_MODEL} on {device}")

    model = WhisperModel(LOCAL_WHISPER_MODEL, device=device, compute_type=compute_type)
    segments_iter, info = model.transcribe(
        media_path,
        language=language,
        beam_size=5,
        vad_filter=True,
        condition_on_previous_text=False,
        word_timestamps=True,
    )

    # faster-whisper yields segments lazily, so the position of the last decoded
    # segment is a real progress signal for the slowest stage in the pipeline.
    audio_duration = float(getattr(info, "duration", 0.0) or 0.0)
    detected = getattr(info, "language", None)
    progress.emit("transcribe", 0.0,
                  f"transcribing{f' ({detected})' if detected else ''}", language=detected)

    segments = []
    words = []
    for s in segments_iter:
        segments.append({
            "start": float(s.start),
            "end": float(s.end),
            "text": (s.text or "").strip(),
        })
        if s.words:
            for w in s.words:
                words.append({
                    "word": (w.word or "").strip(),
                    "start": float(w.start),
                    "end": float(w.end),
                })
        if audio_duration > 0 and len(segments) % 5 == 0:
            progress.emit(
                "transcribe",
                float(s.end) / audio_duration * 100.0,
                f"{len(segments)} segments, {int(s.end)}s of {int(audio_duration)}s",
            )

    duration = float(getattr(info, "duration", 0.0)) or (segments[-1]["end"] if segments else 0.0)
    print(f"[transcribe/local] {len(segments)} segments, {len(words)} words, {duration:.0f}s of audio", flush=True)
    transcript = {"duration": duration, "segments": segments, "words": words}
    cache_path = _write_transcript_cache(media_path, transcript)
    print(f"[transcribe/local] wrote cache: {cache_path}", flush=True)
    progress.done("transcribe", f"{len(segments)} segments, {len(words)} words")
    return transcript
