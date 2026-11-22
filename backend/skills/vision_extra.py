"""QR decoding, face counting and simple presence checks with OpenCV."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import numpy as np

import config as cfg
from backend.skills import security, vision

log = logging.getLogger(__name__)


def _frame(source: str = "camera"):
    import cv2  # type: ignore

    source = (source or "camera").lower()
    if source in {"screen", "display", "monitor"}:
        from PIL import ImageGrab

        image = ImageGrab.grab()
        return cv2.cvtColor(np.array(image), cv2.COLOR_RGB2BGR)
    if source in {"camera", "webcam", "default"}:
        capture = cv2.VideoCapture(0, cv2.CAP_DSHOW if hasattr(cv2, "CAP_DSHOW") else 0)
        try:
            ok, frame = capture.read()
            if not ok:
                raise RuntimeError("camera returned no frame")
            return frame
        finally:
            capture.release()
    path = security.safe_path(source)
    frame = cv2.imread(str(path))
    if frame is None:
        raise FileNotFoundError(f"could not read image {path}")
    return frame


def scan_qr(source: str = "screen") -> str:
    try:
        import cv2  # type: ignore
    except Exception:
        return "OpenCV is not installed, Sir. Run: pip install opencv-python"
    try:
        frame = _frame(source)
    except Exception as exc:
        return f"I could not grab that image, Sir. {exc}"
    detector = cv2.QRCodeDetector()
    values: list[str] = []
    try:
        ok, decoded, _, _ = detector.detectAndDecodeMulti(frame)
        if ok:
            values = [value for value in decoded if value]
    except Exception:
        value, _, _ = detector.detectAndDecode(frame)
        if value:
            values = [value]
    if not values:
        return "I did not find a readable QR code, Sir."
    security.audit("scan_qr", "low", channel="local", detail={"count": len(values)})
    return "QR code" + ("s" if len(values) > 1 else "") + ":\n" + "\n".join(values[:10])


def _faces(frame) -> list[tuple[int, int, int, int]]:
    import cv2  # type: ignore

    backend = face_backend()
    if backend == "haar":
        cascade = cv2.CascadeClassifier(
            cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        )
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        faces = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5,
                                         minSize=(48, 48))
        return [tuple(int(v) for v in face) for face in faces]
    if backend == "yunet":
        height, width = frame.shape[:2]
        detector = cv2.FaceDetectorYN.create(str(face_model_path()), "", (width, height),
                                             0.85, 0.3, 5000)
        detector.setInputSize((width, height))
        _, found = detector.detect(frame)
        if found is None:
            return []
        return [(int(face[0]), int(face[1]), int(face[2]), int(face[3]))
                for face in found[:, :4]]
    raise RuntimeError("No face detection model is available")


def face_model_path() -> Path:
    return Path(cfg.DATA_DIR) / "models" / "face_detection_yunet_2023mar.onnx"


def face_backend() -> Optional[str]:
    """'haar', 'yunet' or None when this OpenCV build has no usable model."""
    try:
        import cv2  # type: ignore
    except Exception:
        return None
    haarcascade = getattr(getattr(cv2, "data", None), "haarcascades", "")
    if (hasattr(cv2, "CascadeClassifier") and haarcascade
            and (Path(haarcascade) / "haarcascade_frontalface_default.xml").exists()):
        return "haar"
    if hasattr(cv2, "FaceDetectorYN") and face_model_path().exists():
        return "yunet"
    return None


def download_face_model() -> str:
    """Fetch the small YuNet ONNX model used when Haar cascades are unavailable."""
    target = face_model_path()
    if target.exists():
        return f"The face model is already at {target}, Sir."
    try:
        import requests
    except Exception:
        return "requests is not installed, Sir."
    url = ("https://github.com/opencv/opencv_zoo/raw/main/models/"
           "face_detection_yunet/face_detection_yunet_2023mar.onnx")
    try:
        response = requests.get(url, timeout=60)
        response.raise_for_status()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(response.content)
    except Exception as exc:
        return f"I could not download the face model, Sir. {exc}"
    return f"Downloaded the face model to {target}."


def detect_faces(source: str = "camera") -> str:
    if face_backend() is None:
        return ("Face detection needs a model, Sir. This OpenCV build has no Haar "
                "cascade; say 'download face model' to fetch the small YuNet file.")
    try:
        frame = _frame(source)
    except ImportError:
        return "OpenCV is not installed, Sir."
    except Exception as exc:
        return f"I could not open that image source, Sir. {exc}"
    try:
        faces = _faces(frame)
    except Exception as exc:
        return f"Face detection failed, Sir. {exc}"
    if not faces:
        return "No faces in view, Sir."
    boxes = ", ".join(f"{w}x{h} at ({x},{y})" for x, y, w, h in faces[:6])
    return f"I see {len(faces)} face{'s' if len(faces) != 1 else ''}: {boxes}."


def _baseline_path() -> Path:
    return Path(cfg.DATA_DIR) / "presence_baseline.jpg"


def presence_check(source: str = "camera") -> str:
    try:
        import cv2  # type: ignore
    except Exception:
        return "OpenCV is not installed, Sir."
    try:
        frame = _frame(source)
    except Exception as exc:
        return f"I could not look at the camera, Sir. {exc}"
    faces: list[tuple[int, int, int, int]] = []
    if frame is not None and face_backend():
        try:
            faces = _faces(frame)
        except Exception:
            faces = []
    baseline = _baseline_path()
    if not baseline.exists():
        baseline.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(baseline), frame)
        return ("Calibrated the empty-room baseline, Sir. "
                f"Faces now: {len(faces)}.")
    previous = cv2.imread(str(baseline))
    if previous is None or previous.shape != frame.shape:
        cv2.imwrite(str(baseline), frame)
        return "Refreshed the baseline image, Sir."
    diff = float(np.mean(np.abs(frame.astype(np.float32) - previous.astype(np.float32))))
    if faces:
        return f"Someone is present, Sir. {len(faces)} face{'s' if len(faces) != 1 else ''} visible."
    if diff > 18:
        return f"Movement detected without a clear face, Sir (difference {diff:.0f})."
    return "The room looks unchanged and empty, Sir."


def forget_presence_baseline() -> str:
    _baseline_path().unlink(missing_ok=True)
    return "Presence baseline cleared, Sir."


def annotated_screen_faces() -> Optional[str]:
    """Save an annotated screenshot and return its path description."""
    if face_backend() is None:
        return "Face detection needs the YuNet model, Sir; say 'download face model'."
    try:
        import cv2  # type: ignore
        from PIL import Image

        frame = _frame("screen")
        for x, y, w, h in _faces(frame):
            cv2.rectangle(frame, (x, y), (x + w, y + h), (0, 220, 255), 3)
        image = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
        return f"Annotated screenshot saved: {vision._save(image, 'faces')}"
    except Exception as exc:
        return f"Could not annotate the screen, Sir. {exc}"
