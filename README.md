# AI YouTube Shorts Generator

**The open-source alternative to Opus Clip, Vidyo.ai, Klap, SubMagic, 2short.ai, and other AI clipping tools.** Drop in any long-form YouTube video and get back ranked, viral-ready 9:16 shorts — for free, with no per-clip credits, no watermarks, and full control over the highlight algorithm.

Built for creators, agencies, and developers who don't want to pay $20–$300/month or be capped on minutes processed. Uses GPT-class LLM highlight detection and Whisper transcription to extract the most viral-worthy moments and auto-crop them vertically for TikTok, Reels, and Shorts.

> **Building your own Opus Clip–style SaaS?** Skip the infra and ship on the same APIs that power this repo:
> - [AI Clipping API](https://muapi.ai/playground/ai-clipping) — end-to-end clip selection + render
> - [Auto-Crop API](https://muapi.ai/playground/autocrop) — vertical reframing only

![longshorts](https://github.com/user-attachments/assets/3f5d1abf-bf3b-475f-8abf-5e253003453a)

## Why Use This Instead of Opus Clip / Vidyo.ai / Klap?

| | This repo | Opus Clip / Vidyo.ai / Klap / SubMagic |
|---|---|---|
| **Price** | Free + open source (pay only for API usage) | $20–$300/month subscriptions |
| **Per-clip credits** | None — process unlimited videos | Monthly minute caps, overage fees |
| **Watermarks** | Never | On free tiers |
| **Highlight algorithm** | Fully editable virality framework | Black box |
| **Output format** | Any aspect ratio, any resolution | Locked presets |
| **Batch processing** | `xargs` an entire URL list | Manual upload one-by-one |
| **JSON / API output** | Built-in (`--output-json`) | Limited or paid tier only |
| **Self-hostable** | Yes — runs on your machine or server | SaaS only, your videos sit on their servers |
| **White-label / embeddable** | Yes — MIT licensed, import as Python lib | No |

## Features

- **🎬 YouTube In, Vertical Out**: Hand it any YouTube URL — get back N viral-ready 9:16 mp4s
- **🔀 Two Modes — API (fast) or Local (offline)**: Default `--mode api` uses MuAPI for download/transcription/cropping; `--mode local` runs entirely on your machine with `yt-dlp`, `faster-whisper`, and `ffmpeg`/`opencv`, and lets you pick OpenAI or Gemini for highlight ranking
- **🤖 Virality-Aware Highlight Selection**: Clips ranked on hooks, emotional peaks, opinion bombs, revelation moments, conflict, quotable lines, story peaks, and practical value — not just generic "interesting"
- **📈 Score + Hook + Reason for Every Clip**: Each highlight comes with a viral score, an opening hook line, and a one-sentence explanation of why it works
- **🎤 Whisper Transcription, Your Choice**: Cloud (`/openai-whisper` via MuAPI) or local (`faster-whisper`, CPU or CUDA) — same downstream output shape
- **🧩 Long-Video Aware**: Videos over 30 minutes are auto-chunked with overlap so nothing gets missed
- **♻️ Smart Dedupe**: Overlapping highlights are collapsed by score so you never get two near-duplicate clips
- **🎯 Smart Vertical Crop**: API mode uses MuAPI's auto-crop; local mode runs OpenCV face tracking with motion smoothing
- **📱 Any Aspect Ratio**: 9:16 for TikTok/Reels/Shorts, 1:1 for square, anything else by flag
- **🧰 CLI + Python Library**: Use it from the shell or import `generate_shorts(...)` into your own pipeline
- **📦 JSON Output**: `--output-json` dumps the full result (transcript + every candidate highlight + final clip URLs/paths) for downstream automation

## Quick Start (No Setup)

Don't want to self-host? The [AI Clipping API](https://muapi.ai/playground/ai-clipping) gives you the same Opus Clip–style pipeline as a single HTTP call — no Python, no dependencies, pay-per-clip instead of monthly subscriptions.

---

## Installation (Self-Hosted)

### Prerequisites

- Python 3.10+ (runs on Windows, macOS and Linux)
- For **API mode (default)**: a MuAPI key — powers download, transcription, highlight ranking, and clipping in a single dependency
- For **Local mode** (`--mode local`): `ffmpeg` plus an LLM API key (`OPENAI_API_KEY` or `GEMINI_API_KEY`; only the LLM step is remote)

Installing ffmpeg:

| OS | Command |
|---|---|
| Windows | `winget install Gyan.FFmpeg` |
| macOS | `brew install ffmpeg` |
| Debian/Ubuntu | `sudo apt install ffmpeg` |
| Fedora | `sudo dnf install ffmpeg` |

ffmpeg is found on `PATH` automatically. If it lives somewhere unusual, set
`FFMPEG_BINARY=/path/to/ffmpeg` in your `.env` instead of editing PATH.

### Steps

1. **Clone the repository:**
   ```bash
   git clone https://github.com/juanelot/IA-Youtube-Shorts-Generator-saraviamtech.git
   cd IA-Youtube-Shorts-Generator-saraviamtech
   ```

2. **Create and activate a virtual environment:**

   | OS | Commands |
   |---|---|
   | Windows | `python -m venv venv` then `venv\Scripts\activate` |
   | macOS / Linux | `python3 -m venv venv` then `source venv/bin/activate` |

3. **Install Python dependencies** — one file covers everything, because
   `requirements-web.txt` includes the local and base sets:
   ```bash
   pip install -r requirements-web.txt
   ```

   Subtitle fonts and the face detection model are **committed to the repo**, so
   there is nothing else to download. `scripts/fetch_fonts.py` and
   `scripts/fetch_models.py` exist only to restore them.

4. **Set up environment variables.** Create a `.env` file in the project root:
   ```bash
   LLM_PROVIDER=openai               # openai or gemini
   OPENAI_API_KEY=your_openai_key_here
   OPENAI_MODEL=gpt-4o               # see the warning below
   # or, for Gemini:
   # GEMINI_API_KEY=your_gemini_key_here
   # GEMINI_MODEL=gemini-2.5-flash

   LOCAL_WHISPER_MODEL=base          # tiny / base / small / medium / large-v3
   LOCAL_WHISPER_DEVICE=auto         # auto / cpu / cuda
   LOCAL_OUTPUT_DIR=output           # where clips land

   # API mode only (--mode api), not needed for the web UI:
   # MUAPI_API_KEY=your_muapi_key_here
   ```

   > **Use `gpt-4o`, not `gpt-4o-mini`.** The model picks which moments become
   > clips, and a weak one returns three-second fragments taken from the first
   > minute of the video — technically valid, completely unusable. This is the
   > single setting that most affects whether the output is worth publishing.
   > The model is also selectable per job in the UI.

5. **Verify the machine is ready:**
   ```bash
   python scripts/doctor.py       # python, deps, ffmpeg, fonts, detector, keys
   python scripts/test_render.py  # renders a synthetic clip and checks the output
   ```
   Both exit non-zero on failure, so they work as a Docker build or CI gate.
   `test_render.py` needs no network, no API key and no sample video.

6. **Start the web UI:**
   ```bash
   python -m web
   ```
   Opens on <http://localhost:8000>. Login is off until a password is
   configured, which is right for a laptop and wrong for anything reachable
   from the internet — see [DEPLOY.md](DEPLOY.md) for a server.

## Web UI

A browser front end for the local pipeline: paste a link, watch progress live,
play and download the clips.

```bash
pip install -r requirements-web.txt
python -m web
```

Opens `http://localhost:8000`. One process serves everything — there is no Node
build step, so the same command works on Windows, macOS, Linux and in Docker.

```bash
python -m web --host 0.0.0.0 --port 8000 --no-browser   # server / container
python -m web --reload                                   # development
```

What it does:

- **Submit** a YouTube URL or a local file path, pick clip count, aspect ratio,
  output resolution, duration filter and the model that selects the moments
- **Live progress** over Server-Sent Events, including per-frame progress on the
  render stage (the slowest one)
- **Gallery** of finished clips with score, hook, timestamps, inline playback
  and download
- **Subtitle style editor** — fonts, colours, size, outline, position, words per
  group, uppercase and an optional box behind the text, with a live preview and
  saveable presets
- **History** of past jobs, recovered from disk after a restart

The UI always runs in local mode — API mode returns remote URLs with no word
timestamps, so it cannot support subtitle editing or re-renders later.

### API

`python -m web` also exposes a JSON API (interactive docs at `/docs`):

| Endpoint | Purpose |
|---|---|
| `POST /api/jobs` | Start a job; returns `job_id` |
| `GET /api/jobs` | Job history |
| `GET /api/jobs/{id}` | Job snapshot (status, stages, result) |
| `GET /api/jobs/{id}/events` | SSE progress stream (`Last-Event-ID` replay) |
| `GET /api/jobs/{id}/clips` | Clips currently on disk (`clips.json` manifest) |
| `POST /api/jobs/{id}/rerender` | Re-render clips with a new style or trim |
| `POST /api/jobs/{id}/cancel` | Stop a running job at its next checkpoint |
| `GET/PUT/DELETE /api/jobs/{id}/clips/{cid}/captions` | Per-clip caption text |
| `GET /api/jobs/{id}/clips/{cid}/snap` | Nearest word boundary for a trim handle |
| `GET /api/styles` · `POST` · `DELETE` | Subtitle presets |
| `POST /api/preview/frames` | Preview timestamps + caption layout boxes |
| `GET /api/preview/frame.png` | One frame with subtitles, drawn by the renderer |
| `GET /api/models` | Providers and models available on this machine |
| `GET /api/fonts` · `/api/fonts/file` | Subtitle fonts, and the TTF itself |
| `GET /api/health` | ffmpeg, fonts and output paths |
| `GET /files/...` | Rendered clips and cached media |

### Subtitle styles

A style is a set of knobs (font family, colours, size, outline, position, words
per group, uppercase, optional background box). Presets live in `output/styles/`
as JSON; four are built in: `classic`, `boxed`, `lower-third` and `punch`.

The editor's previews are produced by **the same function that burns the final
video** — `shorts_generator/subtitles.py` is called by the encoder, by the
preview endpoint and by the caption-box API. A browser cannot reproduce
FreeType glyph metrics or the greedy wrap, so nothing is re-implemented in CSS.
`scripts/test_render.py` asserts the preview and the encoded frame place
captions within 3px of each other.

Applying a style re-renders only the affected clips: the cached source and
transcript are reused, so no download, transcription or LLM call happens. Each
re-render writes a new version (`clip_<id>_v002.mp4`) and never overwrites the
previous one.

### Trimming and fixing caption text

"Recorte y texto" on a clip opens the second editor:

- **Trim** — two handles over the clip's time range, with a *snap to words*
  action so a clip never opens or closes mid-word. A word belongs to the trim
  when its midpoint is inside it.
- **Caption text** — every word is an editable box, for fixing what Whisper
  misheard. Typing several words into one box splits its time slot evenly so the
  highlight keeps tracking speech.

Edits are saved as `words_<clip_id>.json` **next to the clip**. The transcript in
`output/cache/` is never modified: it is the record of what the model actually
heard, it drives highlight selection, and other jobs may reuse it. "Restaurar"
deletes the override and falls back to it.

### Cancelling a job

A running job can be cancelled from the progress header. The flag is checked
between stages and every 30 rendered frames, so a minutes-long encode stops
promptly: ffmpeg is killed rather than waited out, clips that already finished
are kept, and temporary files are removed.

## Usage

### Single video (API mode — default)

```bash
python main.py "https://www.youtube.com/watch?v=VIDEO_ID"
```

### Single video (Local mode — runs offline except for the LLM call)

```bash
python main.py "https://www.youtube.com/watch?v=VIDEO_ID" --mode local
```

Local mode writes the rendered shorts to `./output/short_01.mp4`, `short_02.mp4`, … (override with `LOCAL_OUTPUT_DIR`).

### With options

```bash
python main.py "https://www.youtube.com/watch?v=VIDEO_ID" \
    --mode api \
    --num-clips 5 \
    --aspect-ratio 9:16 \
    --output-json result.json
```

### Local file or path

In `--mode local`, you can pass a `file://` URL or a direct filesystem path and skip YouTube entirely:

```bash
python main.py "/Users/you/Videos/input.mp4" --mode local
python main.py "file:///Users/you/Videos/input.mp4" --mode local
```

The Python API works the same way:

```python
from shorts_generator import generate_shorts

result = generate_shorts(
    "/Users/you/Videos/input.mp4",
    num_clips=5,
    aspect_ratio="9:16",
    mode="local",
)
for short in result["shorts"]:
    print(short["score"], short["title"], short["clip_url"])
```

Local transcription is cached as an `.srt` file in `LOCAL_OUTPUT_DIR` using the
video's base name. If the cache already exists and is newer than the source
file, the app reuses it instead of running Whisper again.

Local downloads are also cached in `LOCAL_OUTPUT_DIR` as
`source_<youtube_id>.mp4` when the input is a YouTube URL. If that file already
exists, the app skips `yt-dlp` and reuses the cached video.

### Batch processing

Create a `urls.txt` file with one URL per line, then:

```bash
xargs -a urls.txt -I{} python main.py "{}"
```

### CLI flags

| Flag | Default | Notes |
|------|---------|-------|
| `--mode` | `api` | `api` (MuAPI, fast, no setup) or `local` (remote URL, `file://`, or local path + faster-whisper + LLM provider + ffmpeg) |
| `--num-clips` | `3` | How many shorts to render |
| `--aspect-ratio` | `9:16` | Any ratio; `9:16` for TikTok/Reels, `1:1` for square |
| `--format` | `720` | Source download resolution: `360` / `480` / `720` / `1080` |
| `--language` | auto | Force Whisper language code (e.g. `en`) |
| `--translate` | — | Translate subtitles to this language (e.g. `es`); `--mode local` only |
| `--clip-duration` | — | `fixed:45` trims every clip to 45s; `dynamic:30-90` keeps only clips in that range |
| `--output-height` | native | Scale output to this height, e.g. `1920` for a full-resolution 1080×1920 export; `--mode local` only |
| `--output-json` | — | Dump the full result (transcript + all candidates) to a file |

> **Tip on clip length.** Weaker models ignore the duration guidance in the
> highlight prompt and return a handful of 4-second slices. If that happens, use
> a stronger model (`OPENAI_MODEL=gpt-4o`) and add `--clip-duration dynamic:30-90`
> as a deterministic safety net.

### API mode vs Local mode

| Step | API mode (`--mode api`) | Local mode (`--mode local`) |
|---|---|---|
| Download | MuAPI `/youtube-download` | `yt-dlp` for remote URLs, direct file path for local inputs |
| Transcription | MuAPI `/openai-whisper` | `faster-whisper` (CPU or CUDA) |
| Highlight LLM | MuAPI `gpt-5-mini` | `LLM_PROVIDER=openai` uses OpenAI (`gpt-4o-mini` by default), `LLM_PROVIDER=gemini` uses Gemini (`gemini-2.5-flash` by default) |
| Vertical crop | MuAPI `/autocrop` | `ffmpeg` + OpenCV face tracking |
| Output | hosted URLs | local mp4 paths |
| Required keys | `MUAPI_API_KEY` | `OPENAI_API_KEY` or `GEMINI_API_KEY` (+ `ffmpeg` on PATH) |

## How It Works

1. **Download**: Fetches the source video from YouTube
2. **Transcribe**: MuAPI `/openai-whisper` produces a timestamped transcript (verbose_json segments)
3. **Detect content type**: An LLM classifies the video (podcast, interview, tutorial, vlog, etc.) and density, so the prompt can be tuned per content style
4. **Long-video chunking**: Videos > 30 min are split into 20-min overlapping chunks
5. **Highlight ranking**: An LLM scans the transcript through a virality framework — hook moments, emotional peaks, opinion bombs, revelations, conflict, quotables, story peaks, practical value — and emits ranked candidates with scores 0–100
6. **Dedupe**: Overlapping candidates are collapsed by score (>50% overlap → keep the higher score)
7. **Top-N selection**: The top `--num-clips` candidates are selected
8. **Auto-crop**: Each highlight is rendered as a vertical short at the requested aspect ratio

**Output**: a list of mp4 URLs plus, for each clip, its title, viral score, hook sentence, and a one-line reason explaining why it should perform.

## Output

Console output looks like:

```
========================================================================
Highlights:    7 candidates → kept top 3
========================================================================

#1  score=92  124.3s → 187.6s
     title:  The one mistake that cost me $50K
     hook:   "Nobody talks about this, but it killed my first startup..."
     clip:   https://.../short_1.mp4

#2  score=88  ...
```

`--output-json result.json` produces:

```json
{
  "source_video_url": "...",
  "transcript": { "duration": 1873.4, "segments": [...] },
  "highlights": [ {...}, {...}, ... ],
  "shorts": [
    {
      "title": "...",
      "start_time": 124.3,
      "end_time": 187.6,
      "score": 92,
      "hook_sentence": "...",
      "virality_reason": "...",
      "clip_url": "https://.../short_1.mp4"
    }
  ]
}
```

## Configuration

### Highlight selection criteria
Edit `shorts_generator/highlights.py`:
- **Virality framework**: `VIRALITY_CRITERIA` — the ranked list of signals the LLM optimizes for
- **System prompt**: `HIGHLIGHT_SYSTEM_PROMPT` — duration sweet spot, hook rules, JSON schema
- **Chunk size**: `CHUNK_SIZE_SECONDS` (default 1200) — chunk length for long videos
- **Long-video threshold**: `LONG_VIDEO_THRESHOLD` (default 1800) — videos longer than this are chunked
- **Chunk overlap**: `CHUNK_OVERLAP_SECONDS` (default 60) — overlap between chunks so cross-boundary clips aren't missed

### Polling / timeout
Edit `shorts_generator/config.py` (or set env vars):
- `MUAPI_POLL_INTERVAL` (default 5s) — seconds between job-status polls
- `MUAPI_POLL_TIMEOUT` (default 1800s) — give up after this long

### Whisper transcription
Audio is transcribed by MuAPI's `/openai-whisper` endpoint (server-side `whisper-1`). Pass `--language <code>` to lock the recognition to a specific language; otherwise it auto-detects.

## Project Structure

```
AI-Youtube-Shorts-Generator/
├── main.py                       CLI entry point
├── PLAN.md                       roadmap for the web UI
├── requirements.txt              core deps (api mode)
├── requirements-local.txt        optional deps for --mode local
├── .env.example
├── fonts/                        portable subtitle fonts (scripts/fetch_fonts.py)
├── scripts/
│   ├── doctor.py                 environment check — run this first on a new machine
│   └── fetch_fonts.py            download the portable font set
├── output/
│   ├── cache/                    downloaded sources + transcripts (shared across jobs)
│   ├── jobs/<job_id>/            rendered clips + clips.json manifest
│   └── styles/                   saved subtitle presets
└── shorts_generator/
    ├── config.py                 env / settings (MuAPI + local LLM + Whisper)
    ├── runtime.py                cross-platform ffmpeg + font resolution
    ├── workspace.py              output layout, job/clip ids, atomic manifests
    ├── muapi.py                  generic submit + poll wrapper
    ├── downloader.py             API mode: YouTube download via MuAPI
    ├── transcriber.py            API mode: MuAPI /openai-whisper client
    ├── highlights.py             shared LLM virality ranking (pluggable backend)
    ├── clipper.py                API mode: MuAPI /autocrop
    ├── pipeline.py               mode dispatcher (api ↔ local)
    └── local/                    --mode local backends (offline)
        ├── downloader.py         yt-dlp download
        ├── transcriber.py        faster-whisper transcription
        ├── llm.py                OpenAI or Gemini client selector
        └── clipper.py            ffmpeg cut + OpenCV vertical crop + subtitles
```

## Cross-platform notes

The local pipeline is developed on Windows and deployed on Linux, so anything
that differs per OS is resolved at runtime rather than hardcoded:

- **ffmpeg / ffprobe** — looked up via `FFMPEG_BINARY`, then `PATH`, then the
  usual install locations for the current OS, then an `imageio-ffmpeg` wheel.
- **Fonts** — a subtitle style references a *logical family* (`impact`,
  `bold-sans`, `geometric`, `condensed`). Portable fonts in `fonts/` win over
  system fonts, so the same style renders identically everywhere. Referencing an
  absolute path (`C:\Windows\Fonts\impact.ttf`) still works but is machine-specific
  and will not survive a move to macOS or the server.
- **Paths** — `LOCAL_OUTPUT_DIR` resolves against the project root, not the
  current working directory, so the CLI and a server started elsewhere agree.
  Manifests store paths relative to `output/` with forward slashes.
- **Missing font** — raises a clear error instead of silently rendering clips
  with no subtitles.

## Troubleshooting

### Whisper produced no segments
The video may have no detectable speech, or it may be in a language Whisper struggles with. Try passing `--language en` (or the correct ISO-639-1 code) to skip auto-detection.

### Looking for better results?
The [AI Clipping API](https://muapi.ai/playground/ai-clipping) uses an improved algorithm that produces higher-quality clips with better highlight detection.

## Contributing

Contributions are welcome! Please fork the repository and submit a pull request.

## License

This project is licensed under the MIT License.

## Related Projects

- [AI Influencer Generator](https://github.com/SamurAIGPT/AI-Influencer-Generator)
- [Text to Video AI](https://github.com/SamurAIGPT/Text-To-Video-AI)
- [Faceless Video Generator](https://github.com/SamurAIGPT/Faceless-Video-Generator)
- [AI B-roll Generator](https://github.com/Anil-matcha/AI-B-roll)
- [No-code YouTube Shorts Generator](https://www.vadoo.tv/clip-youtube-video)
