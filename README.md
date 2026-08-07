# AI Shorts Generator

Turn a long video into vertical clips with word-by-word subtitles, from a
browser. Self-hosted, no per-clip credits, no watermarks.

Paste a link (or upload a file), and it transcribes the audio, asks an LLM which
moments are worth cutting, and renders each one as a 9:16 mp4 with burned-in
captions — then lets you restyle the subtitles, fix what Whisper misheard, and
re-trim, without re-running the expensive parts.

Runs on Windows, macOS and Linux, locally or behind Traefik on a VPS.

---

## What you get

- **Web UI** — submit, watch live progress, play and download the clips. No Node
  build step: one Python process serves the API and the frontend.
- **Automatic highlight selection** — an LLM ranks moments on hooks, emotional
  peaks, opinion bombs, revelations, conflict, quotable lines and practical
  value, and returns a score, a hook line and a reason for each clip.
- **Speaker tracking** — the crop window follows whoever is on screen, using
  YuNet with a confidence floor, an identity lock and a dead zone so it does not
  wander between people or drift with every head movement.
- **Subtitle style editor** — font, colours, size, outline, position, words per
  group, uppercase, optional box behind the text. Live preview drawn by *the same
  code that burns the video*, so the preview cannot lie.
- **Caption and trim editing** — every word is an editable box for fixing
  mistranscriptions; trim handles snap to word boundaries so a clip never opens
  mid-word.
- **Cheap iteration** — restyling or re-trimming reuses the cached source and
  transcript. No download, no Whisper, no LLM call: only the render, which is the
  short part. Every re-render is a new version and never overwrites the last.
- **Login and HTTPS deployment** — session auth, a Docker image with a render
  test as a build gate, and a Portainer/Traefik stack.

### What it does not do

Worth knowing before you compare it to a paid tool:

- **No split-screen or two-face layouts.** One crop window follows one speaker.
- **No active speaker detection.** It follows the most prominent face, not
  whoever is currently talking. Doing that properly needs an audio-visual model.
- **No keyframe reframing.** The crop is automatic; there is no manual
  "position the window here, then move it there" timeline.
