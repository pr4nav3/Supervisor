"""Record a desk test in your own view: about 11 minutes of holding things when asked.

  .venv-train\\Scripts\\python.exe webcam_worker\\train\\record_desk.py             record, then look the pictures over
  .venv-train\\Scripts\\python.exe webcam_worker\\train\\record_desk.py --review F  look over folder F, or carry on

.venv-webcam cannot run it: its OpenCV has no windows. Nothing here uses the network. Pictures and
labels.csv go to data/desk-own/<date-time>/, which git ignores.

What was asked for is not always what the camera saw, so:
- the changeover, the first SETTLE and the last TAIL seconds of each step are "between", never scored;
- steps where the phone may be hidden start as "unsure", which is not scored either;
- nothing is scored until you have looked it over: one picture a second, every one where the phone is picked up
  briefly. Pictures between two with the same answer take it; between two with different answers they become
  "unsure", unless you open that second and mark them. `checked` in labels.csv is yes (you saw it), filled or no.
Use scored() to read the test. The pictures are yours alone: looking them over is not a job for an agent.

Two passes. The worker opens the camera at OpenCV's default, usually 640x480, and depending on the camera
that is the 1280x720 picture with its sides cut off, or squeezed, so 720p frames cannot be assumed to stand
in for it. wide/ is the full session at 1280x720; app/ is a short one opened exactly as run_tracker.py does.
"""

import argparse
import csv
import ctypes
import sys
import time
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

import cv2
import numpy as np

OUT = Path(__file__).resolve().parent / "data" / "desk-own"
FPS = 5
CHANGE, HOLD = 6.0, 14.0  # seconds to change over, then seconds of the step itself
SETTLE, TAIL = 2.0, 1.0  # parts of the step still counted as "between"
LENGTH = CHANGE + HOLD

# name, object, phone in view (yes, no, or unsure when it may be hidden), what the window says
STEPS = [
    ("phone-use", "phone", "yes", "Use your phone in one hand, as you normally would"),
    ("pen", "pen", "no", "Hold a pen, as if writing"),
    ("phone-low", "phone", "unsure", "Hold your phone low, just above the desk"),
    ("earbuds-case", "earbuds case", "no", "Hold your earbuds case"),
    ("phone-ear", "phone", "yes", "Hold your phone to your ear, as if on a call"),
    ("wallet", "wallet", "no", "Hold your wallet, and open it"),
    ("phone-edge", "phone", "yes", "Hold your phone with its thin edge to the camera"),
    ("tv-remote", "tv remote", "no", "Hold a TV remote"),
    ("phone-on-desk", "phone", "unsure", "Lay your phone on the desk and take your hands off it"),
    ("mug", "mug", "no", "Hold a mug, and take a sip"),
    ("phone-brief", "phone", "unsure", "Pick your phone up for a moment, put it down, and repeat"),
    ("calculator", "calculator", "no", "Hold a calculator, and press some keys"),
    ("phone-two-hands", "phone", "yes", "Type on your phone with both thumbs"),
    ("power-bank", "power bank", "no", "Hold a power bank"),
    ("phone-sideways", "phone", "yes", "Hold your phone sideways, as if watching a video"),
    ("glasses-case", "glasses case", "no", "Hold a glasses case"),
    ("phone-other-hand", "phone", "yes", "Use your phone in your other hand"),
    ("tablet", "tablet", "no", "Hold a tablet"),
    ("phone-low-other", "phone", "unsure", "Hold your phone low, in your other hand"),
    ("empty-hands", "none", "no", "Show empty hands, and move them about"),
    ("phone-ear-other", "phone", "yes", "Hold your phone to your other ear"),
    ("hand-at-face", "none", "no", "Rest a hand on your face or chin"),
    ("phone-by-face", "phone", "yes", "Hold your phone up beside your face"),
    ("typing", "none", "no", "Pretend to type, just above the keys"),
    ("phone-brief-again", "phone", "unsure", "Pick your phone up and put it down again, at your own pace"),
    ("leaning", "none", "no", "Lean out of the picture and back, a few times"),
]
# Looked over picture by picture, because the moment the phone appears matters.
EVERY_PICTURE = {"phone-brief", "phone-brief-again"}
# Done once more at the end, with the camera opened the way the app opens it.
APP_STEPS = ["phone-use", "pen", "phone-low", "tv-remote", "phone-ear", "empty-hands"]

