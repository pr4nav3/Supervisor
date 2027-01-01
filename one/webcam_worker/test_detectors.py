#!/usr/bin/env python3
"""Checks that do not need a model or a camera."""

from __future__ import annotations

import importlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import detectors
from detectors import CELL_PHONE_CLASS, PERSON_CLASS, Box, nms_per_class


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

    def test_without_a_home_folder_it_starts_all_the_same(self):
        plain = mock.Mock(return_value="a session")
        with mock.patch("os.path.expanduser", lambda path: path), mock.patch.dict(sys.modules), mock.patch.object(sys, "stderr", io.StringIO()):
            del sys.modules["detectors"]
            fresh = importlib.import_module("detectors")  # asks for none either: Windows and processor mode need none
            self.assertEqual(fresh.coreml_session("check", b"one", plain), "a session")
        plain.assert_called_once_with({})


class NmsTests(unittest.TestCase):
    def test_overlapping_phone_and_person_both_survive(self):
        phone = Box(0, 0, 40, 40, 0.9, CELL_PHONE_CLASS)
        person = Box(0, 0, 40, 40, 0.8, PERSON_CLASS)
        kept = nms_per_class([phone, person])
        self.assertEqual({box.class_id for box in kept}, {CELL_PHONE_CLASS, PERSON_CLASS})


if __name__ == "__main__":
    unittest.main()
