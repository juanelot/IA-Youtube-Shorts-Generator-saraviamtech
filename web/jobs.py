"""In-process job runner.

One worker thread runs one pipeline at a time. State lives in memory and is
mirrored to ``output/jobs/<job_id>/job.json`` after every event, so a browser
refresh — or a server restart — recovers finished results.

Deliberately no Celery/Redis: this is a single-user tool, and the heavy work
(ffmpeg subprocesses, OpenCV, faster-whisper) releases the GIL, so a thread is
enough. A broker would mean two more processes to run on Windows and in Docker.
"""
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from shorts_generator import workspace
from shorts_generator.local.clipper import RenderCancelled
from shorts_generator.pipeline import generate_shorts
from shorts_generator.progress import STAGES, STAGE_LABELS, Progress
from shorts_generator.styles import resolve_style

MAX_EVENTS = 2000


@dataclass
class Job:
    """A pipeline run. Mutated by the worker thread, read by request handlers."""
    id: str
    params: Dict
    status: str = "queued"           # queued | running | done | failed | cancelled
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    error: Optional[str] = None
    events: List[Dict] = field(default_factory=list)
    stages: Dict[str, Dict] = field(default_factory=dict)
    result: Optional[Dict] = None
    cancel_requested: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def raise_if_cancelled(self) -> None:
        """Checkpoint called between stages and during the render loop."""
        if self.cancel_requested:
            raise RenderCancelled("cancelled by the user")

    def snapshot(self) -> Dict:
        with self._lock:
            return {
                "id": self.id,
                "params": self.params,
                "status": self.status,
                "created_at": self.created_at,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "error": self.error,
                "cancel_requested": self.cancel_requested,
                "stages": [
                    {
                        "key": key,
                        "label": STAGE_LABELS.get(key, key),
                        **self.stages.get(key, {"status": "pending"}),
                    }
                    for key in STAGES
                ],
                "event_count": len(self.events),
                "result": self.result,
            }

    def events_since(self, last_id: int) -> List[Dict]:
        with self._lock:
            return [e for e in self.events if e["id"] > last_id]


