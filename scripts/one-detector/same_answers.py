"""Do two versions of the webcam worker answer the same on the same pictures, with the same model?

  python same_answers.py OLD_WORKER NEW_WORKER DETECTOR.onnx FACE.onnx PICTURE_FOLDER...

Each version runs its own main() with a camera that shows each picture three times, in order, so the boxes, the
face pass and the switch-on rule are all its own. On the processor with two threads, one version
after the other, one picture in memory at a time. No camera, no window, no network, nothing saved.
With AT_MOST=200 in the environment it takes 200 of them, evenly spread. Ends with 1 if an answer differs, or if the pictures had no phone or no person to compare.
"""

import hashlib
import itertools
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

KINDS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def one_side(worker, detector, face, folders, out):
    sys.path.insert(0, worker)
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
    import onnxruntime

    onnxruntime.disable_telemetry_events()  # the old worker doesn't do it itself
    import cv2
    import numpy as np
    import run_tracker as rt

    assert Path(rt.__file__).parent == Path(worker).resolve(), rt.__file__
    cv2.setNumThreads(2)
    pictures = sorted(p for folder in folders for p in Path(folder).rglob("*") if p.suffix.lower() in KINDS)
    pictures = pictures[:: -(-len(pictures) // int(os.environ.get("AT_MOST") or len(pictures)))]
    now, lines = {}, open(out, "w", encoding="utf-8")

    class Camera:
        def __init__(self, *_):
            self.left = (p for p in pictures for _ in range(3))  # three looks switch a phone on

        def read(self):
            for path in self.left:
                picture = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_COLOR)
                if picture is not None:
                    now.clear()
                    now["picture"] = str(path)
                    return True, picture
            return False, None

        isOpened = lambda self: True
        set = release = lambda self, *_: None

    def note(name, real, plain):
        def noted(*args):
            found = real(*args)
            now[name] = plain(found)
            return found

        return noted

    def emit(row):
        lines.write(json.dumps({**now, "says": row}) + "\n")

    seconds = itertools.count(1.0)  # a second passes at every look at the clock: every picture is due, none waits
    rt.time = SimpleNamespace(monotonic=lambda: next(seconds), sleep=lambda _: None)
    rt.cv2 = SimpleNamespace(**{**vars(cv2), "VideoCapture": Camera})
    rt.emit = emit
    rt.verify_models = lambda *_: {rt.DETECTOR: Path(detector), rt.FACE_MODEL: Path(face)}
    rt.UltralyticsYoloDetector.detect = note(
        "boxes", rt.UltralyticsYoloDetector.detect,
        lambda boxes: sorted([b.class_id, b.score, b.x, b.y, b.w, b.h] for b in boxes),
    )  # fmt: skip
    rt.detect_face = note("face", rt.detect_face, lambda found: None if found[0] is None else found[0].tolist())
    sys.argv = ["run_tracker.py", "--device", "cpu"]
    rt.main()
    lines.close()


def main():
    if sys.argv[1] == "--one-side":
        return one_side(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[6:], sys.argv[5])
    workers, (detector, face), folders = sys.argv[1:3], sys.argv[3:5], sys.argv[5:]
    print("detector", hashlib.sha256(Path(detector).read_bytes()).hexdigest())
    with tempfile.TemporaryDirectory() as temporary:
        answers = []
        for side, worker in enumerate(workers):
            out = str(Path(temporary, str(side)))
            command = [sys.executable, __file__, "--one-side", str(Path(worker).resolve()), detector, face, out, *folders]
            subprocess.run(command, check=True)
            answers.append([json.loads(line) for line in Path(out).read_text(encoding="utf-8").splitlines()])
    old, new = answers
    looks = [row for row in new if "boxes" in row and "error" not in row["says"]]
    phones = [row for row in looks if any(box[0] == 67 for box in row["boxes"])]
    persons = [row for row in looks if any(box[0] == 0 for box in row["boxes"])]
    print(f"{len(looks)} pictures: a phone in {len(phones)}, a person in {len(persons)}, a face looked for in "
          f"{sum('face' in row for row in looks)} and found in {sum(bool(row.get('face')) for row in looks)}; "
          f"phone_in_frame on in {sum(row['says']['phone_in_frame'] for row in looks)}")  # fmt: skip
    print("both end with:", [side[-1]["says"].get("error") for side in answers])
    different = [(a, b) for a, b in itertools.zip_longest(old, new) if a != b]
    for a, b in different[:10]:
        print("DIFFERENT", json.dumps(a), json.dumps(b), sep="\n  ")
    print(f"{len(different)} answers differ" if different else "every box, score, face and label the same, to the last digit")
    return 1 if different or not phones or not persons else 0


if __name__ == "__main__":
    sys.exit(main())
