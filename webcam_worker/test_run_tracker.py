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

import run_tracker
from download_models import MODELS_DIR, REQUIRED, VERIFIER


def run_self_test(models: Path) -> tuple[int, dict]:
    out = io.StringIO()
    with mock.patch.object(sys, "argv", ["run_tracker.py", "--self-test", "--models", str(models)]), redirect_stdout(out):
        code = run_tracker.main()
    return code, json.loads(out.getvalue().strip().splitlines()[-1])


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


if __name__ == "__main__":
    unittest.main()
