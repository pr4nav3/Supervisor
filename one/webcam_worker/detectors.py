"""Ultralytics YOLO ONNX detector for phone (COCO cell phone) and person, on CPU or GPU."""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Tuple

import cv2
import numpy as np

# onnxruntime reports its use to Microsoft unless told not to. On a Mac only this variable stops
# that, and only if it is there before the import; on Windows only the call does.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"
import onnxruntime as ort  # noqa: E402

ort.disable_telemetry_events()

# COCO class indices (Ultralytics / YOLO training order).
PERSON_CLASS = 0
CELL_PHONE_CLASS = 67
INPUT_SIZE = 640

# Windows ships onnxruntime-directml (any DirectX 12 GPU); macOS onnxruntime includes CoreML.
GPU_PROVIDERS = {
    "win32": ("DmlExecutionProvider", {}),
    "darwin": ("CoreMLExecutionProvider", {"ModelFormat": "MLProgram"}),
}


CACHE = Path("~/Library/Caches/supervisor-webcam-worker")


def coreml_session(name: str, model: bytes, start) -> ort.InferenceSession:
    """start(options) with a folder where CoreML keeps its prepared copy of the model. Without one
    every start prepares it afresh and leaves that copy on the disk."""
    import fcntl

    # By content and versions: onnxruntime doesn't see that a model has other weights.
    made_for = f"{hashlib.sha256(model).hexdigest()[:16]}-{ort.__version__}-{platform.mac_ver()[0]}"
    try:
        folder = CACHE.expanduser() / name
        kept = folder / made_for
        done = kept / "done"
        folder.mkdir(parents=True, exist_ok=True)
        with open(folder / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for old in folder.iterdir():
                if old.is_dir() and not (old == kept and done.exists()):
                    shutil.rmtree(old)
            kept.mkdir(exist_ok=True)
            # Gone while the copy is written or read, so one that breaks the start is made again.
            done.unlink(missing_ok=True)
            session = start({"ModelCacheDirectory": str(kept)})
            done.touch()
            return session
    except Exception as exc:
        if sys.stderr:
            print(f"GPU mode starts without its prepared copy of {name}: {exc}", file=sys.stderr)
        return start({})


def create_session(onnx_path: Path, device: str, threads: int) -> ort.InferenceSession:
    """CPU, or the platform GPU provider. GPU mode fails loudly instead of running on CPU."""
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = threads
    opts.inter_op_num_threads = 1
    # From bytes, not the path: onnxruntime's Windows loader (1.24.4) narrows the path through
    # the ANSI code page, so a user name outside it (Chinese, Arabic...) fails to open the file.
    model = Path(onnx_path).read_bytes()
    if device == "cpu":
        return ort.InferenceSession(model, sess_options=opts, providers=["CPUExecutionProvider"])

    if sys.platform not in GPU_PROVIDERS:
        raise RuntimeError(f"GPU mode is not supported on {sys.platform}")
    name, options = GPU_PROVIDERS[sys.platform]
    if name not in ort.get_available_providers():
        raise RuntimeError(f"GPU mode needs {name}, which this onnxruntime build does not include")
    # DirectML cannot use memory patterns or parallel execution.
    opts.enable_mem_pattern = False
    opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL

    def start(more: dict) -> ort.InferenceSession:
        return ort.InferenceSession(
            model, sess_options=opts, providers=[(name, {**options, **more}), "CPUExecutionProvider"]
        )

    try:
        kept = sys.platform == "darwin"
        session = coreml_session(Path(onnx_path).stem, model, start) if kept else start({})
    except Exception as exc:
        raise RuntimeError(f"GPU mode: {name} could not start on this computer: {exc}") from exc
    if session.get_providers()[0] != name:
        raise RuntimeError(f"GPU mode: {name} could not start on this computer (no usable GPU?)")
    return session


@dataclass(frozen=True)
class Box:
    x: float
    y: float
    w: float
    h: float
    score: float
    class_id: int


def letterbox(bgr: np.ndarray, size: int, pad: int = 114) -> Tuple[np.ndarray, float]:
    height, width = bgr.shape[:2]
    scale = min(size / height, size / width)
    new_w = int(round(width * scale))
    new_h = int(round(height * scale))
    resized = cv2.resize(bgr, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((size, size, 3), pad, dtype=np.uint8)
    canvas[:new_h, :new_w] = resized
    return canvas, scale


def nms_per_class(boxes: List[Box], iou: float = 0.45) -> List[Box]:
    kept: List[Box] = []
    for class_id in {b.class_id for b in boxes}:
        group = [b for b in boxes if b.class_id == class_id]
        keep = cv2.dnn.NMSBoxes(
            [[b.x, b.y, b.w, b.h] for b in group], [b.score for b in group], 0.0, iou
        )
        kept.extend(group[int(i)] for i in np.array(keep).reshape(-1))
    return kept


class UltralyticsYoloDetector:
    """YOLO11 / YOLO26 ONNX export with raw (1, 84, anchors) output; NMS done here."""

    def __init__(
        self,
        onnx_path: Path,
        phone_score: float,
        person_score: float,
        threads: int,
        device: str,
    ):
        self._session = create_session(onnx_path, device, threads)
        self.provider = self._session.get_providers()[0]
        self._thresholds: Dict[int, float] = {
            CELL_PHONE_CLASS: phone_score,
            PERSON_CLASS: person_score,
        }
        self._input_name = self._session.get_inputs()[0].name

    def _decode(self, raw: np.ndarray, scale: float) -> List[Box]:
        # (1, 4 + classes, anchors) -> (anchors, 4 + classes). Each class is scored on
        # its own column so a phone next to a face is not hidden by a stronger "person".
        preds = raw[0].T
        out: List[Box] = []
        for class_id, thresh in self._thresholds.items():
            scores = preds[:, 4 + class_id]
            keep = scores >= thresh
            for (cx, cy, w, h), score in zip(preds[keep, :4], scores[keep]):
                out.append(
                    Box(
                        float((cx - w / 2.0) / scale),
                        float((cy - h / 2.0) / scale),
                        float(w / scale),
                        float(h / scale),
                        float(score),
                        class_id,
                    )
                )
        return out

    def detect(self, bgr: np.ndarray) -> List[Box]:
        height, width = bgr.shape[:2]
        padded, scale = letterbox(bgr, INPUT_SIZE)
        rgb = padded[:, :, ::-1].astype(np.float32) / 255.0
        blob = np.ascontiguousarray(np.transpose(rgb, (2, 0, 1))[None])
        raw = self._session.run(None, {self._input_name: blob})[0]
        if not np.isfinite(raw).all():
            raise RuntimeError("the phone detector gave a score that is not a number")
        boxes: List[Box] = []
        for box in self._decode(raw, scale):
            x1 = min(max(box.x, 0.0), float(width - 1))
            y1 = min(max(box.y, 0.0), float(height - 1))
            x2 = min(box.x + box.w, float(width))
            y2 = min(box.y + box.h, float(height))
            if x2 - x1 < 8 or y2 - y1 < 8:
                continue
            boxes.append(Box(x1, y1, x2 - x1, y2 - y1, box.score, box.class_id))
        return nms_per_class(boxes)
