"""The Mac installer's folder handling, run with stand-ins for every Mac command:
python -m unittest scripts/test_install_mac.py"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("install-mac.sh")
# Shell functions win over anything on PATH, so nothing real is downloaded, quit, opened or run as admin.
STANDINS = """
uname() { echo Darwin; }
sw_vers() { echo 15.0; }
sysctl() { echo 1; }
curl() { while [ "$1" != -o ]; do shift; done; echo "abc" > "$2"; }
shasum() { echo "abc  file"; }
ditto() { if [ "$1" = -x ]; then mkdir -p "$4/Supervisor.app"; echo new > "$4/Supervisor.app/which"; else cp -R "$1" "$2"; fi; }
codesign() { :; }
pgrep() { return 1; }
pkill() { :; }
open() { echo "opened $1"; }
sudo() { echo "asked for a password"; return 1; }
"""


@unittest.skipUnless(shutil.which("sh"), "needs a POSIX shell")
class InstallMac(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)

    def install(self, dest: str, extra: str = "") -> subprocess.CompletedProcess:
        script = STANDINS + extra + SCRIPT.read_text(encoding="utf-8")
        return subprocess.run(["sh"], input=script.encode(), capture_output=True, cwd=self.home,
                              env={**os.environ, "SUPERVISOR_INSTALL_DIR": dest})

    def test_a_folder_that_does_not_exist_yet_is_made_without_a_password(self):
        run = self.install("Applications")
        self.assertNotIn(b"password", run.stdout + run.stderr)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertTrue((self.home / "Applications/Supervisor.app/which").exists())

    def test_a_folder_it_may_not_make_still_asks_for_a_password(self):
        (self.home / "file").write_text("")  # nothing can be made inside a file
        run = self.install("file/Applications")
        self.assertIn(b"asked for a password", run.stdout)
        self.assertEqual(run.returncode, 1)

    def test_a_first_install_that_fails_does_not_speak_of_an_old_app(self):
        run = self.install("Applications", "mv() { return 1; }\n")
        self.assertEqual(run.returncode, 1)
        self.assertIn(b"could not put the new app in place", run.stderr)
        self.assertNotIn(b"old one", run.stderr)

    def test_an_update_that_fails_puts_the_old_app_back_or_says_where_it_is(self):
        app = self.home / "Applications/Supervisor.app"
        for can_restore in (True, False):
            app.mkdir(parents=True, exist_ok=True)
            (app / "which").write_text("old")
            fails = "*.new" if can_restore else "*.new|*.old"
            run = self.install("Applications", f'mv() {{ case "$1" in {fails}) return 1 ;; esac; command mv "$@"; }}\n')
            self.assertEqual(run.returncode, 1)
            if can_restore:
                self.assertIn(b"the old one is back", run.stderr)
                self.assertEqual((app / "which").read_text(), "old")
            else:
                self.assertIn(b"the old one is in Applications/.Supervisor.app.old", run.stderr)


if __name__ == "__main__":
    unittest.main()
