"""Self-contained render regression test.

Builds a synthetic clip with ffmpeg, renders it through the real pipeline, and
checks the things that have actually broken before:

  1. output is browser-playable H.264 / yuv420p at the requested size
  2. subtitles are burned (they once vanished silently on a cache hit)
  3. every built-in preset renders and looks different from the others
  4. the still-frame preview places captions where the video does — the promise
     the style editor is built on

No network, no API keys, no sample video needed. Run it on a new laptop or in a
Docker build:

    python scripts/test_render.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from shorts_generator import captions, preview, runtime, styles, subtitles, tracking  # noqa: E402
from shorts_generator.local.clipper import crop_clip_local  # noqa: E402
from shorts_generator.subtitles import SubtitleStyle  # noqa: E402

WORDS = [
    {"word": w, "start": 0.4 + i * 0.45, "end": 0.4 + i * 0.45 + 0.4}
    for i, w in enumerate("prueba de subtitulos quemados palabra por palabra".split())
]

failures: list[str] = []


def check(condition: bool, label: str, detail: str = "") -> bool:
    status = "ok  " if condition else "FAIL"
    print(f"  [{status}] {label}" + (f" — {detail}" if detail else ""))
    if not condition:
        failures.append(label)
    return condition


def make_source(path: Path, seconds: int = 6) -> None:
    """A moving synthetic clip — no sample video to download or commit."""
    subprocess.run(
        [runtime.ffmpeg_path(), "-y", "-v", "error",
         "-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate=30:duration={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
         "-shortest", str(path)],
        check=True, capture_output=True,
    )


def probe(path: Path) -> dict:
    result = subprocess.run(
        [runtime.ffprobe_path(), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=codec_name,width,height,pix_fmt",
         "-of", "default=noprint_wrappers=1:nokey=0", str(path)],
        capture_output=True, text=True, check=True,
    )
    return dict(line.split("=", 1) for line in result.stdout.strip().splitlines() if "=" in line)


def frame_of(path: Path, index: int, out: Path) -> np.ndarray:
    subprocess.run(
        [runtime.ffmpeg_path(), "-y", "-v", "error", "-i", str(path),
         "-vf", f"select=eq(n\\,{index})", "-vsync", "0", "-frames:v", "1", str(out)],
        check=True, capture_output=True,
    )
    return np.asarray(Image.open(out).convert("RGB"))


def ink_mask(image: np.ndarray) -> np.ndarray:
    """Near-white pixels — caption text on any of the synthetic backgrounds."""
    return (image[..., 0] > 235) & (image[..., 1] > 235) & (image[..., 2] > 235)


def bbox(mask: np.ndarray):
    ys, xs = np.where(mask)
    if not len(xs):
        return None
    return int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())


def main() -> int:
    if not runtime.find_binary("ffmpeg") or not runtime.find_binary("ffprobe"):
        print("ffmpeg/ffprobe not found — cannot run render tests.")
        return 1

    workdir = Path(tempfile.mkdtemp(prefix="shorts-test-"))
    try:
        source = workdir / "source.mp4"
        print(f"Building synthetic source in {workdir}")
        make_source(source)

        # ── 1. default render ────────────────────────────────────────────────
        print("\nDefault style render")
        out = workdir / "default.mp4"
        crop_clip_local(str(source), 0.0, 4.0, "9:16", str(out),
                        word_events=WORDS, output_height=1280)
        info = probe(out)
        check(info.get("codec_name") == "h264", "codec is H.264", info.get("codec_name", "?"))
        check(info.get("pix_fmt") == "yuv420p", "pixel format is yuv420p", info.get("pix_fmt", "?"))
        check((info.get("width"), info.get("height")) == ("720", "1280"),
              "exact 720x1280 output", f"{info.get('width')}x{info.get('height')}")

        subtitled = frame_of(out, 45, workdir / "f45.png")
        band = subtitled[int(subtitled.shape[0] * 0.6):]
        check(ink_mask(band).sum() > 300, "subtitles are burned into the frame",
              f"{int(ink_mask(band).sum())} ink pixels in the caption band")

        # ── 2. subtitles can be turned off ───────────────────────────────────
        print("\nSubtitles disabled")
        plain = workdir / "plain.mp4"
        crop_clip_local(str(source), 0.0, 3.0, "9:16", str(plain),
                        word_events=WORDS, style=SubtitleStyle(enabled=False))
        plain_band = frame_of(plain, 45, workdir / "plain45.png")
        plain_band = plain_band[int(plain_band.shape[0] * 0.6):]
        check(ink_mask(plain_band).sum() < ink_mask(band).sum(),
              "disabled style draws fewer caption pixels")

        # ── 3. every preset renders, and they differ ─────────────────────────
        print("\nBuilt-in presets")
        signatures = {}
        for name in subtitles.BUILTIN_PRESETS:
            style = styles.get_preset(name)
            png = preview.render_preview(str(source), timestamp=2.0, aspect_ratio="9:16",
                                         style=style, word_events=WORDS, max_height=0)
            (workdir / f"preset_{name}.png").write_bytes(png)
            image = np.asarray(Image.open(workdir / f"preset_{name}.png").convert("RGB"))
            signatures[name] = bbox(ink_mask(image[int(image.shape[0] * 0.5):]))
            check(signatures[name] is not None, f"preset '{name}' draws captions")
        check(len(set(map(str, signatures.values()))) == len(signatures),
              "each preset produces a distinct layout",
              " ".join(f"{k}={v}" for k, v in signatures.items()))

        # ── 4. preview matches the encoded video ─────────────────────────────
        print("\nPreview fidelity (the style editor's core promise)")
        frame_index = 45
        timestamp = frame_index / 30.0
        png = preview.render_preview(str(source), timestamp=timestamp, aspect_ratio="9:16",
                                     style=SubtitleStyle(), word_events=WORDS, max_height=0)
        (workdir / "preview.png").write_bytes(png)
        preview_image = np.asarray(Image.open(workdir / "preview.png").convert("RGB"))

        native = workdir / "native.mp4"
        crop_clip_local(str(source), 0.0, 4.0, "9:16", str(native), word_events=WORDS)
        rendered = frame_of(native, frame_index, workdir / "native45.png")

        check(preview_image.shape == rendered.shape, "preview and render share dimensions",
              f"{preview_image.shape} vs {rendered.shape}")

        lower = slice(int(preview_image.shape[0] * 0.6), preview_image.shape[0])
        preview_box = bbox(ink_mask(preview_image[lower]))
        render_box = bbox(ink_mask(rendered[lower]))
        if preview_box and render_box:
            drift = max(abs(a - b) for a, b in zip(preview_box, render_box))
            check(drift <= 3, "caption position matches within 3px",
                  f"preview={preview_box} render={render_box} drift={drift}px")
        else:
            check(False, "caption position matches", f"preview={preview_box} render={render_box}")

        # ── 5. caption editing rules ─────────────────────────────────────────
        print("\nCaption editing")
        original = [
            {"word": "teh", "start": 1.0, "end": 1.4},
            {"word": "quick", "start": 1.4, "end": 1.8},
            {"word": "fox", "start": 1.8, "end": 2.2},
        ]
        edited = captions.apply_edits(original, [
            {"word": "the best ever", "source": 0},   # one slot -> three words
            {"word": "quick", "source": 1},
            {"word": "", "source": 2},                # deleted
        ])
        check([w["word"] for w in edited] == ["the", "best", "ever", "quick"],
              "replacement splits and deletion removes",
              " ".join(w["word"] for w in edited))
        check(abs(edited[0]["start"] - 1.0) < 1e-6 and abs(edited[2]["end"] - 1.4) < 1e-3,
              "split words stay inside the original slot",
              f"{edited[0]['start']}..{edited[2]['end']} (was 1.0..1.4)")
        widths = [round(w["end"] - w["start"], 3) for w in edited[:3]]
        check(max(widths) - min(widths) < 0.005, "split durations are even", str(widths))

        boundary = [
            {"word": "a", "start": 0.0, "end": 1.0},
            {"word": "b", "start": 1.0, "end": 2.0},
            {"word": "c", "start": 2.0, "end": 3.0},
        ]
        check([w["word"] for w in captions.words_in_range(boundary, 1.4, 3.0)] == ["b", "c"],
              "a straddling word belongs to the side it mostly sits on")
        check(captions.snap_to_word(boundary, 1.3, "start") == 1.0,
              "trim handles snap to word boundaries")

        # ── 6. edited captions reach the encoded video ───────────────────────
        print("\nEdited captions are what gets burned")
        # Two words, so at t=1.5 the second is the active (highlighted) one and
        # the first is still drawn in the base colour — ink_mask looks for white,
        # and a lone word would be yellow because it is the word being spoken.
        custom = [
            {"word": "ZZZ", "start": 0.5, "end": 1.0},
            {"word": "QQQ", "start": 1.4, "end": 3.5},
        ]
        edited_clip = workdir / "edited.mp4"
        crop_clip_local(str(source), 0.0, 4.0, "9:16", str(edited_clip),
                        word_events=custom, style=SubtitleStyle(font_scale=0.16))
        marker_frame = frame_of(edited_clip, 45, workdir / "edited45.png")
        marker_band = marker_frame[int(marker_frame.shape[0] * 0.6):]

        baseline = preview.render_preview(str(source), timestamp=1.5, aspect_ratio="9:16",
                                          style=SubtitleStyle(font_scale=0.16),
                                          word_events=custom, max_height=0)
        (workdir / "marker_preview.png").write_bytes(baseline)
        marker_preview = np.asarray(Image.open(workdir / "marker_preview.png").convert("RGB"))
        preview_band = marker_preview[int(marker_preview.shape[0] * 0.6):]

        pv, rv = bbox(ink_mask(preview_band)), bbox(ink_mask(marker_band))
        check(pv is not None and rv is not None, "custom word list is rendered")
        if pv and rv:
            check(max(abs(a - b) for a, b in zip(pv, rv)) <= 3,
                  "custom captions land in the same place as the preview",
                  f"preview={pv} render={rv}")

        # ── 7. speaker tracking policy ───────────────────────────────────────
        # The synthetic source has no faces, so detection quality cannot be
        # asserted here. What can — and what actually regressed before — is the
        # policy: who the camera follows and how the window moves. Both are pure
        # functions over Detection values, so they run on hand-built input.
        print("\nSpeaker tracking")
        check(runtime.has_model(), "face detection model is present",
              runtime.FACE_DETECTOR_MODEL)
        try:
            tracking.FaceTracker(1280, 720, 405, 720)
            check(True, "YuNet detector builds from the bundled model")
        except Exception as exc:  # noqa: BLE001 - reported, not raised
            check(False, "YuNet detector builds from the bundled model", str(exc))

        def fresh():
            # detector=object() skips model loading: these tests exercise policy.
            return tracking.FaceTracker(1280, 720, 405, 720, detector=object())

        big = tracking.Detection(820, 280, 160, 160, 0.95)     # far right, prominent
        small = tracking.Detection(240, 300, 120, 120, 0.95)   # left, the one we lock

        t = fresh()
        check(t.choose([small, big]) is big, "with no lock, the camera takes the most prominent face")

        t = fresh()
        t.choose([small])                                       # lock onto the small face
        near_rival = tracking.Detection(820, 280, 130, 130, 0.95)   # bigger, but under the margin
        picked = t.choose([small, near_rival])
        check(picked is small, "a slightly bigger face does not steal the lock",
              f"picked {picked.center if picked else None}")

        t = fresh()
        t.choose([small])
        seen = [t.choose([small, big]) for _ in range(tracking.TrackerConfig().switch_frames)]
        check(seen[0] is small and seen[-1] is big,
              "a clearly bigger face wins only after the hysteresis window",
              f"{[s.center[0] if s else None for s in seen]}")

        t = fresh()
        check(t.choose([tracking.Detection(240, 300, 120, 120, 0.2)]) is None,
              "detections below the confidence threshold are discarded")

        t = fresh()
        start = t.advance(None)
        check(t.advance((start[0] + 20, start[1])) == start,
              "movement inside the dead zone does not move the window")

        t = fresh()
        start = t.advance(None)
        moved = t.advance((start[0] + 500, start[1]))
        step = moved[0] - start[0]
        check(0 < step <= tracking.TrackerConfig().max_step_px + 1,
              "a large jump is capped at the per-frame step limit", f"{step}px")

        t = fresh()
        for _ in range(200):
            t.advance((1000, 360))
        settled = t.advance((1000, 360))
        deadzone = 405 * tracking.TrackerConfig().deadzone_ratio
        check(abs(settled[0] - 1000) <= deadzone + 1,
              "the window converges on a held target", f"x={settled[0]} target=1000")

        t = fresh()
        for _ in range(200):
            t.advance((5000, 5000))                             # far outside the frame
        x0, y0 = t.crop_origin()
        check(0 <= x0 <= 1280 - 405 and 0 <= y0 <= 0,
              "the crop window stays inside the frame", f"origin=({x0}, {y0})")

        # ── 8. download cookies ──────────────────────────────────────────────
        # Cookies are the only way a VPS gets past YouTube's datacenter block,
        # and a mistake here is invisible: the download just fails the same way
        # it did without them.
        print("\nDownload cookies")
        from shorts_generator.local import downloader  # noqa: PLC0415

        saved = {k: os.environ.get(k) for k in
                 (downloader.COOKIE_FILE_ENV, downloader.COOKIE_BROWSER_ENV)}
        try:
            for key in saved:
                os.environ.pop(key, None)
            check(downloader.cookie_options() == {}, "no cookie settings by default")

            cookie_file = workdir / "cookies.txt"
            cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
            os.environ[downloader.COOKIE_FILE_ENV] = str(cookie_file)
            check(downloader.cookie_options().get("cookiefile") == str(cookie_file),
                  "a cookies.txt path reaches yt-dlp as cookiefile")

            os.environ[downloader.COOKIE_FILE_ENV] = str(workdir / "does-not-exist.txt")
            check("cookiefile" not in downloader.cookie_options(),
                  "a missing cookies file is dropped instead of passed on")

            os.environ.pop(downloader.COOKIE_FILE_ENV)
            os.environ[downloader.COOKIE_BROWSER_ENV] = "firefox:default"
            check(downloader.cookie_options().get("cookiesfrombrowser") == ("firefox", "default"),
                  "browser cookie specs are split into yt-dlp's tuple form")
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

        real_error = ("ERROR: [youtube] ihz4FzYnhIc: Sign in to confirm you're not a bot. "
                      "Use --cookies-from-browser or --cookies for the authentication.")
        check(downloader._is_bot_check(real_error),
              "the datacenter block is recognised and explained")
        check(not downloader._is_bot_check("HTTP Error 404: Not Found"),
              "an unrelated download error is left alone")

        print(f"\n{len(failures)} failure(s)")
        if failures:
            for name in failures:
                print(f"  - {name}")
            return 1
        print("All render checks passed.")
        return 0
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