FIELDS = ["file", "seconds", "step", "object", "phone", "between", "width", "height", "checked"]
ENTER, ESC = 13, 27
W, H = 1200, 660
INK, SOFT, PAPER = (245, 245, 245), (185, 185, 185), (32, 28, 26)
COLOURS = {"yes": (110, 200, 90), "no": (190, 190, 190), "unsure": (60, 165, 250)}
MARKS = {"yes": "phone", "no": "no phone", "unsure": "not sure"}


class Step(NamedTuple):
    view: str  # wide or app
    name: str
    object: str
    phone: str
    words: str


def plan() -> list[Step]:
    return [Step("wide", *s) for s in STEPS] + [Step("app", *s) for n in APP_STEPS for s in STEPS if s[0] == n]


# ---- labels

def is_between(t: float, end: float) -> bool:
    """t: seconds since the step's changeover began; end: when the step ended, early or not."""
    return t < CHANGE + SETTLE or t >= end - TAIL


def write_labels(folder: Path, rows: list[dict]) -> None:
    half = folder / "labels.tmp"  # swapped in whole, so stopping midway cannot lose the answers so far
    with open(half, "w", newline="", encoding="utf-8") as f:
        out = csv.DictWriter(f, FIELDS)
        out.writeheader()
        out.writerows(sorted(rows, key=lambda r: float(r["seconds"])))
    half.replace(folder / "labels.csv")


def read_labels(folder: Path) -> list[dict]:
    with open(folder / "labels.csv", newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def scored(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r["between"] == "no" and r["phone"] in ("yes", "no") and r["checked"] in ("yes", "filled")]


# ---- recording

def record(steps: list[Step], open_camera, show, clock, folder: Path) -> list[dict]:
    """open_camera(view) gives something with read() -> (ok, frame) and release(); show(picture) gives the
    key pressed or -1. labels.csv is rewritten after every step, so a crash loses at most the names of one."""
    kept: dict[int, list[dict]] = {}
    camera, view, i, number, began = None, None, 0, 0, clock()

    last = message("That was the last one", ["Press R to redo it, or any other key to finish."])

    def save():
        write_labels(folder, [r for rows in kept.values() for r in rows])

    def drop(rows):
        for r in rows:
            (folder / r["file"]).unlink(missing_ok=True)

    try:
        while True:
            if i == len(steps):
                key = show(last)
                if key == ord("r") and steps:
                    i -= 1
                elif key != -1:
                    return [r for rows in kept.values() for r in rows]
                continue
            step = steps[i]
            drop(kept.pop(i, []))
            save()
            if step.view != view:
                show(message("Opening the camera", ["This can take a few seconds."]))
                if camera:
                    camera.release()
                camera, view = open_camera(step.view), step.view
                (folder / view).mkdir(parents=True, exist_ok=True)
            rows, times, slot, t, keep, key = [], [], -1, 0.0, True, -1
            start = clock()
            try:
                while True:
                    ok, frame = camera.read()
                    if not ok:
                        raise RuntimeError("The camera stopped sending pictures.")
                    t = clock() - start
                    if t >= LENGTH:
                        break
                    if int(t * FPS) != slot:
                        slot, number = int(t * FPS), number + 1
                        file = f"{view}/{step.name}-{number:05d}.jpg"
                        # Not imwrite: on Windows it cannot open a path with an accented letter.
                        (folder / file).write_bytes(cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 95])[1])
                        rows.append({"file": file, "seconds": f"{start - began + t:.2f}", "step": step.name,
                                     "object": step.object, "width": frame.shape[1], "height": frame.shape[0],
                                     "checked": "no"})
                        times.append(t)
                    key = show(step_screen(step, t, i + 1, len(steps), frame))
                    if key in (ord("s"), ord("r"), ESC):
                        keep = key == ESC
                        break
            finally:
                if keep:
                    for r, at in zip(rows, times):
                        between = is_between(at, min(t, LENGTH))
                        r.update(between="yes" if between else "no", phone="unsure" if between else step.phone)
                    kept[i] = rows
                else:
                    drop(rows)
                save()
            if key == ESC:
                return [r for rows in kept.values() for r in rows]
            if key != ord("r"):
                i += 1
            elif t < CHANGE:  # nothing held yet, so "the last step" is the one before
                i = max(0, i - 1)
    finally:
        if camera:
            camera.release()


