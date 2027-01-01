import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("updater_manifest.py")
KEY_ID = bytes.fromhex("13c760eb1865c140")


def pubkey(key_id: bytes) -> str:
    line = base64.b64encode(b"Ed" + key_id + bytes(32)).decode()
    return base64.b64encode(f"untrusted comment: minisign public key\n{line}\n".encode()).decode()


def signature(key_id: bytes, version: str) -> str:
    line = base64.b64encode(b"ED" + key_id + bytes(64)).decode()
    text = (
        "untrusted comment: signature from tauri secret key\n"
        f"{line}\n"
        f"trusted comment: timestamp:1\tfile:Supervisor.app.tar.gz\tversion:{version}\n"
        f"{base64.b64encode(bytes(64)).decode()}\n"
    )
    return base64.b64encode(text.encode()).decode()


class UpdaterManifestTests(unittest.TestCase):
    """Runs a copy of the script against a scratch tauri.conf.json, on the Mac platform so no
    installer version is read."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        (self.root / "scripts").mkdir()
        (self.root / "src-tauri").mkdir()
        shutil.copy(SCRIPT, self.root / "scripts")
        config = {"version": "1.0.1", "plugins": {"updater": {"pubkey": pubkey(KEY_ID)}}}
        (self.root / "src-tauri" / "tauri.conf.json").write_text(json.dumps(config), encoding="utf-8")
        self.installer = self.root / "Supervisor-macos-aarch64.app.tar.gz"
        self.installer.write_bytes(b"")

    def run_script(self, sig: str, *extra: str) -> subprocess.CompletedProcess:
        Path(f"{self.installer}.sig").write_text(sig, encoding="utf-8")
        command = [sys.executable, "-I", str(self.root / "scripts" / "updater_manifest.py"), *extra, "darwin-aarch64", str(self.installer)]
        return subprocess.run(command, capture_output=True, text=True, env={**os.environ, "PYTHONIOENCODING": "utf-8"})

    def test_adds_a_signature_for_this_version_and_key(self) -> None:
        result = self.run_script(signature(KEY_ID, "1.0.1"), "--tag", "v1.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = json.loads((self.root / "latest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["platforms"]["darwin-aarch64"]["url"], "https://github.com/pr4nav3/Supervisor/releases/download/v1.0/Supervisor-macos-aarch64.app.tar.gz")

    def test_refuses_a_signature_for_a_longer_version(self) -> None:
        result = self.run_script(signature(KEY_ID, "1.0.10"))
        self.assertNotEqual(result.returncode, 0, "a 1.0.10 signature was accepted for 1.0.1")
        self.assertIn("version 1.0.1", result.stderr)

    def test_refuses_a_signature_from_another_key(self) -> None:
        result = self.run_script(signature(bytes(8), "1.0.1"))
        self.assertNotEqual(result.returncode, 0, "a signature from another key was accepted")
        self.assertIn("key", result.stderr)

    def test_join_needs_the_other_platform_for_this_version(self) -> None:
        result = self.run_script(signature(KEY_ID, "1.0.1"), "--join")
        self.assertNotEqual(result.returncode, 0, "--join wrote a manifest with only this platform")
        self.assertIn("windows-x86_64", result.stderr)
        old = {"version": "1.0.0", "platforms": {"windows-x86_64": {"signature": "s", "url": "u"}}}
        (self.root / "latest.json").write_text(json.dumps(old), encoding="utf-8")
        self.assertNotEqual(self.run_script(signature(KEY_ID, "1.0.1"), "--join").returncode, 0, "--join started over from an older version")
        old["version"] = "1.0.1"
        (self.root / "latest.json").write_text(json.dumps(old), encoding="utf-8")
        result = self.run_script(signature(KEY_ID, "1.0.1"), "--join")
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = json.loads((self.root / "latest.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(manifest["platforms"]), ["darwin-aarch64", "windows-x86_64"])


if __name__ == "__main__":
    unittest.main()
