"""make_starter_clips.py in a scratch folder, with a stand-in voice worker that writes silence:
python -m unittest scripts/test_make_starter_clips.py"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("make_starter_clips.py")
# Each take is as many frames long as its line has letters, so a clip shows which text it was made from.
WORKER = """
import json, pathlib, sys, wave
given = dict(zip(sys.argv[1::2], sys.argv[2::2]))
out = pathlib.Path(given["--out-dir"])
out.mkdir(parents=True)
clips = []
for line in json.loads(pathlib.Path(given["--phrases"]).read_text())["phrases"]:
    path = out / (line["id"] + ".wav")
    with wave.open(str(path), "wb") as clip:
        clip.setparams((1, 2, 8000, 0, "NONE", ""))
        clip.writeframes(bytes(2 * len(line["text"])))
    clips.append({"phrase_id": line["id"], "path": str(path)})
(out / "worker_report.json").write_text(json.dumps({"clips": clips}))
"""


class MakeStarterClips(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        for folder in ("scripts", "voice_worker", "src-tauri/voices/derek"):
            (self.root / folder).mkdir(parents=True)
        shutil.copy(SCRIPT, self.root / "scripts")
        (self.root / "voice_worker/chatterbox_nano_worker.py").write_text(WORKER)
        self.lines(a="Lock in.", b="Close it.")

    def lines(self, **texts):
        phrases = [{"id": id, "tone": "stern", "text": text} for id, text in texts.items()]
        (self.root / "scripts/starter_lines.json").write_text(json.dumps({"phrases": phrases}))

    def make(self, *args):
        """Always the same --work folder."""
        return subprocess.run([sys.executable, self.root / "scripts/make_starter_clips.py", "--model-dir", ".", "--work",
                               self.root / "work", "--voices", "derek", *args], capture_output=True, text=True)

    def clips(self):
        found = {}
        for path in (self.root / "src-tauri/voices/derek").glob("*.wav"):
            found[path.stem] = (path.stat().st_size - 44) // 2
        return found

    def test_takes_of_other_lines_or_an_older_text_are_not_used_again(self):
        self.make("--ids", "a")
        (self.root / "src-tauri/voices/derek/gone.wav").write_bytes(b"")  # no longer a line
        run = self.make()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.clips(), {"a": len("Lock in."), "b": len("Close it.")})
        self.lines(a="Lock in, right now.", b="Close it.")
        self.make()
        self.assertEqual(self.clips()["a"], len("Lock in, right now."))

    def test_takes_of_the_same_lines_are_used_again(self):
        self.make()
        (self.root / "voice_worker/chatterbox_nano_worker.py").write_text("raise SystemExit('asked again')")
        self.assertEqual(self.make().returncode, 0)

    def test_ids_with_nothing_after_it_is_refused(self):
        self.assertEqual(self.make("--ids").returncode, 2)
        self.assertEqual(self.clips(), {})


if __name__ == "__main__":
    unittest.main()