def open_camera(index: int, view: str):
    cap = cv2.VideoCapture(index)
    if not cap.isOpened():
        raise RuntimeError("Could not open the camera. Close Supervisor and anything else using it, then try again.")
    if view == "wide":
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)  # as run_tracker.py does
    return cap


# ---- looking the pictures over

TOP = 64
GRID, LARGE = (6, 6), (3, 2)  # pictures across and down: a page, and one opened second


class Mouse:
    def __init__(self):
        self.at, self.clicks = (0, 0), []  # clicks: (x, y, right button?)


def takes(rows: list[dict]) -> list[list[dict]]:
    """The pictures that can be scored, one list per step and pass."""
    steps: dict[tuple, list[dict]] = {}
    for r in rows:
        if r["between"] == "no":
            steps.setdefault((r["file"].split("/")[0], r["step"]), []).append(r)
    return list(steps.values())


def shown(take: list[dict]) -> list[dict]:
    """One a second and always the last, so every other picture has a shown one on both sides."""
    if take[0]["step"] in EVERY_PICTURE:
        return take
    return [r for k, r in enumerate(take) if k % FPS == 0 or k == len(take) - 1]


def fill(take: list[dict]) -> None:
    """Pictures between two looked-at ones take their answer if it is the same, else "unsure"."""
    looked = [k for k, r in enumerate(take) if r["checked"] == "yes"]
    seen = {id(r) for r in shown(take)}
    for a, b in zip(looked, looked[1:]):
        gap = take[a + 1:b]
        if any(id(r) in seen for r in gap):
            continue  # a shown picture in there has not been looked at yet
        for r in gap:
            r.update(phone=take[a]["phone"] if take[a]["phone"] == take[b]["phone"] else "unsure", checked="filled")


def pages(rows: list[dict]) -> list[list]:
    """Each step starts a new row of the page; None is an empty place."""
    places = []
    for take in takes(rows):
        places += shown(take)
        places += [None] * (-len(places) % GRID[0])
    size = GRID[0] * GRID[1]
    return [places[k:k + size] for k in range(0, len(places), size)]