- **Links do not work from a datacenter IP.** See [Troubleshooting](#youtube-asks-to-confirm-youre-not-a-bot).

---

## Quick start

**Prerequisites:** Python 3.10+ and `ffmpeg`.

| OS | Install ffmpeg |
|---|---|
| Windows | `winget install Gyan.FFmpeg` |
| macOS | `brew install ffmpeg` |
| Debian / Ubuntu | `sudo apt install ffmpeg` |
| Fedora | `sudo dnf install ffmpeg` |

ffmpeg is found on `PATH` automatically. If it lives somewhere unusual, set
`FFMPEG_BINARY=/path/to/ffmpeg` in your `.env` instead of editing PATH.

```bash
git clone https://github.com/juanelot/IA-Youtube-Shorts-Generator-saraviamtech.git
cd IA-Youtube-Shorts-Generator-saraviamtech
```

Create and activate a virtual environment:

| OS | Commands |
|---|---|
| Windows | `python -m venv venv` then `venv\Scripts\activate` |
| macOS / Linux | `python3 -m venv venv` then `source venv/bin/activate` |

Install — one file covers everything, because `requirements-web.txt` includes the
local and base sets:

```bash
pip install -r requirements-web.txt
```

Subtitle fonts and the face detection model are **committed to the repo**, so
there is nothing else to download. `scripts/fetch_fonts.py` and
`scripts/fetch_models.py` exist only to restore them.

Create a `.env` in the project root:

```bash
LLM_PROVIDER=openai
OPENAI_API_KEY=sk-...
OPENAI_MODEL=gpt-4o
```

> **Use `gpt-4o`, not `gpt-4o-mini`.** This model decides which moments become
> clips, and a weak one returns three-second fragments taken from the first
> minute of the video — technically valid, completely unusable. It is the single
> setting that most affects whether the output is worth publishing. The model is
> also selectable per job in the UI.

Check the machine and start:

```bash
python scripts/doctor.py     # python, deps, ffmpeg, fonts, detector, keys
python -m web                # http://localhost:8000
```

Login is off until a password is configured — right for a laptop, wrong for
anything reachable from the internet. See [DEPLOY.md](DEPLOY.md) for a server.

---

## The web UI

Four stages, with live progress over Server-Sent Events:

```
Download source  →  Transcribe audio  →  Find viral moments  →  Render vertical clips
```

You choose how many clips, the aspect ratio, source quality, output resolution,
the model, and optionally a duration filter. **You do not choose the moments** —
the LLM does. Your editing happens afterwards, on what it proposed.

A running job can be cancelled from the progress header. The flag is checked
between stages and every 30 rendered frames, so a minutes-long encode stops
promptly: ffmpeg is killed rather than waited out, finished clips are kept, and
temporary files are removed.

Past jobs are recovered from disk after a restart.

### Subtitle styles

A style is a set of knobs. Presets live in `output/styles/` as JSON; four are
built in: `classic`, `boxed`, `lower-third` and `punch`.

The editor's previews are produced by **the same function that burns the final
video** — `shorts_generator/subtitles.py` is called by the encoder, the preview
endpoint and the caption-box API. A browser cannot reproduce FreeType glyph
metrics or the greedy wrap, so nothing is re-implemented in CSS.
`scripts/test_render.py` asserts the preview and the encoded frame place captions
within 3px of each other.

### Trimming and caption text

"Recorte y texto" on a clip opens the second editor:

- **Trim** — two handles over the clip's range, with a *snap to words* action so
  a clip never opens or closes mid-word. A word belongs to the trim when its
  midpoint is inside it.
- **Caption text** — every word is an editable box. Typing several words into one
  box splits its time slot evenly, so the highlight keeps tracking speech.

Edits are saved as `words_<clip_id>.json` **next to the clip**. The transcript in
`output/cache/` is never modified: it records what the model actually heard, it
drives highlight selection, and other jobs may reuse it. "Restaurar" deletes the
override and falls back to it.

### JSON API

`python -m web` also exposes a JSON API (interactive docs at `/docs`):

| Endpoint | Purpose |
|---|---|
| `POST /api/jobs` | Start a job; returns `job_id` |
| `GET /api/jobs` | Job history |
| `GET /api/jobs/{id}` | Job snapshot (status, stages, result) |
| `GET /api/jobs/{id}/events` | SSE progress stream (`Last-Event-ID` replay) |
| `GET /api/jobs/{id}/clips` | Clips on disk (`clips.json` manifest) |
| `POST /api/jobs/{id}/rerender` | Re-render with a new style or trim |
| `POST /api/jobs/{id}/cancel` | Stop at the next checkpoint |
| `GET/PUT/DELETE /api/jobs/{id}/clips/{cid}/captions` | Per-clip caption text |
| `GET /api/jobs/{id}/clips/{cid}/snap` | Nearest word boundary for a trim handle |
| `POST /api/upload` | Upload a source file (streamed, 4 GB default cap) |
| `GET /api/styles` · `POST` · `DELETE` | Subtitle presets |
| `POST /api/preview/frames` | Preview timestamps + caption layout boxes |
| `GET /api/preview/frame.png` | One frame with subtitles, drawn by the renderer |
| `GET /api/models` | Providers and models available on this machine |
| `GET /api/fonts` · `/api/fonts/file` | Subtitle fonts, and the TTF itself |
| `GET /api/health` | ffmpeg, fonts, detector model, output paths |
| `GET /files/...` | Rendered clips and cached media |

```bash
python -m web --host 0.0.0.0 --port 8000 --no-browser   # server / container
python -m web --reload                                   # development
```

---

## Running on a server

[DEPLOY.md](DEPLOY.md) covers the full path: a Docker image, a Portainer stack on
Docker Swarm behind an existing Traefik, HTTPS via Let's Encrypt, login
credentials, disk management and updates.

Two things worth knowing before you start:

- **The Docker build runs the render and web gates.** If the image cannot produce
  a clip, or the app cannot import, the build fails instead of deploying
  something broken.
- **The container runs as uid 10001.** The bind-mounted data directory must be
  writable by it, or every job fails to save.

---

## Command line

The web UI is the main way to use this, but the pipeline is also a CLI and an
importable library.

```bash
python main.py "https://www.youtube.com/watch?v=VIDEO_ID" --mode local
python main.py "/path/to/input.mp4" --mode local          # local file, no YouTube
```

```python
from shorts_generator import generate_shorts

result = generate_shorts("/path/to/input.mp4", num_clips=5,
                         aspect_ratio="9:16", mode="local")
for short in result["shorts"]:
    print(short["score"], short["title"], short["clip_url"])
```

| Flag | Default | Notes |
|------|---------|-------|
| `--mode` | `api` | `local` runs on your machine (only the LLM call is remote); `api` uses MuAPI and needs `MUAPI_API_KEY` |
| `--num-clips` | `3` | How many shorts to render |
| `--aspect-ratio` | `9:16` | Any ratio; `1:1` for square |
| `--format` | `720` | Source download resolution |
| `--language` | auto | Force a Whisper language code |
| `--translate` | — | Translate subtitles (local mode only) |
| `--clip-duration` | — | `fixed:45` trims each clip; `dynamic:30-90` keeps only clips in range |
| `--output-height` | native | e.g. `1920` for a full 1080×1920 export (local mode only) |
| `--output-json` | — | Dump transcript + all candidates to a file |

The web UI always runs in local mode: API mode returns remote URLs with no word
timestamps, so it cannot support subtitle editing or re-renders.

### Downloading a source by hand

```bash
python scripts/download.py "https://www.youtube.com/watch?v=..."
python scripts/download.py "URL" --info      # duration and size, no download
```

Fetches to `downloads/` at 1080p, ready to upload. This is the workaround for a
server that cannot reach YouTube — see below.

---

## How it works

1. **Download** — `yt-dlp` for a URL, or the uploaded file directly. Sources are
   cached in `output/cache/`, so the same video is never fetched twice.
2. **Transcribe** — `faster-whisper` (CPU or CUDA) produces a transcript **with
   word timestamps**, cached as `source_<id>.words.json`. Word timing is what
   makes per-word caption highlighting and word-boundary trimming possible.
3. **Rank** — the LLM scans the transcript through a virality framework and emits
   scored candidates. Videos over 30 minutes are chunked with overlap so nothing
   is missed at a boundary; overlapping candidates are collapsed by score.
4. **Render** — each highlight is cut with input seeking, reframed with speaker
   tracking, captioned, and encoded. Frames are piped straight into a single
   ffmpeg H.264 pass: no intermediate file, and the result plays in a browser
   `<video>` tag.

### Output layout

```
output/
├── cache/                      shared across jobs — expensive to rebuild
│   ├── source_<video_id>.mp4
│   └── source_<video_id>.words.json
├── jobs/<job_id>/
│   ├── clip_<clip_id>_v001.mp4
│   ├── words_<clip_id>.json    caption overrides, if edited
│   └── clips.json              manifest
├── styles/                     saved subtitle presets
└── uploads/
```

Clips are versioned, so a re-render never overwrites the previous take.

---

## Configuration

Everything is environment variables, read from `.env` (see
[.env.example](.env.example), and [.env.docker.example](.env.docker.example) for
a deployment).

| Variable | Default | Notes |
|---|---|---|
| `LLM_PROVIDER` | `openai` | `openai` or `gemini` |
| `OPENAI_API_KEY` / `GEMINI_API_KEY` | — | Only the ranking step is remote |
| `OPENAI_MODEL` | `gpt-4o-mini` | **Set this to `gpt-4o`** |
| `LOCAL_WHISPER_MODEL` | `base` | `tiny` / `base` / `small` / `medium` / `large-v3` |
| `LOCAL_WHISPER_DEVICE` | `auto` | `auto` / `cpu` / `cuda` |
| `LOCAL_OUTPUT_DIR` | `output` | Resolved against the project root |
| `FFMPEG_BINARY` | — | Override binary discovery |
| `SHORTS_MODELS_DIR` | `models/` | Override where the detector model is loaded from |
| `YTDLP_COOKIES` | — | Path to a Netscape `cookies.txt` |
| `SHORTS_MAX_WORKERS` | `1` | Concurrent jobs; renders are CPU-bound |
| `SHORTS_USERNAME` / `SHORTS_PASSWORD_HASH` / `SHORTS_SECRET_KEY` | — | Login; see `scripts/hash_password.py` |

Highlight selection itself is editable in `shorts_generator/highlights.py`:
`VIRALITY_CRITERIA`, `HIGHLIGHT_SYSTEM_PROMPT`, and the chunking thresholds.

---

## Cross-platform notes

Developed on Windows, deployed on Linux, so anything that differs per OS is
resolved at runtime rather than hardcoded:

- **ffmpeg / ffprobe** — `FFMPEG_BINARY`, then `PATH`, then the usual install
  locations for the current OS, then an `imageio-ffmpeg` wheel.
- **Fonts** — a style references a *logical family* (`impact`, `bold-sans`,
  `geometric`, `condensed`). Bundled fonts win over system fonts, so the same
  style renders identically everywhere. An absolute path still works but is
  machine-specific and will not survive a move.
- **Paths** — `LOCAL_OUTPUT_DIR` resolves against the project root, not the
  working directory, so the CLI and a server started elsewhere agree. Manifests
  store paths relative to `output/` with forward slashes.
- **Missing assets raise.** A missing font or detector model is an error naming
  the fix, not a clip that silently ships with no subtitles or no tracking.

---

## Project structure

```
├── main.py                     CLI entry point
├── Dockerfile                  2-stage image; runs the test suites as build gates
├── docker-compose.yml          Portainer / Swarm stack
├── DEPLOY.md                   VPS deployment guide
├── fonts/                      portable subtitle fonts (committed)
├── models/                     YuNet face detector (committed)
├── scripts/
│   ├── doctor.py               environment check — run this first
│   ├── test_render.py          render + tracking + caption regression gate
│   ├── test_web.py             auth, middleware order and route gate
│   ├── download.py             fetch a source locally, for uploading
│   ├── hash_password.py        generate deployment credentials
│   └── fetch_fonts.py · fetch_models.py    restore committed assets
├── shorts_generator/
│   ├── runtime.py              cross-platform ffmpeg, font and model resolution
│   ├── workspace.py            output layout, job/clip ids, atomic manifests
│   ├── pipeline.py             mode dispatcher (api ↔ local)
│   ├── highlights.py           LLM virality ranking
│   ├── subtitles.py            THE caption renderer — preview and video both use it
│   ├── tracking.py             YuNet speaker tracking (detection + policy)
│   ├── preview.py              still-frame previews via the same renderer
│   ├── captions.py             per-clip caption overrides and word snapping
│   ├── styles.py               subtitle presets
│   └── local/                  offline backends: yt-dlp, faster-whisper, LLM, clipper
└── web/
    ├── app.py                  FastAPI: jobs, SSE, uploads, static
    ├── auth.py                 pbkdf2 login and session config
    ├── jobs.py                 in-process job runner, cancellation, re-render
    └── static/                 the frontend — plain HTML/CSS/JS, no build step
```

---

## Troubleshooting

### YouTube asks to confirm you're not a bot

```
ERROR: [youtube] xxxx: Sign in to confirm you're not a bot.
```

YouTube challenges requests from datacenter IP ranges, which is every VPS. **This
is not a bug and retrying does not help** — the same link works from a home
connection.

Three ways round it, cheapest first:

1. **Upload the file.** Fetch it on your own machine with
   `python scripts/download.py "URL"`, then use the *Subir archivo* tab. Nothing
   expires, nothing to maintain — and since it defaults to 1080p, the clips come
   out sharper than the 720p link path.
2. **Cookies.** Export a Netscape `cookies.txt` from a signed-in browser, mount
   it, and set `YTDLP_COOKIES=/cookies.txt`. Use a throwaway Google account:
   those cookies are a session, and YouTube flags accounts used from datacenter
   IPs. They last weeks at best.
3. **A residential proxy.** Paid, but no maintenance.

### Clips are 4 seconds long, all from the start of the video

The ranking model is too weak. Use `gpt-4o` and add
`--clip-duration dynamic:30-90` as a deterministic safety net.

### Whisper produced no segments

The video may have no detectable speech, or a language Whisper struggles with.
Pass `--language en` (or the right ISO-639-1 code) to skip auto-detection.

### Something else

```bash
python scripts/doctor.py
```

It checks the interpreter, every dependency, ffmpeg, fonts, the detector model
and your keys, and prints the exact command to fix whatever is missing.

---

## Development

Two suites, both used as Docker build gates. Neither needs network, API keys or a
sample video:

```bash
python scripts/test_render.py   # encoding, subtitles, previews, tracking, captions
python scripts/test_web.py      # auth, middleware order, public paths
```

`test_render.py` builds a synthetic clip with ffmpeg and asserts the output is
browser-playable H.264, that captions are actually burned in, that each preset
differs, and that the still preview lands within 3px of the encoded frame.
Tracking is verified with synthetic detections, since a synthetic video has no
faces.

---

## Credits and licence

A fork of [SamurAIGPT/AI-Youtube-Shorts-Generator](https://github.com/SamurAIGPT/AI-Youtube-Shorts-Generator),
extended with the web UI, the subtitle and caption editors, speaker tracking,
authentication and the deployment stack.

MIT licensed. The bundled fonts are SIL OFL 1.1; the YuNet model is MIT, from the
[OpenCV Model Zoo](https://github.com/opencv/opencv_zoo).