class JobStore:
    """Registry + executor. One instance per server process."""

    def __init__(self, max_workers: int = 1):
        self._jobs: Dict[str, Job] = {}
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="pipeline")
        self._counter = 0
        self.recover_stale()

    # ── persistence ──────────────────────────────────────────────────────────

    def _job_file(self, job_id: str):
        return workspace.job_dir(job_id) / "job.json"

    def _persist(self, job: Job) -> None:
        try:
            payload = job.snapshot()
            # Trim the transcript: it is huge and the browser never needs it here.
            if payload.get("result"):
                payload["result"] = _slim_result(payload["result"])
            payload["events"] = job.events[-200:]
            workspace.write_json(self._job_file(job.id), payload)
        except OSError:
            pass

    def recover_stale(self) -> int:
        """Mark jobs left 'running' by a killed server as interrupted."""
        recovered = 0
        jobs_root = workspace.jobs_dir()
        if not jobs_root.is_dir():
            return 0
        for entry in jobs_root.iterdir():
            job_file = entry / "job.json"
            if not job_file.is_file():
                continue
            data = workspace.read_json(job_file)
            if not isinstance(data, dict):
                continue
            if data.get("status") in ("running", "queued"):
                data["status"] = "failed"
                data["error"] = "Interrupted — the server stopped while this job was running."
                data["finished_at"] = data.get("finished_at") or time.time()
                workspace.write_json(job_file, data)
                recovered += 1
        return recovered

    def history(self, limit: int = 50) -> List[Dict]:
        """Persisted jobs, newest first. Live jobs win over their file copy."""
        entries: Dict[str, Dict] = {}
        jobs_root = workspace.jobs_dir()
        if jobs_root.is_dir():
            for entry in jobs_root.iterdir():
                data = workspace.read_json(entry / "job.json")
                if isinstance(data, dict) and data.get("id"):
                    data.pop("events", None)
                    entries[data["id"]] = data
        with self._lock:
            live = list(self._jobs.values())
        for job in live:
            snapshot = job.snapshot()
            snapshot["result"] = _slim_result(snapshot["result"]) if snapshot.get("result") else None
            entries[job.id] = snapshot
        ordered = sorted(entries.values(), key=lambda d: d.get("created_at") or 0, reverse=True)
        return ordered[:limit]

    # ── lifecycle ────────────────────────────────────────────────────────────

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def get_snapshot(self, job_id: str) -> Optional[Dict]:
        job = self.get(job_id)
        if job:
            snapshot = job.snapshot()
            if snapshot.get("result"):
                snapshot["result"] = _slim_result(snapshot["result"])
            return snapshot
        data = workspace.read_json(self._job_file(job_id))
        return data if isinstance(data, dict) else None

    def submit(self, params: Dict) -> Job:
        job_id = workspace.new_job_id()
        job = Job(id=job_id, params=params)
        with self._lock:
            self._jobs[job_id] = job
        self._append(job, {"stage": "queued", "status": "queued", "message": "waiting for a worker"})
        self._executor.submit(self._run, job)
        return job

    def submit_rerender(self, source_job_id: str, spec: Dict) -> Job:
        """Re-render clips of an existing job with a new style and/or trim.

        Runs on the same single worker, but skips download, transcription and
        the LLM entirely — the cached source and transcript are reused.
        """
        job_id = workspace.new_job_id()
        job = Job(id=job_id, params={"rerender_of": source_job_id, **spec})
        with self._lock:
            self._jobs[job_id] = job
        self._append(job, {"stage": "queued", "status": "queued", "message": "waiting for a worker"})
        self._executor.submit(self._run_rerender, job, source_job_id, spec)
        return job

    def _run_rerender(self, job: Job, source_job_id: str, spec: Dict) -> None:
        from shorts_generator import captions
        from shorts_generator.local.clipper import crop_highlights_local
        from shorts_generator.styles import resolve_style

        job.status = "running"
        job.started_at = time.time()
        self._append(job, {"stage": "start", "status": "running",
                           "message": f"re-rendering clips from job {source_job_id}"})

        try:
            source_dir = workspace.job_dir(source_job_id, create=False)
            manifest = workspace.read_json(source_dir / "clips.json")
            if not isinstance(manifest, dict):
                raise RuntimeError(f"job {source_job_id} has no clips manifest to re-render")

            source_path = (workspace.output_root() / manifest["source"]).resolve()
            if not source_path.is_file():
                raise RuntimeError(f"cached source is gone: {manifest['source']}")

            transcript = workspace.read_json(workspace.transcript_paths(str(source_path))["json"])
            word_events = (transcript or {}).get("words") or []

            wanted = set(spec.get("clip_ids") or [])
            clips = [c for c in manifest.get("clips", []) if not wanted or c.get("clip_id") in wanted]
            if not clips:
                raise RuntimeError("no matching clips to re-render")

            # Trim overrides apply when a single clip is targeted.
            if len(clips) == 1:
                if spec.get("start_time") is not None:
                    clips[0] = {**clips[0], "start_time": float(spec["start_time"])}
                if spec.get("end_time") is not None:
                    clips[0] = {**clips[0], "end_time": float(spec["end_time"])}

            # Per-clip caption edits override the shared transcript.
            clips = [
                {**clip, "word_events": captions.resolve_clip_words(
                    source_dir, clip.get("clip_id", ""), word_events)}
                for clip in clips
            ]

            style = resolve_style(spec.get("preset"), spec.get("style"))
            total = len(clips)

            self._append(job, {"stage": "download", "status": "done", "percent": 100.0,
                               "message": "cached source reused"})
            self._append(job, {"stage": "transcribe", "status": "done", "percent": 100.0,
                               "message": f"cached transcript reused ({len(word_events)} words)"})
            self._append(job, {"stage": "highlights", "status": "done", "percent": 100.0,
                               "message": "reusing existing clip selection"})
            self._append(job, {"stage": "render", "status": "running", "percent": 0.0,
                               "message": f"re-rendering {total} clip(s)"})

            def on_progress(index: int, percent: float, title: str) -> None:
                overall = ((index - 1) + percent / 100.0) / max(1, total) * 100.0
                self._append(job, {"stage": "render", "status": "running", "percent": overall,
                                   "message": f"clip {index}/{total}: {title}"})
                job.raise_if_cancelled()

            shorts = crop_highlights_local(
                str(source_path),
                clips,
                aspect_ratio=manifest.get("aspect_ratio", "9:16"),
                word_events=word_events or None,
                job_id=source_job_id,          # new versions land beside the originals
                output_height=spec.get("output_height") or manifest.get("output_height"),
                on_progress=on_progress,
                style=style,
            )
            rendered = sum(1 for s in shorts if s.get("clip_url"))
            self._append(job, {"stage": "render", "status": "done", "percent": 100.0,
                               "message": f"{rendered} of {total} clips re-rendered"})

            job.result = {
                "mode": "local",
                "job_id": source_job_id,
                "rerender_of": source_job_id,
                "source_video_url": str(source_path),
                "transcript": transcript or {},
                "highlights": clips,
                "shorts": shorts,
            }
            job.status = "done"
            self._append(job, {"stage": "finished", "status": "done",
                               "message": f"{rendered} clips re-rendered"})
        except RenderCancelled:
            job.status = "cancelled"
            job.error = "Cancelled before finishing."
            self._append(job, {"stage": "finished", "status": "cancelled", "message": job.error})
        except Exception as exc:
            job.status = "failed"
            job.error = str(exc) or exc.__class__.__name__
            traceback.print_exc()
            self._append(job, {"stage": "finished", "status": "failed", "message": job.error})
        finally:
            job.finished_at = time.time()
            self._persist(job)

    def _append(self, job: Job, event: Dict) -> None:
        with job._lock:
            self._counter += 1
            event = {**event, "id": self._counter, "at": time.time()}
            job.events.append(event)
            if len(job.events) > MAX_EVENTS:
                del job.events[: len(job.events) - MAX_EVENTS]
            stage = event.get("stage")
            if stage in STAGES:
                job.stages[stage] = {
                    "status": event.get("status", "running"),
                    "percent": event.get("percent"),
                    "message": event.get("message", ""),
                }
        self._persist(job)

    def cancel(self, job_id: str) -> bool:
        """Ask a running job to stop at its next checkpoint."""
        job = self.get(job_id)
        if job is None or job.status in ("done", "failed", "cancelled"):
            return False
        job.cancel_requested = True
        self._append(job, {"stage": "cancel", "status": "running",
                           "message": "cancelling at the next checkpoint"})
        return True

    def _progress_with_cancel(self, job: Job):
        """Progress callback that also enforces cancellation.

        The render loop calls this every 30 frames, which doubles as the
        checkpoint that lets a minutes-long encode be aborted promptly.
        """
        def callback(event: Dict) -> None:
            self._append(job, event)
            job.raise_if_cancelled()
        return Progress(callback)

    def _run(self, job: Job) -> None:
        job.status = "running"
        job.started_at = time.time()
        self._append(job, {"stage": "start", "status": "running", "message": "pipeline started"})

        try:
            result = generate_shorts(
                youtube_url=job.params["url"],
                num_clips=int(job.params.get("num_clips", 3)),
                aspect_ratio=job.params.get("aspect_ratio", "9:16"),
                download_format=str(job.params.get("download_format", "720")),
                language=job.params.get("language") or None,
                mode="local",
                clip_duration=job.params.get("clip_duration") or None,
                translate=job.params.get("translate") or None,
                job_id=job.id,
                output_height=job.params.get("output_height") or None,
                llm_provider=job.params.get("llm_provider") or None,
                llm_model=job.params.get("llm_model") or None,
                style=resolve_style(job.params.get("preset"), job.params.get("style")),
                progress=self._progress_with_cancel(job),
            )
            job.result = result
            job.status = "done"
            self._append(job, {"stage": "finished", "status": "done",
                               "message": f"{len(result.get('shorts', []))} clips ready"})
        except RenderCancelled:
            job.status = "cancelled"
            job.error = "Cancelled before finishing."
            self._append(job, {"stage": "finished", "status": "cancelled", "message": job.error})
        except Exception as exc:
            job.status = "failed"
            job.error = str(exc) or exc.__class__.__name__
            traceback.print_exc()
            self._append(job, {"stage": "finished", "status": "failed", "message": job.error})
        finally:
            job.finished_at = time.time()
            self._persist(job)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)


def _slim_result(result: Optional[Dict]) -> Optional[Dict]:
    """Drop the transcript from a result before sending it to the browser.

    A 15-minute video carries ~2700 word entries; the gallery needs none of them.
    The full transcript stays on disk in output/cache/.
    """
    if not result:
        return result
    transcript = result.get("transcript") or {}
    slim = {key: value for key, value in result.items() if key != "transcript"}
    slim["transcript_summary"] = {
        "duration": transcript.get("duration"),
        "segments": len(transcript.get("segments", [])),
        "words": len(transcript.get("words", [])),
    }
    slim["shorts"] = [
        {key: value for key, value in short.items() if key != "clip_url"}
        | {"clip_path": short.get("clip_path"), "error": short.get("error")}
        for short in result.get("shorts", [])
    ]
    return slim
