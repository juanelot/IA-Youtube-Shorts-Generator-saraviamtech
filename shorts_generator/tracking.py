"""Speaker tracking for the vertical reframe.

The crop window that turns a 16:9 source into a 9:16 clip has to follow whoever
is on screen. The original implementation used OpenCV's Haar cascade and moved
the window toward whichever face was nearest the last one. Three things made the
result wander visibly:

  * Haar returns no confidence, so a false positive counted as much as a face.
  * "Nearest to last" flips between two people the moment they cross, and each
    flip starts a slow pan to the other side of the frame.
  * A plain lerp with no dead zone chases every pixel of head movement, so a
    subject who simply leans produces continuous drift.

This module fixes all three, and splits into two halves so the interesting part
is testable without a video:

  * **detection** — YuNet (``cv2.FaceDetectorYN``) on a downscaled frame.
  * **policy** — :meth:`FaceTracker.choose` picks who to follow and
    :meth:`FaceTracker.advance` decides where the window actually goes. Both are
    pure functions over plain :class:`Detection` values, so the regression tests
    drive them with synthetic input instead of hoping a face shows up.
"""
import math
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from . import runtime


@dataclass(frozen=True)
class Detection:
    """One detected face, in source-frame pixels."""
    x: int
    y: int
    w: int
    h: int
    score: float = 1.0

    @property
    def center(self) -> Tuple[int, int]:
        return self.x + self.w // 2, self.y + self.h // 2

    @property
    def area(self) -> int:
        return max(0, self.w) * max(0, self.h)

    @property
    def prominence(self) -> float:
        """How much this face should attract the camera.

        Area alone would let a confident-but-distant face lose to a large false
        positive, so the score scales it.
        """
        return self.area * max(0.0, self.score)


@dataclass(frozen=True)
class TrackerConfig:
    """Tuning for the tracker. The defaults are what ship."""

    # ── detection ────────────────────────────────────────────────────────────
    score_threshold: float = 0.6      # YuNet confidence below this is discarded
    nms_threshold: float = 0.3
    top_k: int = 50
    detect_every: int = 5             # frames between detections
    detect_width: int = 640           # frames are downscaled to this before detecting

    # ── who to follow ────────────────────────────────────────────────────────
    # A face this far from the current lock (as a fraction of crop width) is a
    # different person, not the tracked one having moved.
    same_face_ratio: float = 0.45
    # A challenger must be this much more prominent, for this many consecutive
    # detections, before the camera abandons whoever it is following. Without
    # the hysteresis two similar faces trade the lock back and forth.
    switch_margin: float = 1.6
    switch_frames: int = 3
    # Frames without any usable detection before the lock is dropped and the
    # next detection is free to re-acquire anyone.
    reacquire_after: int = 45

    # ── where the window goes ────────────────────────────────────────────────
    # Movement inside the dead zone is ignored outright, which is what keeps a
    # talking head perfectly still instead of breathing with them.
    deadzone_ratio: float = 0.10      # of crop width
    smoothing: float = 0.18           # fraction of remaining distance per frame
    max_step_px: int = 28             # per-frame cap, so a cut cannot whip-pan


