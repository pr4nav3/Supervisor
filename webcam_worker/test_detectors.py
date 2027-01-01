#!/usr/bin/env python3
"""Checks that do not need a model or a camera."""

from __future__ import annotations

import importlib
import io
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

import detectors
from detectors import CELL_PHONE_CLASS, PERSON_CLASS, Box, PhoneVerifier, crop, nms_per_class


STAND_IN_ORT = """
import os
order = [("imported with", os.environ.get("ORT_DISABLE_TELEMETRY"))]
def disable_telemetry_events(): order.append("usage reports off")
def InferenceSession(*args, **kwargs): order.append("session")
class SessionOptions: pass
"""


class TelemetryTests(unittest.TestCase):
    def test_usage_reports_are_off_before_onnxruntime_is_imported_and_before_any_session(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "onnxruntime.py").write_text(STAND_IN_ORT)
            model = Path(folder) / "model.onnx"
            model.write_bytes(b"")
            with mock.patch.dict(sys.modules), mock.patch.dict(os.environ), mock.patch("sys.path", [folder, *sys.path]):
                os.environ.pop("ORT_DISABLE_TELEMETRY", None)
                for name in [n for n in sys.modules if n.split(".")[0] in ("detectors", "onnxruntime")]:
                    del sys.modules[name]
                importlib.import_module("detectors").create_session(model, "cpu", 1)
                order = sys.modules["onnxruntime"].order
        self.assertEqual(order, [("imported with", "1"), "usage reports off", "session"])


class GpuTests(unittest.TestCase):
    def start(self, platform, device, session):
        """create_session on that platform, with onnxruntime's InferenceSession stood in for."""
        provider = detectors.GPU_PROVIDERS[platform][0]
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(sys, "platform", platform), mock.patch.object(
            detectors.ort, "get_available_providers", return_value=[provider]
        ), mock.patch.object(detectors.ort, "InferenceSession", session), mock.patch.object(
            detectors, "CACHE", Path(folder)
        ), mock.patch.dict(sys.modules, fcntl=mock.Mock()):
            model = Path(folder) / "model.onnx"
            model.write_bytes(b"")
            return detectors.create_session(model, device, 1)

    def test_a_gpu_start_that_fails_says_gpu_mode(self):
        # onnxruntime's own errors are plain Exceptions; the app goes over to the CPU by these words.
        for platform in detectors.GPU_PROVIDERS:
            with self.subTest(platform=platform), self.assertRaisesRegex(
                RuntimeError, "^GPU mode: .*Provider could not start on this computer: Failed to create MLModel"
            ):
                self.start(platform, "gpu", mock.Mock(side_effect=Exception("Failed to create MLModel")))

    def test_only_coreml_is_told_it_gets_one_picture_at_a_time(self):
        for platform, device, told in (("darwin", "gpu", [mock.call("N", 1)]), ("darwin", "cpu", []), ("win32", "gpu", []), ("win32", "cpu", [])):
            with self.subTest(platform=platform, device=device), mock.patch.object(detectors.ort, "SessionOptions") as options:
                session = mock.Mock()
                session.return_value.get_providers.return_value = [detectors.GPU_PROVIDERS[platform][0]]
                self.start(platform, device, session)
                self.assertEqual(options.return_value.add_free_dimension_override_by_name.call_args_list, told)


