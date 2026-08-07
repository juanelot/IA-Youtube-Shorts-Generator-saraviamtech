Models in this directory are fetched by scripts/fetch_models.py from the OpenCV
Model Zoo (https://github.com/opencv/opencv_zoo) and are MIT licensed.

face_detection_yunet_2023mar.onnx drives the vertical reframe. It is loaded
through cv2.FaceDetectorYN and returns a confidence score per face, which is
what lets the tracker ignore weak detections instead of chasing them across the
frame. The Haar cascade it replaced offered no such score.

The file is committed on purpose: a clone or a Docker build must not depend on
GitHub being reachable to render a clip.