def look(folder: Path, page: list, title: str, grid: tuple, show, mouse: Mouse, size: tuple, open_second=None) -> int:
    """Shows one page until Enter, B or Esc, changing the answers in place."""
    cell = size[0] // grid[0], (size[1] - TOP) // grid[1]
    cells = [r and fit(cv2.imdecode(np.fromfile(folder / r["file"], np.uint8), cv2.IMREAD_COLOR), cell[0] - 8, cell[1] - 8)
             for r in page]

    def under(x, y):
        k = (y - TOP) // cell[1] * grid[0] + x // cell[0]
        return k if y >= TOP and x // cell[0] < grid[0] and k < len(page) and page[k] else None

    mouse.clicks.clear()
    img = None
    while True:
        if img is None:
            img = review_screen(page, cells, title, grid, size, bool(open_second))
        key = show(img)
        while mouse.clicks:
            x, y, right = mouse.clicks.pop(0)
            if (k := under(x, y)) is not None:
                page[k]["phone"] = "unsure" if right else "no" if page[k]["phone"] == "yes" else "yes"
                img = None
        at = under(*mouse.at)
        if key in (ord("y"), ord("n"), ord("u")) and at is not None:
            for r in page[at:]:
                if r and (r["file"].split("/")[0], r["step"]) == (page[at]["file"].split("/")[0], page[at]["step"]):
                    r["phone"] = {"y": "yes", "n": "no", "u": "unsure"}[chr(key)]
            img = None
        elif key == ord("o") and at is not None and open_second:
            open_second(page[at])
            mouse.clicks.clear()
            img = None
        elif key in (ENTER, ESC) or key == ord("b") and open_second:
            if key == ENTER:
                for r in page:
                    if r:
                        r["checked"] = "yes"
            return key


def review(folder: Path, show, mouse: Mouse, size: tuple = (1896, 1080)) -> None:
    """Starts at the first page not looked at yet; labels.csv is saved after every page."""
    rows = read_labels(folder)
    every = takes(rows)
    todo = pages(rows)

    def save():
        for take in every:
            fill(take)
        write_labels(folder, rows)

    def open_second(r):
        """The picture under the mouse, the next one shown, and all between them, large."""
        take = next(t for t in every if any(x is r for x in t))
        ends = [k for k, x in enumerate(take) if any(x is y for y in shown(take))]
        n = min(next(n for n, k in enumerate(ends) if take[k] is r), max(0, len(ends) - 2))
        part = take[ends[n]:ends[min(n + 1, len(ends) - 1)] + 1]
        for x in part[1:-1]:
            if x["checked"] != "yes":
                x["phone"] = part[0]["phone"] if part[0]["phone"] == part[-1]["phone"] else "unsure"
        look(folder, part, "One second, every picture", LARGE, show, mouse, size)
        save()

    n = next((n for n, page in enumerate(todo) if any(r and r["checked"] != "yes" for r in page)), 0)
    while n < len(todo):
        key = look(folder, todo[n], f"Page {n + 1} of {len(todo)}", GRID, show, mouse, size, open_second)
        save()
        if key == ESC:
            return
        n = n + 1 if key == ENTER else max(0, n - 1)


# ---- screens

def text(img, words: str, x: int, y: int, width: int, scale: float, colour=INK, thick: int = 1) -> int:
    """Draws words wrapped to width with their top at y; returns the y below them."""
    font = cv2.FONT_HERSHEY_SIMPLEX
    widest = max(cv2.getTextSize(word, font, scale, thick)[0][0] for word in words.split(" "))
    scale *= min(1, width / max(1, widest))  # a long folder name has nowhere to wrap
    lines = [""]
    for word in words.split(" "):
        longer = f"{lines[-1]} {word}".strip()
        if lines[-1] and cv2.getTextSize(longer, font, scale, thick)[0][0] > width:
            lines.append(word)
        else:
            lines[-1] = longer
    for line in lines:
        y += int(34 * scale)
        cv2.putText(img, line, (x, y), font, scale, colour, thick, cv2.LINE_AA)
        y += int(12 * scale)
    return y


def fit(img, width: int, height: int):
    s = min(width / img.shape[1], height / img.shape[0])
    return cv2.resize(img, (int(img.shape[1] * s), int(img.shape[0] * s)), interpolation=cv2.INTER_AREA)


def blank():
    return np.full((H, W, 3), PAPER, np.uint8)


def message(title: str, lines: list[str]):
    img = blank()
    y = text(img, title, 60, 60, W - 120, 1.6, INK, 3) + 30
    for line in lines:
        y = text(img, line, 60, y, W - 120, 0.85) + 18
    return img


