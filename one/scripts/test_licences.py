import os
import sys
import tempfile
import unittest
from email.message import Message
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from licences import BUILD_TOOLS, copy_licences  # noqa: E402


class LicencesTest(unittest.TestCase):
    def test_a_package_without_a_text_gets_ours_or_stops_the_build(self) -> None:
        def package(name: str) -> SimpleNamespace:
            about = Message()
            about["Name"], about["License-Expression"] = name, "MIT"
            return SimpleNamespace(metadata=about, version="1.0", files=[])

        with tempfile.TemporaryDirectory() as folder:
            with patch("licences.metadata.distributions", return_value=[package("ffmpy")]):
                copy_licences(Path(folder))
            self.assertIn("Andrii Yurchuk", (Path(folder) / "ffmpy-1.0" / "LICENSE").read_text(encoding="utf-8"))
            with patch("licences.metadata.distributions", return_value=[package("no-such-text")]):
                with self.assertRaisesRegex(SystemExit, "no-such-text 1.0 brings no licence text"):
                    copy_licences(Path(folder))

    # Strict where our requirements are what is installed; a developer's own Python may hold anything.
    @unittest.skipUnless(os.environ.get("CI"), "CI installs our requirements")
    def test_every_installed_package_is_listed_and_brings_its_text(self) -> None:
        names = {package.metadata["Name"] for package in metadata.distributions() if package.metadata["Name"].lower() not in BUILD_TOOLS}
        left_out = sorted(names)[0]
        with tempfile.TemporaryDirectory() as folder:
            copy_licences(Path(folder), [left_out.lower()])
            listed = (Path(folder) / "PACKAGES.txt").read_text(encoding="utf-8").splitlines()
            folders = [path.name for path in Path(folder).iterdir() if path.is_dir()]
            self.assertEqual({line.split(" ")[0] for line in listed}, names - {left_out})
            for line in listed:
                name, version = line.split(": ")[0].split(" ")
                self.assertIn(f"{name}-{version}", folders)
            self.assertTrue(list(Path(folder).glob("Python-3.*-LICENSE.txt")))
            self.assertIn("Apache License", (Path(folder) / "Python-3.13-incorporated-software.rst").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