@mock.patch.dict(sys.modules, fcntl=mock.Mock())  # Windows has none
class KeptCopyTests(unittest.TestCase):
    """CoreML's prepared copy of a model: used again, and never in the way of a start."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.object(detectors, "CACHE", Path(folder.name) / "cache")
        patch.start()
        self.addCleanup(patch.stop)
        self.found = []

    def start(self, more):
        """Stands in for onnxruntime: notes what it finds in the folder and leaves a copy there."""
        kept = Path(more["ModelCacheDirectory"])
        self.found.append([p.name for p in kept.iterdir()])
        (kept / "copy").touch()
        return kept

    def test_used_again_until_the_model_changes(self):
        first = detectors.coreml_session("check", b"one", self.start)
        self.assertEqual(detectors.coreml_session("check", b"one", self.start), first)
        changed = detectors.coreml_session("check", b"two", self.start)
        self.assertEqual(self.found, [[], ["copy"], []])
        self.assertFalse(first.exists(), "the old model's copy stays on the disk")
        self.assertTrue(changed.exists())

    def test_a_copy_that_broke_a_start_is_made_again(self):
        detectors.coreml_session("check", b"one", self.start)
        plain = mock.Mock(side_effect=[Exception("damaged"), "a session"])
        with mock.patch.object(sys, "stderr", io.StringIO()) as said:
            self.assertEqual(detectors.coreml_session("check", b"one", plain), "a session")
        self.assertEqual(plain.call_args, mock.call({}))
        self.assertIn("GPU mode starts without its prepared copy of check: damaged", said.getvalue())
        detectors.coreml_session("check", b"one", self.start)
        self.assertEqual(self.found, [[], []])

    def test_without_a_folder_it_starts_all_the_same(self):
        detectors.CACHE.write_text("a file where the folder should be")
        plain = mock.Mock(return_value="a session")
        with mock.patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(detectors.coreml_session("check", b"one", plain), "a session")
        plain.assert_called_once_with({})


class NmsTests(unittest.TestCase):
    def test_overlapping_phone_and_person_both_survive(self):
        phone = Box(0, 0, 40, 40, 0.9, CELL_PHONE_CLASS)
        person = Box(0, 0, 40, 40, 0.8, PERSON_CLASS)
        kept = nms_per_class([phone, person])
        self.assertEqual({box.class_id for box in kept}, {CELL_PHONE_CLASS, PERSON_CLASS})


def training_crop(im, b, f=1.8, S=224):
    """The crop the phone check was trained on, copied verbatim from the training side."""
    cx,cy=(b[0]+b[2])/2,(b[1]+b[3])/2;s=max(b[2]-b[0],b[3]-b[1],24)*f
    M=np.float32([[S/s,0,S/2-cx*S/s],[0,S/s,S/2-cy*S/s]])
    return cv2.warpAffine(im,M,(S,S),flags=cv2.INTER_AREA if s>S else cv2.INTER_CUBIC,borderValue=(114,114,114))


class CropTests(unittest.TestCase):
    def test_matches_the_training_crop(self):
        image = np.random.default_rng(0).integers(0, 256, (480, 640, 3), dtype=np.uint8)
        boxes = [
            (100.5, 80.25, 180.75, 240.0),  # ordinary
            (0.0, 0.0, 60.0, 90.0),  # corner
            (600.0, 400.0, 640.0, 480.0),  # far edge
            (300.0, 200.0, 310.0, 208.0),  # tiny: side comes from 24 px
            (0.0, 100.0, 640.0, 300.0),  # wider than the frame: shrinks
        ]
        for x1, y1, x2, y2 in boxes:
            for scale, size in ((1.8, 168), (1.5, 224)):
                with self.subTest(box=(x1, y1, x2, y2), scale=scale, size=size):
                    box = Box(x1, y1, x2 - x1, y2 - y1, 0.5, CELL_PHONE_CLASS)
                    ours = crop(image, box, scale, size)
                    theirs = training_crop(image, (x1, y1, x2, y2), scale, size)
                    self.assertEqual(ours.shape, (size, size, 3))
                    np.testing.assert_array_equal(ours, theirs)


class FakeSession:
    def __init__(self, logits):
        self.logits = logits
        self.batches = []

    def get_providers(self):
        return ["CPUExecutionProvider"]

    def run(self, outputs, feeds):
        self.call = (outputs, sorted(feeds))
        batch = feeds["crop"]
        self.batches.append(batch)
        return [np.array([self.logits[len(self.batches) - 1]], dtype=np.float32)]


def verifier(logits, weight=1.0, floor=0.05, threshold=0.24, size=32):
    session = FakeSession(logits)
    with mock.patch.object(detectors, "create_session", return_value=session):
        v = PhoneVerifier("unused.onnx", size, 1.8, weight, floor, threshold, threads=1, device="cpu")
    return v, session


def phone(score, x=10.0):
    return Box(x, 10.0, 20.0, 30.0, score, CELL_PHONE_CLASS)


def expected(det, logit, weight):
    z = (math.log(det / (1 - det)) + weight * logit) / (1 + weight)
    return 1 / (1 + math.exp(-z))


class PhoneCheckTests(unittest.TestCase):
    frame = np.zeros((120, 160, 3), dtype=np.uint8)

    def test_no_candidate_never_runs_the_check(self):
        v, session = verifier([5.0])
        self.assertEqual(v.check(self.frame, []), [])
        self.assertEqual(v.check(self.frame, [phone(0.049)]), [])  # under this test's floor of 0.05
        self.assertEqual(session.batches, [])

    def test_fused_score_one_crop_a_call(self):
        v, session = verifier([2.0, -2.0], weight=1.5)
        kept = v.check(self.frame, [phone(0.3), phone(0.6, x=50)])
        self.assertEqual([(b.dtype, b.shape) for b in session.batches], [(np.float32, (1, 3, 32, 32))] * 2)
        self.assertEqual(session.call, (["logit"], ["crop"]))
        # Highest detector score first: 0.6 gets logit 2.0, 0.3 gets -2.0.
        scores = {round(b.x): b.score for b in kept}
        self.assertAlmostEqual(scores[50], expected(0.6, 2.0, 1.5), places=6)
        self.assertNotIn(10, scores)  # expected(0.3, -2, 1.5) is about 0.18, under 0.24

    def test_top_two_only(self):
        v, session = verifier([3.0, 3.0, 3.0, 3.0])
        kept = v.check(self.frame, [phone(s, x=10 * i) for i, s in enumerate((0.1, 0.5, 0.2, 0.4))])
        self.assertEqual(len(session.batches), 2)
        self.assertEqual(sorted(round(b.x) for b in kept), [10, 30])

    def test_threshold_edge(self):
        # Logit 0 at weight 1 halves the detector's logit; pick a detector score that lands on 0.24.
        det = 1 / (1 + math.exp(-2 * math.log(0.24 / 0.76)))
        v, _ = verifier([0.0])
        self.assertEqual(len(v.check(self.frame, [phone(det + 1e-6)])), 1)
        v, _ = verifier([0.0])
        self.assertEqual(v.check(self.frame, [phone(det - 1e-4)]), [])

    def test_crop_is_rgb(self):
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        frame[:, :, 0] = 200  # blue in OpenCV's BGR
        v, session = verifier([0.0])
        v.check(frame, [phone(0.5, x=60)])
        batch = session.batches[0]
        self.assertEqual((batch[0, 2, 16, 16], batch[0, 0, 16, 16]), (200.0, 0.0))


if __name__ == "__main__":
    unittest.main()
