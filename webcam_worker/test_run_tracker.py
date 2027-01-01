"""The worker never runs without the phone check: a missing or broken file stops it with an error."""

from __future__ import annotations

import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import numpy as np

import detectors
import run_tracker
from detectors import CELL_PHONE_CLASS, Box
from download_models import MODELS_DIR, REQUIRED, VERIFIER


def run_self_test(models: Path) -> tuple[int, dict]:
    out = io.StringIO()
    with mock.patch.object(sys, "argv", ["run_tracker.py", "--self-test", "--models", str(models)]), redirect_stdout(out):
        code = run_tracker.main()
    return code, json.loads(out.getvalue().strip().splitlines()[-1])


HAVE_MODELS = all((MODELS_DIR / name).is_file() for name in REQUIRED)  # not in git, so not in CI


class NoModelsTests(unittest.TestCase):
    def test_an_empty_models_folder_stops_the_worker(self):
        with tempfile.TemporaryDirectory() as empty:
            code, row = run_self_test(Path(empty))
        self.assertEqual(code, 1)
        self.assertIn(f"{VERIFIER} is missing", row["error"])


class ThreeChannelTests(unittest.TestCase):
    def test_grey_and_four_channel_frames_become_bgr(self):
        for shape in ((48, 64), (48, 64, 1), (48, 64, 4), (48, 64, 3)):
            with self.subTest(shape=shape):
                frame = np.full(shape, 90, np.uint8)
                out = run_tracker.three_channels(frame)
                self.assertEqual((out.shape, out.dtype, int(out[0, 0, 2])), ((48, 64, 3), np.uint8, 90))

    def test_the_worker_runs_on_a_grey_camera(self):
        seen = []
        rows = FailsWhileRunningTests().run_worker(lambda: [np.array([0.0], np.float32)], grey=True, seen=seen)
        self.assertEqual(rows[-1]["error"], "The camera stopped sending frames.")  # the fake camera ran out
        self.assertTrue(any(r.get("detected") for r in rows[:-1]))
        self.assertTrue(seen and all(f.shape == (480, 640, 3) for f in seen))


@unittest.skipUnless(HAVE_MODELS, "the model files are not in this checkout")
class PhoneCheckRequiredTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        for name in REQUIRED:
            if name != VERIFIER:
                shutil.copy2(MODELS_DIR / name, self.dir / name)

    def test_missing_phone_check_stops_the_worker(self):
        code, row = run_self_test(self.dir)
        self.assertEqual(code, 1)
        self.assertIn(f"{VERIFIER} is missing", row["error"])

    def test_other_file_in_its_place_stops_the_worker(self):
        (self.dir / VERIFIER).write_bytes(b"not a model")
        code, row = run_self_test(self.dir)
        self.assertEqual(code, 1)
        self.assertIn(f"{VERIFIER} does not match its pinned sha256", row["error"])

    def test_phone_check_that_fails_to_load_stops_the_worker(self):
        shutil.copy2(MODELS_DIR / VERIFIER, self.dir / VERIFIER)
        with mock.patch.object(run_tracker, "PhoneVerifier", side_effect=RuntimeError("INVALID_PROTOBUF")):
            code, row = run_self_test(self.dir)
        self.assertEqual(code, 1)
        self.assertTrue(row["error"].startswith("The phone check model"), row["error"])
        self.assertIn("could not be loaded: INVALID_PROTOBUF", row["error"])

    def test_with_every_file_it_starts(self):
        shutil.copy2(MODELS_DIR / VERIFIER, self.dir / VERIFIER)
        code, row = run_self_test(self.dir)
        self.assertEqual((code, row["self_test"]), (0, "ok"))


class FailsWhileRunningTests(unittest.TestCase):
    """The phone check breaks mid-session, on the first frame with a likely phone."""

    def run_worker(self, logits, grey=False, seen=None) -> list[dict]:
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

        phone = [Box(100, 100, 60, 90, 0.6, CELL_PHONE_CLASS)]
        session = mock.MagicMock(run=lambda *_: logits())
        session.get_providers.return_value = ["DmlExecutionProvider"]
        out = io.StringIO()
        with (
            mock.patch.object(run_tracker, "verify_models", return_value=mock.MagicMock()),
            mock.patch.object(run_tracker.np, "fromfile"),
            mock.patch.object(run_tracker.cv2.FaceDetectorYN, "create"),
            mock.patch.object(run_tracker, "detect_face", return_value=(None, None)),
            mock.patch.object(detectors, "create_session", return_value=session),
            mock.patch.object(run_tracker.UltralyticsYoloDetector, "detect", side_effect=lambda f: (seen is not None and seen.append(f)) or phone),
            mock.patch.object(run_tracker.cv2, "VideoCapture", Camera),
            mock.patch.object(sys, "argv", ["run_tracker.py", "--device", "gpu", "--fps", "50"]),
            redirect_stdout(out),
        ):
            run_tracker.main()
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def test_only_a_mac_keeps_the_phone_check_on_the_processor(self):
        for platform, device in (("win32", "gpu"), ("darwin", "cpu")):
            with (
                self.subTest(platform=platform),
                mock.patch.object(sys, "platform", platform),
                mock.patch.object(run_tracker, "load_phone_check", side_effect=RuntimeError) as load,
            ):
                self.run_worker(list)
                self.assertEqual(load.call_args.args[1], device)

    def test_gpu_failure_is_reported_as_one(self):
        def lost():
            raise RuntimeError("887A0005 The GPU device instance has been suspended")

        self.assertTrue(self.run_worker(lost)[-1]["error"].startswith("GPU mode"))

    def test_a_score_that_is_not_a_number_is_a_failure_not_a_clear_frame(self):
        rows = self.run_worker(lambda: [np.array([np.nan], np.float32)])
        self.assertTrue(rows[-1]["error"].startswith("GPU mode"), rows[-1])


if __name__ == "__main__":
    unittest.main()