def welcome(folder: Path):
    minutes = round(len(plan()) * LENGTH / 60)
    return message("Before the camera opens", [
        f"This takes about {minutes} minutes. It asks you to hold your phone and other things, one at a time.",
        "It saves pictures of you, five a second, in this folder:",
        str(folder),
        "Nothing leaves this laptop. To remove the pictures, delete that folder.",
        "Have ready what you own of these: phone, pen, earbuds case, wallet, TV remote, mug, calculator, "
        "power bank, glasses case, tablet. Close Supervisor first, so the camera is free.",
        "Press any key to open the camera and start, or Esc to leave without saving anything.",
    ])


@lru_cache(2)  # drawing text takes longer than the camera takes to send a frame
def step_words(step: Step, changing: bool, left: int, number: int, total: int):
    img = blank()
    text(img, str(left), W - 150, 24, 140, 3.0, COLOURS["unsure" if changing else "yes"], 6)
    y = text(img, f"{'Get ready' if changing else 'Now'}  ({number} of {total})", 40, 18, 900, 0.8, SOFT)
    y = text(img, step.words, 40, y + 4, W - 220, 1.1, INK, 3)
    if changing:
        text(img, "Put down anything else." if step.object == "phone" else "Put your phone where the camera cannot see it.",
             40, y + 4, W - 220, 0.8, SOFT)
    text(img, "S: skip, I don't have it   |   R: redo the last one   |   Esc: stop and keep the pictures", 40, H - 42,
         W - 80, 0.7, SOFT)
    return img


def step_screen(step: Step, t: float, number: int, total: int, frame):
    changing = t < CHANGE
    img = step_words(step, changing, int((CHANGE if changing else LENGTH) - t) + 1, number, total).copy()
    # Mirrored on screen only: the saved picture is what the camera sent.
    small = cv2.flip(fit(frame, W - 80, H - 260), 1)
    x = (W - small.shape[1]) // 2
    img[205:205 + small.shape[0], x:x + small.shape[1]] = small
    return img


def review_screen(page: list, cells: list, title: str, grid: tuple, size: tuple, can_open: bool):
    img = np.full((size[1], size[0], 3), PAPER, np.uint8)
    text(img, f"Is a phone in the picture?   |   {title}", 10, 0, size[0] - 20, 0.75, INK, 2)
    text(img, "Click: phone or no phone  |  Right-click: not sure  |  Y, N, U: mark the one under the mouse and the rest "
              "of that step as phone, no phone, not sure  |  "
              + ("O: open that second, larger  |  Enter: all correct, next  |  B: back  |  Esc: stop, carry on later"
                 if can_open else "Enter: all correct  |  Esc: back"), 10, 32, size[0] - 20, 0.55, SOFT)
    w, h = size[0] // grid[0], (size[1] - TOP) // grid[1]
    step = None
    for k, (r, cell) in enumerate(zip(page, cells)):
        if not r:
            continue
        x, y = k % grid[0] * w + 4, k // grid[0] * h + TOP + 4
        img[y:y + cell.shape[0], x:x + cell.shape[1]] = cell
        colour = COLOURS[r["phone"]]
        cv2.rectangle(img, (x, y), (x + cell.shape[1] - 1, y + cell.shape[0] - 1), colour, 2)
        cv2.rectangle(img, (x, y), (x + 74, y + 20), colour, -1)
        text(img, MARKS[r["phone"]], x + 4, y, 100, 0.45, (0, 0, 0))
        if (r["file"].split("/")[0], r["step"]) != step:
            step = r["file"].split("/")[0], r["step"]
            # Along the top: a phone on the desk would be at the bottom.
            cv2.rectangle(img, (x + 75, y), (x + 206, y + 20), PAPER, -1)
            text(img, r["step"], x + 81, y, 122, 0.45)
    return img


