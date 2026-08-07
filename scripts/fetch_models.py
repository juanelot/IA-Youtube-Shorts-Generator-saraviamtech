"""Download the face detection model into models/.

YuNet is a ~230 KB ONNX network that OpenCV runs through cv2.FaceDetectorYN. It
replaces the Haar cascade that used to drive the vertical reframe: Haar ships
with OpenCV so it needed no download, but it misses profile views, fires on
false positives, and gives no confidence score to filter them with — which is
what made the crop wander between people mid-clip.

The model is committed to the repo, so a normal clone or Docker build needs no
network. Run this only to restore it or to pick up a newer revision:

    python scripts/fetch_models.py

Licensed MIT by the OpenCV project (opencv_zoo), redistributable.
Only the standard library is used, so this works before any pip install.
"""
import hashlib
import sys
import urllib.error
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MODELS_DIR = PROJECT_ROOT / "models"

# opencv_zoo keeps its .onnx files in Git LFS, so raw.githubusercontent.com
# serves a 131-byte pointer text file instead of the model. The /media/ host is
# the endpoint that resolves LFS objects to their real content.
OPENCV_ZOO_RAW = "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models"

MODELS = [
    # (destination filename, source URL, why it is in the set)
    ("face_detection_yunet_2023mar.onnx",
     f"{OPENCV_ZOO_RAW}/face_detection_yunet/face_detection_yunet_2023mar.onnx",
     "YuNet face detector — scored detections for stable speaker tracking"),
]

LICENSE_NOTE = """\
Models in this directory are fetched by scripts/fetch_models.py from the OpenCV
Model Zoo (https://github.com/opencv/opencv_zoo) and are MIT licensed.

face_detection_yunet_2023mar.onnx drives the vertical reframe. It is loaded
through cv2.FaceDetectorYN and returns a confidence score per face, which is
what lets the tracker ignore weak detections instead of chasing them across the
frame. The Haar cascade it replaced offered no such score.

The file is committed on purpose: a clone or a Docker build must not depend on
GitHub being reachable to render a clip.
"""


def fetch(url: str, destination: Path) -> bool:
    request = urllib.request.Request(url, headers={"User-Agent": "shorts-generator/fetch-models"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            data = response.read()
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
        print(f"  FAILED  {destination.name}: {exc}")
        return False

    # An ONNX graph is comfortably over 100 KB; anything smaller is an error page.
    if len(data) < 100 * 1024:
        print(f"  FAILED  {destination.name}: response too small ({len(data)} bytes)")
        return False

    destination.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()[:16]
    print(f"  ok      {destination.name}  ({len(data) // 1024} KB, sha256:{digest}…)")
    return True


def main() -> int:
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    (MODELS_DIR / "README.md").write_text(LICENSE_NOTE, encoding="utf-8")

    print(f"Fetching models into {MODELS_DIR}")
    succeeded = 0
    for filename, url, purpose in MODELS:
        destination = MODELS_DIR / filename
        if destination.exists() and destination.stat().st_size > 100 * 1024:
            print(f"  cached  {filename}")
            succeeded += 1
            continue
        print(f"  ...     {filename} — {purpose}")
        if fetch(url, destination):
            succeeded += 1

    print(f"\n{succeeded}/{len(MODELS)} models available in {MODELS_DIR}")
    return 0 if succeeded == len(MODELS) else 1


if __name__ == "__main__":
    sys.exit(main())
