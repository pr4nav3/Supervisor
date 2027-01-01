#!/usr/bin/env python3
"""Does another OpenCV give the webcam worker exactly the same? Bit for bit, through its own functions.

  python scripts/compare_opencv.py FOLDER_A FOLDER_B [PICTURE ...]

A folder holds one installed package (pip install --no-deps --target FOLDER ...). Uses 200 made-up
pictures and any PICTURE files, each at four sizes and as a colour, grey and BGRA frame. Needs
webcam_worker/requirements.txt installed and the face model (webcam_worker/download_models.py).
Says what differs and by how much, and ends with 1 if anything does.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

SIZES = ((640, 480), (1280, 720), (1920, 1080), (1001, 563))
MADE_UP = 200
SAMPLES = 20  # differing results of one kind that are measured


def made_up(index: int, width: int, height: int) -> np.ndarray:
    """Noise, blocks, slopes and waves, without OpenCV, so both sides start from the same pixels."""
    rng = np.random.default_rng((index, width, height))
    y, x = np.mgrid[0:height, 0:width].astype(np.float32)
    kind = index % 4
    if kind == 0:
        return rng.integers(0, 256, (height, width, 3), dtype=np.uint8)
    if kind == 1:
        side = int(rng.integers(3, 90))
        blocks = rng.integers(0, 256, (height // side + 1, width // side + 1, 3), dtype=np.uint8)
        return np.ascontiguousarray(blocks.repeat(side, 0).repeat(side, 1)[:height, :width])
    across, down, start = rng.uniform(-1, 1, (3, 3)).astype(np.float32)
    slope = x[..., None] / width * across + y[..., None] / height * down + start
    if kind == 2:
        return np.clip(slope * 127 + 128, 0, 255).astype(np.uint8)
    return (np.sin(slope * float(rng.uniform(5, 300))) * 127 + 128).astype(np.uint8)


def results(frame: np.ndarray, rng: np.random.Generator, faces):
    import cv2
    import detectors
    import run_tracker

    frame = run_tracker.three_channels(frame)
    yield "three channels", frame
    yield "detector picture", detectors.letterbox(frame, detectors.INPUT_SIZE)[0]
    height, width = frame.shape[:2]
    spots = [
        (width * 0.4, height * 0.3, width * 0.13, height * 0.3),  # inside
        (0, 0, 60, 90), (width - 41.5, height - 70.25, 41.5, 70.25),  # touching
        (-30, -20, 80, 120), (width - 20, height * 0.5, 90, 60),  # beyond
        (width * 0.5, height * 0.5, 2, 3), (width + 50, height + 50, 20, 20),  # tiny, outside
        (0, 0, width, height), (-width, -height, 3 * width, 3 * height),  # huge
    ]  # fmt: skip
    spots += [(rng.uniform(0, width), rng.uniform(0, height), *rng.uniform(8, height, 2)) for _ in range(5)]
    for i, spot in enumerate(spots):
        box = detectors.Box(*map(float, spot), 0.5, detectors.CELL_PHONE_CLASS)
        yield f"phone crop {i}", detectors.crop(frame, box, run_tracker.VERIFIER_SCALE, run_tracker.VERIFIER_SIZE)
    face, _ = run_tracker.detect_face(faces, frame, None)
    yield "every face", np.zeros(0) if faces.rows is None else faces.rows
    yield "best face", np.zeros(0) if face is None else face
    crowd = [
        detectors.Box(*rng.uniform(0, 300, 2), *rng.uniform(20, 200, 2), float(rng.uniform(0.02, 1)), int(c))
        for c in rng.choice([detectors.PERSON_CLASS, detectors.CELL_PHONE_CLASS], 40)
    ]
    kept = detectors.nms_per_class(crowd)
    yield "overlapping boxes", np.array([[b.x, b.y, b.w, b.h, b.score, b.class_id] for b in kept])
    drawn = frame.copy()
    run_tracker.draw_boxes(drawn, face, crowd[:5], crowd[5:10])
    yield "drawn boxes", drawn
    yield "preview jpeg", np.frombuffer(run_tracker.encode_preview(drawn).encode(), dtype=np.uint8)


def one_side(out: Path, keep: set[str], photos: list[str]) -> None:
    """In a process of its own, with one OpenCV: the hash of every result, or the results named in keep."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "webcam_worker"))
    import cv2
    from run_tracker import FACE_MODEL, MODELS_DIR

    class Faces:
        """The worker's face finder, set to answer with far less sure faces too, and remembering them all."""

        def __init__(self):
            model = np.fromfile(str(MODELS_DIR / FACE_MODEL), dtype=np.uint8)
            self.finder = cv2.FaceDetectorYN.create("onnx", model, np.empty(0, np.uint8), (320, 320), 0.05, 0.3, 5000)
            self.setInputSize = self.finder.setInputSize

        def detect(self, picture):
            ok, self.rows = self.finder.detect(picture)
            return ok, self.rows

    faces, hashes, kept = Faces(), {}, {}
    for index, name in enumerate([f"made up {i}" for i in range(MADE_UP)] + photos):
        photo = cv2.imread(name) if index >= MADE_UP else None
        for width, height in SIZES:
            colour = made_up(index, width, height) if photo is None else cv2.resize(photo, (width, height))
            alpha = np.full((height, width, 1), 200, dtype=np.uint8)
            for form, frame in (("colour", colour), ("grey", colour[:, :, 1].copy()), ("BGRA", np.dstack([colour, alpha]))):
                for step, value in results(frame, np.random.default_rng((index, width)), faces):
                    key = f"{Path(name).name}|{width}x{height}|{form}|{step}"
                    if not keep:
                        hashes[key] = hashlib.sha256(f"{value.dtype}{value.shape}".encode() + value.tobytes()).hexdigest()
                    elif key in keep:
                        kept[key] = value
    if keep:
        np.savez(out, **kept)
    else:
        found = sum(1 for key, value in hashes.items() if key.endswith("best face") and value != hashlib.sha256(b"float64(0,)").hexdigest())
        out.write_text(json.dumps({"version": cv2.__version__, "from": cv2.__file__, "faces": found, "hashes": hashes}))