class Window:
    NAME = "Desk recording"

    def __init__(self):
        self.mouse, self.closed, self.zoom, self.size = Mouse(), False, 1.0, (1896, 1080)
        if sys.platform == "win32":  # real pixels, or Windows blurs the small pictures by stretching them
            user = ctypes.windll.user32
            user.SetProcessDPIAware()
            self.zoom = user.GetDpiForSystem() / 96
            self.size = user.GetSystemMetrics(0) - 24, user.GetSystemMetrics(1) - 120
        cv2.namedWindow(self.NAME, cv2.WINDOW_AUTOSIZE)
        cv2.moveWindow(self.NAME, 0, 0)
        cv2.setMouseCallback(self.NAME, self._mouse)

    def _mouse(self, event, x, y, *_):
        self.mouse.at = x, y
        if event in (cv2.EVENT_LBUTTONDOWN, cv2.EVENT_RBUTTONDOWN):
            self.mouse.clicks.append((x, y, event == cv2.EVENT_RBUTTONDOWN))

    def show(self, img) -> int:
        if self.closed:
            return ESC
        if img.shape[:2] == (H, W) and self.zoom != 1:  # a recording screen; review pages already fit
            img = cv2.resize(img, None, fx=self.zoom, fy=self.zoom)
        cv2.imshow(self.NAME, img)
        key = cv2.waitKey(10)
        if cv2.getWindowProperty(self.NAME, cv2.WND_PROP_VISIBLE) < 1:
            self.closed = True  # with the X
            return ESC
        return ord(chr(key & 0xFF).lower()) if key != -1 else -1


def session(folder: Path, open_cam, show, mouse: Mouse, clock, size: tuple = (1896, 1080)) -> bool:
    """Ask, record, look over. False if they said no, and then nothing was opened or saved."""
    key, notice = -1, welcome(folder)
    while key == -1:
        key = show(notice)
    if key == ESC:
        return False
    folder.mkdir(parents=True)
    if any(r["between"] == "no" for r in record(plan(), open_cam, show, clock, folder)):
        review(folder, show, mouse, size)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Record a desk test in your own view.")
    parser.add_argument("--camera", type=int, default=0)
    parser.add_argument("--review", type=Path, metavar="FOLDER", help="look over a folder recorded earlier, or carry on")
    args = parser.parse_args()
    if args.review and not (args.review / "labels.csv").is_file():
        print(f"No labels.csv in {args.review}")
        return 1
    try:
        window = Window()
    except cv2.error:
        print("This Python cannot open windows. Run it with .venv-train\\Scripts\\python.exe instead.")
        return 1
    folder = args.review or OUT / datetime.now().strftime("%Y-%m-%d-%H%M%S")
    try:
        if args.review:
            review(folder, window.show, window.mouse, window.size)
        elif not session(folder, lambda view: open_camera(args.camera, view), window.show, window.mouse, time.monotonic,
                         window.size):
            print("Nothing was recorded.")
            return 0
    except (RuntimeError, OSError) as exc:
        print(exc)
        if (folder / "labels.csv").is_file():
            print(f"What was recorded before that is in {folder}")
        return 1
    finally:
        cv2.destroyAllWindows()
    rows = read_labels(folder)
    use = scored(rows)
    count = {c: sum(r["between"] == "no" and r["checked"] == c for r in rows) for c in ("yes", "filled", "no")}
    print(f"Saved in {folder}\n{len(rows)} pictures; {len(use)} count for the test, "
          f"{sum(r['phone'] == 'yes' for r in use)} of them with a phone.")
    print(f"Looked at {count['yes']}, filled in {count['filled']}, not looked over yet {count['no']} (these do not count).")
    print("Camera sizes: " + ", ".join(sorted({f"{r['file'].split('/')[0]} {r['width']}x{r['height']}" for r in rows})))
    print(f"To {'carry on' if count['no'] else 'look them over again'}: run this again with --review \"{folder}\"")
    return 0


if __name__ == "__main__":
    sys.exit(main())
