"""The worker never runs without its models: a missing or broken file stops it with an error."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import numpy as np

import detectors
import run_tracker
from detectors import CELL_PHONE_CLASS
from download_models import DETECTOR, MODELS_DIR, REQUIRED


def run_self_test(models: Path) -> tuple[int, dict]:
    out = io.StringIO()
    with mock.patch.object(sys, "argv", ["run_tracker.py", "--self-test", "--models", str(models)]), redirect_stdout(out):
        code = run_tracker.main()
    return code, json.loads(out.getvalue().strip().splitlines()[-1])


HAVE_MODELS = all((MODELS_DIR / name).is_file() for name in REQUIRED)  # not in git, so not in CI


def scores(phone: float) -> list[np.ndarray]:
    """What the detector model answers for one box: this sure that it's a phone, and no person."""
    raw = np.zeros((1, 84, 1), np.float32)
    raw[0, :4, 0] = (300, 200, 60, 90)
    raw[0, 4 + CELL_PHONE_CLASS, 0] = phone
    return [raw]


class ModelFilesTests(unittest.TestCase):
    def test_an_empty_models_folder_stops_the_worker(self):
        with tempfile.TemporaryDirectory() as empty:
            code, row = run_self_test(Path(empty))
        self.assertEqual(code, 1)
        self.assertIn(f"{DETECTOR} is missing", row["error"])

    def test_another_file_in_the_detectors_place_stops_the_worker(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / DETECTOR).write_bytes(b"not a model")
            code, row = run_self_test(Path(folder))
        self.assertEqual(code, 1)
        self.assertIn(f"{DETECTOR} does not match its pinned sha256", row["error"])

    def test_a_detector_that_fails_to_load_stops_the_worker(self):
        with (
            mock.patch.object(run_tracker, "verify_models", return_value=mock.MagicMock()),
            mock.patch.object(run_tracker.np, "fromfile"),
            mock.patch.object(run_tracker.cv2.FaceDetectorYN, "create"),
            mock.patch.object(detectors, "create_session", side_effect=RuntimeError("INVALID_PROTOBUF")),
        ):
            code, row = run_self_test(Path())
        self.assertEqual((code, row["error"]), (1, "INVALID_PROTOBUF"))

    @unittest.skipUnless(HAVE_MODELS, "the model files are not in this checkout")
    def test_with_every_file_it_starts(self):
        code, row = run_self_test(MODELS_DIR)
        self.assertEqual((code, row["self_test"]), (0, "ok"))


class ThreeChannelTests(unittest.TestCase):
    def test_grey_and_four_channel_frames_become_bgr(self):
        for shape in ((48, 64), (48, 64, 1), (48, 64, 4), (48, 64, 3)):
            with self.subTest(shape=shape):
                frame = np.full(shape, 90, np.uint8)
                out = run_tracker.three_channels(frame)
                self.assertEqual((out.shape, out.dtype, int(out[0, 0, 2])), ((48, 64, 3), np.uint8, 90))

    def test_the_worker_runs_on_a_grey_camera(self):
        seen = []
        rows = FailsWhileRunningTests().run_worker(lambda: scores(0.0), grey=True, seen=seen)
        self.assertEqual(rows[-1]["error"], "The camera stopped sending frames.")  # the fake camera ran out
        self.assertTrue(any(r.get("detected") for r in rows[:-1]))
        self.assertTrue(seen and all(f.shape == (480, 640, 3) for f in seen))


class FailsWhileRunningTests(unittest.TestCase):
    """The worker with a stand-in for the detector model, and a camera that stops after six frames."""

    def run_worker(self, answer, grey=False, seen=None) -> list[dict]:
        class Camera:
            def __init__(self, *_):
                self.left = 6

            def isOpened(self):
                return True

            def set(self, *_):
                pass

            def release(self):
                pass

            def read(self):
                self.left -= 1
                return self.left >= 0, np.zeros((480, 640) if grey else (480, 640, 3), np.uint8)

        detect = run_tracker.UltralyticsYoloDetector.detect
        session = mock.MagicMock(run=lambda *_: answer())
        session.get_providers.return_value = ["DmlExecutionProvider"]
        out = io.StringIO()
        with (
            mock.patch.object(run_tracker, "verify_models", return_value=mock.MagicMock()),
            mock.patch.object(run_tracker.np, "fromfile"),
            mock.patch.object(run_tracker.cv2.FaceDetectorYN, "create"),
            mock.patch.object(run_tracker, "detect_face", return_value=(None, None)),
            mock.patch.object(detectors, "create_session", return_value=session),
            mock.patch.object(run_tracker.UltralyticsYoloDetector, "detect", lambda self, f: (seen is not None and seen.append(f)) or detect(self, f)),
            mock.patch.object(run_tracker.cv2, "VideoCapture", Camera),
            mock.patch.object(sys, "argv", ["run_tracker.py", "--device", "gpu", "--fps", "50"]),
            redirect_stdout(out),
        ):
            run_tracker.main()
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def test_a_frame_has_a_phone_from_0_36_on(self):
        for score, seen in ((0.359, False), (0.361, True)):
            with self.subTest(score=score):
                rows = self.run_worker(lambda: scores(score))
                self.assertEqual(any(r.get("phone_in_frame") for r in rows), seen)

    def test_gpu_failure_is_reported_as_one(self):
        def lost():
            raise RuntimeError("887A0005 The GPU device instance has been suspended")

        self.assertTrue(self.run_worker(lost)[-1]["error"].startswith("GPU mode"))

    def test_a_score_that_is_not_a_number_is_a_failure_not_a_clear_frame(self):
        rows = self.run_worker(lambda: scores(np.nan))
        self.assertTrue(rows[-1]["error"].startswith("GPU mode"), rows[-1])


if __name__ == "__main__":
    unittest.main()