class FaceTracker:
    """Follows one speaker and reports where the crop window should sit.

    Usage per frame::

        cx, cy = tracker.update(frame, frame_idx)
        x0, y0 = tracker.crop_origin()

    ``update`` only runs the detector every ``detect_every`` frames; on the
    others it just advances the smoothing, which is why the window keeps moving
    fluidly at a fraction of the detection cost.
    """

    def __init__(
        self,
        src_w: int,
        src_h: int,
        crop_w: int,
        crop_h: int,
        config: Optional[TrackerConfig] = None,
        detector: Optional[object] = None,
    ) -> None:
        self.src_w = src_w
        self.src_h = src_h
        self.crop_w = crop_w
        self.crop_h = crop_h
        self.config = config or TrackerConfig()

        # Start centred: with no detection yet this is the least wrong guess,
        # and it is also where a source with no faces at all stays.
        self._position: Tuple[float, float] = (src_w / 2.0, src_h / 2.0)
        self._lock: Optional[Detection] = None
        self._misses = 0
        self._challenger_streak = 0
        self._challenger_center: Optional[Tuple[int, int]] = None

        self._detector = detector
        self._detect_scale = 1.0
        if detector is None:
            self._build_detector()

    # ── detection ────────────────────────────────────────────────────────────

    def _build_detector(self) -> None:
        import cv2  # type: ignore

        model = runtime.resolve_model()
        # Detecting on a downscaled copy is roughly 4x cheaper and costs nothing
        # in practice: a face worth framing is over 100px wide in a 720p source,
        # which is still ~50px after the downscale — far above YuNet's floor.
        width = min(self.config.detect_width, self.src_w)
        self._detect_scale = self.src_w / float(width)
        height = max(1, int(round(self.src_h / self._detect_scale)))
        self._detect_size = (width, height)
        self._detector = cv2.FaceDetectorYN.create(
            model, "", self._detect_size,
            self.config.score_threshold, self.config.nms_threshold, self.config.top_k,
        )

    def detect(self, frame) -> List[Detection]:
        """Run the detector on one frame, in source-frame coordinates."""
        import cv2  # type: ignore

        small = cv2.resize(frame, self._detect_size, interpolation=cv2.INTER_AREA)
        _, raw = self._detector.detect(small)
        if raw is None:
            return []

        scale = self._detect_scale
        detections: List[Detection] = []
        for row in raw:
            # YuNet rows are [x, y, w, h, 10 landmark values, score].
            score = float(row[14])
            if score < self.config.score_threshold:
                continue
            detections.append(Detection(
                x=int(row[0] * scale), y=int(row[1] * scale),
                w=int(row[2] * scale), h=int(row[3] * scale),
                score=score,
            ))
        return detections

    # ── policy: who to follow ────────────────────────────────────────────────

    def choose(self, detections: Sequence[Detection]) -> Optional[Detection]:
        """Pick the face to follow, honouring the current lock.

        Pure: depends only on the arguments and the tracker's lock state, so the
        tests drive it with hand-built detections.
        """
        usable = [d for d in detections if d.score >= self.config.score_threshold and d.area > 0]
        if not usable:
            self._misses += 1
            if self._misses >= self.config.reacquire_after:
                self._lock = None
                self._challenger_streak = 0
            return None

        self._misses = 0
        best = max(usable, key=lambda d: d.prominence)

        if self._lock is None:
            self._lock = best
            self._challenger_streak = 0
            return best

        # Is the tracked face still here? Anything within this radius of the
        # lock is treated as the same person having moved.
        radius = self.crop_w * self.config.same_face_ratio
        lx, ly = self._lock.center
        near = [d for d in usable if math.dist(d.center, (lx, ly)) <= radius]

        if not near:
            # Lost them in this detection. Hold the lock for a while rather than
            # jumping to whoever else is on screen — they may just have turned.
            self._misses += 1
            if self._misses >= self.config.reacquire_after:
                self._lock = best
                self._challenger_streak = 0
                return best
            return None

        incumbent = max(near, key=lambda d: d.prominence)

        # Someone else is markedly more prominent. Require them to stay that way
        # for several detections before handing the camera over.
        if best is not incumbent and best.prominence > incumbent.prominence * self.config.switch_margin:
            if (self._challenger_center is not None
                    and math.dist(best.center, self._challenger_center) <= radius):
                self._challenger_streak += 1
            else:
                self._challenger_streak = 1
            self._challenger_center = best.center
            if self._challenger_streak >= self.config.switch_frames:
                self._lock = best
                self._challenger_streak = 0
                self._challenger_center = None
                return best
        else:
            self._challenger_streak = 0
            self._challenger_center = None

        self._lock = incumbent
        return incumbent

    # ── policy: where the window goes ────────────────────────────────────────

    def advance(self, target: Optional[Tuple[int, int]]) -> Tuple[int, int]:
        """Move the window one frame toward ``target``. Returns the new centre.

        ``None`` holds position, which is what a frame with no usable detection
        should do — drifting back to centre would be a visible pan every time
        the subject turns their head.
        """
        px, py = self._position
        if target is None:
            return int(px), int(py)

        tx, ty = target
        dx, dy = tx - px, ty - py
        distance = math.hypot(dx, dy)
        deadzone = self.crop_w * self.config.deadzone_ratio
        if distance <= deadzone:
            return int(px), int(py)

        # Chase only the part of the error that sticks out of the dead zone, so
        # the window eases in instead of snapping the moment it is exceeded.
        excess = (distance - deadzone) / distance
        step_x = dx * excess * self.config.smoothing
        step_y = dy * excess * self.config.smoothing

        step = math.hypot(step_x, step_y)
        if step > self.config.max_step_px:
            scale = self.config.max_step_px / step
            step_x *= scale
            step_y *= scale

        self._position = (px + step_x, py + step_y)
        return int(self._position[0]), int(self._position[1])

    # ── per-frame entry point ────────────────────────────────────────────────

    def update(self, frame, frame_idx: int) -> Tuple[int, int]:
        """Detect (periodically), choose, and advance. Returns the crop centre."""
        target: Optional[Tuple[int, int]] = None
        if frame_idx % self.config.detect_every == 0:
            chosen = self.choose(self.detect(frame))
            if chosen is not None:
                target = chosen.center
        elif self._lock is not None:
            target = self._lock.center
        return self.advance(target)

    def crop_origin(self) -> Tuple[int, int]:
        """Top-left corner of the crop window, clamped inside the frame."""
        cx, cy = int(self._position[0]), int(self._position[1])
        x0 = max(0, min(self.src_w - self.crop_w, cx - self.crop_w // 2))
        y0 = max(0, min(self.src_h - self.crop_h, cy - self.crop_h // 2))
        return x0, y0
