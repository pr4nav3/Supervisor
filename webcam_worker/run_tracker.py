#!/usr/bin/env python3
"""Live webcam worker: phone in frame + user present.

Frames stay in memory. JSON lines to stdout. Shipped frozen (PyInstaller) inside the app.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import List, Optional

import cv2
import numpy as np

from detectors import CELL_PHONE_CLASS, PERSON_CLASS, Box, PhoneVerifier, UltralyticsYoloDetector
from download_models import DETECTOR, FACE_MODEL, MODELS_DIR, VERIFIER, verify_models
from labels import TrackerState, compose_frame

YUNET_MAX_SIDE = 960
# Full frame only. The detector proposes phone boxes down to PHONE_FLOOR; the phone check
# (VERIFIER) looks closer at the top two, and a box counts as a phone when the fused score
# sigmoid((logit(detector) + VERIFIER_WEIGHT * check logit) / (1 + VERIFIER_WEIGHT)) reaches
# PHONE_SCORE. There is no detector-alone rule. Hysteresis cannot filter an object that scores
# the same on every frame, so a pen or a remote held up has to stay under it in the models
# themselves. The five numbers are the frozen set-up of 2026-12-23, chosen on validation before
# any test (train/README.md); change them only with a new judged set-up.
PHONE_SCORE = 0.545
PHONE_FLOOR = 0.02
VERIFIER_SIZE = 168  # crop side in pixels fed to the check
VERIFIER_SCALE = 1.8  # crop side = max(box w, box h, 24 px) * scale
VERIFIER_WEIGHT = 4.0
PERSON_SCORE = 0.35
FACE_SCORE = 0.55
# Rate from the first frame that looks like a phone until it clears.
BURST_FPS = 5.0
# Two threads: a frame takes ~40% longer than with four, but the worker never ties up
# every core of a slower laptop for a whole session.
THREADS = 2

CAMERA_HELP = {
    "win32": "Check that no other app is using it, and that Settings > Privacy & security > Camera "
    "allows desktop apps to use the camera.",
    "darwin": "Check that no other app is using it, and that System Settings > Privacy & Security > "
    "Camera allows Supervisor.",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--camera", type=int, default=0)
    parser.add_argument("--fps", type=float, default=2.0, help="watch rate while no phone is suspected")
    parser.add_argument("--preview", action="store_true", help="send every camera frame as a jpeg for the app")
    parser.add_argument("--device", choices=["cpu", "gpu"], default="cpu")
    parser.add_argument("--self-test", action="store_true", help="load models, run one blank frame, exit")
    parser.add_argument("--models", type=Path, default=MODELS_DIR)
    return parser.parse_args()


def best_face(faces) -> Optional[np.ndarray]:
    if faces is None or len(faces) == 0:
        return None
    return max(faces, key=lambda row: float(row[14]))


def detect_face(detector, frame: np.ndarray, last_size):
    height, width = frame.shape[:2]
    scale = 1.0
    work = frame
    longest = max(height, width)
    if longest > YUNET_MAX_SIDE:
        scale = YUNET_MAX_SIDE / longest
        work = cv2.resize(
            frame,
            (max(1, int(width * scale)), max(1, int(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    size = (work.shape[1], work.shape[0])
    if size != last_size:
        detector.setInputSize(size)
        last_size = size
    _, faces = detector.detect(work)
    face = best_face(faces)
    if face is not None and scale != 1.0:
        face = face.copy()
        face[:14] /= scale
    return face, last_size


def draw_boxes(frame, face, phones: List[Box], persons: List[Box]) -> None:
    for box, color in [(b, (200, 140, 0)) for b in persons] + [(b, (0, 0, 220)) for b in phones]:
        cv2.rectangle(
            frame,
            (int(box.x), int(box.y)),
            (int(box.x + box.w), int(box.y + box.h)),
            color,
            2,
        )
    if face is not None:
        x, y, w, h = [int(v) for v in face[:4]]
        cv2.rectangle(frame, (x, y), (x + w, y + h), (0, 180, 0), 2)


def three_channels(frame: np.ndarray) -> np.ndarray:
    """BGR whatever the camera sends: infrared laptop cameras give grey frames."""
    if frame.ndim == 2 or frame.shape[2] == 1:
        return cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
    if frame.shape[2] == 4:
        return cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)
    return frame


def encode_preview(frame) -> str:
    height, width = frame.shape[:2]
    if width > 640:
        frame = cv2.resize(frame, (640, max(1, int(height * 640 / width))), interpolation=cv2.INTER_AREA)
    ok, buffer = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 55])
    return base64.b64encode(buffer).decode("ascii") if ok else ""


def emit(row: dict) -> None:
    print(json.dumps(row), flush=True)


def fail(device: str, message: str) -> int:
    emit({"device": device, "error": message})
    # Frozen under a windowless app there is no stderr; printing to None would hit stdout.
    if sys.stderr:
        print(message, file=sys.stderr)
    return 1


def load_phone_check(path: Path, device: str) -> PhoneVerifier:
    """The phone check, or an error that names it: the worker never runs without it."""
    try:
        return PhoneVerifier(
            path,
            VERIFIER_SIZE,
            VERIFIER_SCALE,
            VERIFIER_WEIGHT,
            PHONE_FLOOR,
            PHONE_SCORE,
            threads=THREADS,
            device=device,
        )
    except Exception as exc:
        if str(exc).startswith("GPU mode"):
            raise  # the app words GPU failures itself
        raise RuntimeError(f"The phone check model {path} could not be loaded: {exc}") from exc


def main() -> int:
    args = parse_args()
    if args.fps <= 0:
        return fail(args.device, "fps must be positive")

    try:
        paths = verify_models(args.models)
        # From bytes, not a path: OpenCV opens a path with the narrow (ANSI) API on Windows,
        # which fails under a user folder with an accented letter.
        face_detector = cv2.FaceDetectorYN.create(
            "onnx",
            np.fromfile(str(paths[FACE_MODEL]), dtype=np.uint8),
            np.empty(0, dtype=np.uint8),
            (320, 320),
            FACE_SCORE,
            0.3,
            5000,
        )
        object_detector = UltralyticsYoloDetector(
            paths[DETECTOR], PHONE_FLOOR, PERSON_SCORE, threads=THREADS, device=args.device
        )
        verifier = load_phone_check(paths[VERIFIER], args.device)
    except Exception as exc:
        return fail(args.device, str(exc))

    if args.self_test:
        blank = np.zeros((720, 1280, 3), dtype=np.uint8)
        started = time.perf_counter()
        object_detector.detect(blank)
        # A blank frame has no likely phone, so give the phone check a gray crop of its own.
        verifier.logits(np.full((1, 3, VERIFIER_SIZE, VERIFIER_SIZE), 114, dtype=np.float32))
        detect_face(face_detector, blank, None)
        emit(
            {
                "self_test": "ok",
                "device": args.device,
                "provider": object_detector.provider,
                "ms": round(1000 * (time.perf_counter() - started), 1),
            }
        )
        return 0

    if args.device == "gpu":
        # Loading them can take half a minute the first time; the app gives the camera its own time
        # from here (MODELS_READY in webcam.rs).
        print("models ready", flush=True)
    cap = cv2.VideoCapture(args.camera)
    if not cap.isOpened():
        return fail(args.device, f"Could not open camera {args.camera}. {CAMERA_HELP.get(sys.platform, '')}".strip())
    # Read the newest frame, not one queued while the last frame was being checked.
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

    tracker_state = TrackerState.default()
    last_size = None

    def detect(frame):
        nonlocal last_size
        detections = object_detector.detect(frame)
        phones = verifier.check(frame, [b for b in detections if b.class_id == CELL_PHONE_CLASS])
        persons = [b for b in detections if b.class_id == PERSON_CLASS]
        # Present means a face or a person. A person already answers it, so the face pass
        # only runs when nobody was found, or for the Settings preview that draws it.
        face = None
        if args.preview or not persons:
            face, last_size = detect_face(face_detector, frame, last_size)
        labels = compose_frame(
            tracker_state,
            face_in_frame=face is not None,
            person_in_frame=bool(persons),
            phone_raw=bool(phones),
        )
        return labels, face, phones, persons

    # The preview sends every camera frame and detects on a second thread, so a detection
    # (hundreds of milliseconds on a CPU) never holds the picture up. Between detections a
    # frame goes out with the last labels and boxes.
    detector = ThreadPoolExecutor(1) if args.preview else None
    pending = None
    labels = None
    last_detect = 0.0
    face, phones, persons = None, [], []
    try:
        while True:
            started = time.monotonic()
            # macOS and Linux have no job object: an orphan is re-parented to pid 1, so stop
            # there instead of holding the camera after the app has gone.
            if os.getppid() == 1:
                return 0
            ok, frame = cap.read()
            if not ok:
                return fail(args.device, "The camera stopped sending frames.")
            frame = three_channels(frame)

            # Watch slowly; check fast while any recent frame looked like a phone, so it is
            # confirmed or cleared in about a second without paying the fast rate all session.
            detect_fps = BURST_FPS if tracker_state.phone.recent_hit() else args.fps
            due = labels is None or started - last_detect >= 1.0 / detect_fps
            detected = False
            if detector is None:
                if due:
                    last_detect = started
                    labels, face, phones, persons = detect(frame)
                    detected = True
            else:
                if pending is not None and pending.done():
                    labels, face, phones, persons = pending.result()
                    pending = None
                    detected = True
                if due and pending is None:
                    last_detect = started
                    pending = detector.submit(detect, frame.copy())
            if labels is not None:
                row = {"detected": detected, **labels}
                if args.preview:
                    draw_boxes(frame, face, phones, persons)
                    row["jpeg"] = encode_preview(frame)
                emit(row)

            # The preview runs at the camera's own rate: read() waits for the next frame.
            if detector is None:
                leftover = 1.0 / detect_fps - (time.monotonic() - started)
                if leftover > 0:
                    time.sleep(leftover)
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        # On the GPU the app hears "GPU mode" and starts again on the CPU instead of retrying.
        if args.device == "gpu":
            return fail(args.device, f"GPU mode stopped working: {exc}")
        return fail(args.device, f"Phone detection stopped: {exc}")
    finally:
        if detector is not None:
            detector.shutdown(wait=True, cancel_futures=True)
        cap.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
