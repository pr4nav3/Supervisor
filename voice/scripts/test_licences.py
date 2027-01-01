import sys
import tempfile
import unittest
from importlib import metadata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from licences import BUILD_TOOLS, copy_licences  # noqa: E402


class LicencesTest(unittest.TestCase):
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
                self.assertNotEqual(f"{name}-{version}" in folders, "brings no licence text" in line, line)
            self.assertTrue(list(Path(folder).glob("Python-3.*-LICENSE.txt")))
            self.assertIn("Apache License", (Path(folder) / "Python-3.13-incorporated-software.rst").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
