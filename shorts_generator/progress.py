"""Progress reporting for long pipeline runs.

The CLI prints to stdout; a web server needs structured events it can stream to
a browser. Both are served by one optional callback threaded through the
pipeline — when it is absent (the CLI default) reporting costs nothing.

Events are plain dicts so they serialise straight to JSON for SSE:

    {"stage": "transcribe", "percent": 42.0, "message": "...", "status": "running"}
"""
from typing import Callable, Dict, Optional

# Ordered so a UI can render a checklist without hardcoding the pipeline.
STAGES = ("download", "transcribe", "highlights", "render")

STAGE_LABELS = {
    "download": "Download source",
    "transcribe": "Transcribe audio",
    "highlights": "Find viral moments",
    "render": "Render vertical clips",
}

EventCallback = Callable[[Dict], None]


class Progress:
    """Emits stage events. A Progress with no callback is a silent no-op."""

    def __init__(self, callback: Optional[EventCallback] = None):
        self._callback = callback

    @property
    def enabled(self) -> bool:
        return self._callback is not None

    def emit(
        self,
        stage: str,
        percent: Optional[float] = None,
        message: str = "",
        status: str = "running",
        **extra,
    ) -> None:
        if self._callback is None:
            return
        event = {"stage": stage, "status": status, "message": message}
        if percent is not None:
            event["percent"] = max(0.0, min(100.0, float(percent)))
        event.update(extra)
        try:
            self._callback(event)
        except Exception:
            # A broken consumer must never take down a render that is minutes in.
            pass

    def start(self, stage: str, message: str = "", **extra) -> None:
        self.emit(stage, 0.0, message or STAGE_LABELS.get(stage, stage), status="running", **extra)

    def done(self, stage: str, message: str = "", **extra) -> None:
        self.emit(stage, 100.0, message, status="done", **extra)

    def fail(self, stage: str, message: str, **extra) -> None:
        self.emit(stage, None, message, status="failed", **extra)


NULL_PROGRESS = Progress()