def main() -> int:
    if sys.argv[1] == "--one-side":
        one_side(Path(sys.argv[2]), set(json.loads(sys.stdin.read())), sys.argv[3:])
        return 0
    folders, photos = sys.argv[1:3], sys.argv[3:]
    with tempfile.TemporaryDirectory() as temporary:

        def run(suffix: str, keep: list[str]) -> list[Path]:
            outs = [Path(temporary, f"{side}{suffix}") for side in "ab"]
            jobs = []
            for folder, out in zip(folders, outs):
                env = {**os.environ, "PYTHONPATH": str(Path(folder).resolve())}
                command = [sys.executable, __file__, "--one-side", str(out), *photos]
                jobs.append(subprocess.Popen(command, env=env, stdin=subprocess.PIPE, text=True))
                jobs[-1].stdin.write(json.dumps(keep))
                jobs[-1].stdin.close()
            if any([job.wait() for job in jobs]):
                raise SystemExit("one side stopped; nothing was compared")
            return outs

        a, b = (json.loads(out.read_text()) for out in run(".json", []))
        for folder, side in zip(folders, (a, b)):
            if not Path(side["from"]).is_relative_to(Path(folder).resolve()):
                raise SystemExit(f"{folder} was not used: cv2 came from {side['from']}")
        print(f"{a['version']} and {b['version']}: {MADE_UP + len(photos)} pictures, {len(a['hashes'])} results, a face in {a['faces']} frames")
        different: dict[str, list[str]] = {}
        for key, value in a["hashes"].items():
            if b["hashes"][key] != value:
                different.setdefault(key.rsplit("|", 1)[1], []).append(key)
        if not different:
            print("all the same, bit for bit")
            return 0
        kept_a, kept_b = map(np.load, run(".npz", [key for keys in different.values() for key in keys[:SAMPLES]]))
        for step, keys in different.items():
            print(f"{step}: {len(keys)} differ, such as {keys[0]}")
            for key in keys[:SAMPLES]:
                x, y = kept_a[key].astype(np.float64), kept_b[key].astype(np.float64)
                if x.shape == y.shape:
                    print(f"  {key}: {np.count_nonzero(x != y)} of {x.size} values, by up to {np.abs(x - y).max():g}")
                else:
                    print(f"  {key}: {x.shape} and {y.shape}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
