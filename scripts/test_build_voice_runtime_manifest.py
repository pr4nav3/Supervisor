import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from build_voice_runtime_manifest import APP_SOURCE, build_manifest, outdated_sizes  # noqa: E402


class VoiceRuntimeManifestTests(unittest.TestCase):
    def test_builds_complete_manifest_and_rejects_missing_target(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mac = self.write_asset(root, "macos-arm64", "supervisor-voice-worker")
            windows = self.write_asset(
                root, "windows-x64", "supervisor-voice-worker.exe"
            )

            manifest = build_manifest("runtime-1", [windows, mac])

            self.assertEqual(manifest["worker_api"], 1)
            self.assertEqual(
                [runtime["target"] for runtime in manifest["runtimes"]],
                ["macos-arm64", "windows-x64"],
            )
            with self.assertRaisesRegex(ValueError, "missing runtime targets"):
                build_manifest("runtime-1", [mac])
            partial = build_manifest("runtime-1", [mac], partial=True)
            self.assertEqual([runtime["target"] for runtime in partial["runtimes"]], ["macos-arm64"])

    def test_rejects_bad_assets(self) -> None:
        cases = {
            "unsupported target": {"target": "linux-x64"},
            "URL must be HTTPS": {"url": "http://example.invalid/a.zip"},
            "sha256 must contain": {"sha256": "g" * 64},
            "bytes must be a positive integer": {"bytes": 0},
            "executable must be a file at archive root": {"executable": "a/b"},
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for message, change in cases.items():
                with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                    build_manifest("runtime-1", [self.write_asset(root, "windows-x64", "w.exe", change)], partial=True)
            mac = self.write_asset(root, "macos-arm64", "m")
            with self.assertRaisesRegex(ValueError, "targets must be unique"):
                build_manifest("runtime-1", [mac, mac])
            with self.assertRaisesRegex(ValueError, "version must not be empty"):
                build_manifest(" ", [mac], partial=True)

    def test_says_when_the_size_in_the_app_is_old(self) -> None:
        # The published list of 2026-11-05.2.
        published = {"runtimes": [
            {"target": "macos-arm64", "bytes": 245301016},
            {"target": "windows-x64", "bytes": 310795234},
        ]}
        app = APP_SOURCE.read_text(encoding="utf-8")
        self.assertEqual(outdated_sizes(published, app), [])
        published["runtimes"][1]["bytes"] += 1
        self.assertRegex(outdated_sizes(published, app)[0], "windows-x64 is now 310_795_235 bytes")

    def write_asset(self, root: Path, target: str, executable: str, change: dict | None = None) -> Path:
        path = root / f"{target}.asset.json"
        asset = {
            "target": target,
            "url": f"https://example.invalid/{target}.zip",
            "sha256": "a" * 64,
            "bytes": 123,
            "executable": executable,
        }
        path.write_text(json.dumps(asset | (change or {})), encoding="utf-8")
        return path


if __name__ == "__main__":
    unittest.main()
