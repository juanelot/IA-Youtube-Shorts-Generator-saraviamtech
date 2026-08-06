# AI Shorts Generator — single Python image, no Node build stage.
#
# The frontend is plain HTML/CSS/JS on purpose, so the whole app is one runtime.
# Two stages only to keep build tooling out of the final layer.

FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# opencv and faster-whisper ship wheels for this platform, but pip still needs
# a compiler if a transitive dependency has no wheel.
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY requirements.txt requirements-local.txt requirements-web.txt ./
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip \
    && /opt/venv/bin/pip install -r requirements-web.txt


FROM python:3.12-slim AS runtime

# ffmpeg is the only external binary the pipeline needs. libgl/libglib are
# opencv's runtime dependencies; without them `import cv2` fails at run time
# with an error that looks nothing like a missing system package.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        libgl1 \
        libglib2.0-0 \
        curl \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app
COPY shorts_generator/ ./shorts_generator/
COPY web/ ./web/
COPY scripts/ ./scripts/
COPY fonts/ ./fonts/
COPY main.py README.md ./

# Fonts are committed, so a build needs no network for them. Fetch anyway when
# the directory is empty (a shallow clone, or a future font added to the list).
RUN python scripts/fetch_fonts.py || echo "font fetch skipped — using committed fonts"

# Bake the Whisper model into the image. Without this the first job pays a
# multi-hundred-megabyte download while the user watches a progress bar stall.
ARG WHISPER_MODEL=small
ENV LOCAL_WHISPER_MODEL=${WHISPER_MODEL} \
    HF_HOME=/app/.cache/huggingface
RUN python -c "from faster_whisper import WhisperModel; WhisperModel('${WHISPER_MODEL}', device='cpu', compute_type='int8')"

# Fail the build if the image cannot actually render — cheaper to find here than
# after a deploy. Needs no network, no API keys, no sample video.
RUN python scripts/test_render.py

# The render gate never touches the web layer, so a missing web-only dependency
# still shipped an image that built green and then crashed on every start
# (itsdangerous, required by Starlette's SessionMiddleware). Importing the app
# resolves the whole graph — middleware, routers, job store — in one line.
RUN LOCAL_OUTPUT_DIR=/tmp/import-check python -c "import web.app" \
    && rm -rf /tmp/import-check \
    && echo "web app imports cleanly"

ENV LOCAL_OUTPUT_DIR=/data \
    SHORTS_HOST=0.0.0.0 \
    SHORTS_PORT=8000 \
    LOCAL_WHISPER_DEVICE=cpu

RUN mkdir -p /data && useradd --create-home --uid 10001 shorts \
    && chown -R shorts:shorts /app /data
USER shorts

VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1

CMD ["python", "-m", "web", "--host", "0.0.0.0", "--port", "8000", "--no-browser"]
