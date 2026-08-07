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

# Bake the Whisper model into the image. Without this the first job pays a
# multi-hundred-megabyte download while the user watches a progress bar stall.
#
# Deliberately ABOVE the source COPY: Docker invalidates every layer below a
# changed one, so with this underneath, editing a single .py re-downloaded the
# whole model on each rebuild. Only the model name can invalidate it now.
ARG WHISPER_MODEL=small
ENV LOCAL_WHISPER_MODEL=${WHISPER_MODEL} \
    HF_HOME=/app/.cache/huggingface
RUN python -c "from faster_whisper import WhisperModel; WhisperModel('${WHISPER_MODEL}', device='cpu', compute_type='int8')"

COPY shorts_generator/ ./shorts_generator/
COPY web/ ./web/
COPY scripts/ ./scripts/
COPY fonts/ ./fonts/
COPY models/ ./models/
COPY main.py README.md ./

# Fonts and the face detection model are committed, so a build needs no network
# for them. Fetch anyway when a directory is empty (a shallow clone, or a new
# asset added to either list).
RUN python scripts/fetch_fonts.py || echo "font fetch skipped — using committed fonts"
RUN python scripts/fetch_models.py || echo "model fetch skipped — using committed model"

# Fail the build if the image cannot actually render — cheaper to find here than
# after a deploy. Needs no network, no API keys, no sample video.
RUN python scripts/test_render.py

# The render gate never touches the web layer, and two separate failures shipped
# green images that died in production: an undeclared itsdangerous (crash at
# import) and SessionMiddleware registered inside the login gate (500 on every
# protected page). Neither is visible on a dev machine, where no password is
# configured and the auth path never executes — so this drives the whole login
# flow with auth actually enabled.
RUN python scripts/test_web.py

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
