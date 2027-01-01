"""The desk recorder's timing and labels, on made-up frames and a made-up clock: no camera, no window.

  python -m unittest test_record_desk     (in .venv-train, from this folder)
"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

import record_desk as rd

SIZES = {"wide": (72, 128), "app": (48, 64)}


class Desk:
    """Camera, clock and keyboard in one. keys: {seconds: key}, each pressed once when that time comes."""

    def __init__(self, keys=None, fail_at=None):
        self.now, self.keys, self.fail_at, self.opened, self.released = 0.0, dict(keys or {}), fail_at, [], 0
        self.filming = False

    def clock(self):
        return self.now

    def open(self, view):
        self.opened.append(view)
        self.view = view
        self.now += 2  # opening is slow; it must not eat into the step
        return self

    def read(self):
        self.now, self.filming = self.now + 1 / 15, True
        return self.fail_at is None or self.now < self.fail_at, np.zeros((*SIZES[self.view], 3), np.uint8)

    def release(self):
        self.released += 1

    def show(self, _):
        # A screen with no picture behind it is a wait: a second a time, not a thousand calls a second.
        self.now, self.filming = self.now + (0.001 if self.filming else 1), False
        due = [t for t in self.keys if t <= self.now]
        return ord(k) if due and isinstance(k := self.keys.pop(min(due)), str) else k if due else -1


A = rd.Step("wide", "phone-use", "phone", "yes", "Use your phone")
B = rd.Step("wide", "pen", "pen", "no", "Hold a pen")
C = rd.Step("app", "phone-use", "phone", "yes", "Use your phone")
BRIEF = rd.Step("wide", "phone-brief", "phone", "unsure", "Pick your phone up and put it down")


def looked(rows):
    return [{**r, "checked": "yes"} for r in rows]


END = 999  # by then the closing screen is up


class RecordDesk(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        # Drawing is most of the running time, so only test_screens does it.
        draw = mock.patch.object(rd, "step_screen", lambda *_: None)
        draw.start()
        self.addCleanup(draw.stop)

    def run_steps(self, steps, keys=None, **kw):
        self.desk = Desk({END: "x", **(keys or {})}, **kw)
        rd.record(steps, self.desk.open, self.desk.show, self.desk.clock, self.folder)
        rows = rd.read_labels(self.folder)
        on_disk = {p.relative_to(self.folder).as_posix() for p in self.folder.rglob("*.jpg")}
        self.assertEqual(on_disk, {r["file"] for r in rows})  # every picture has a label and the reverse
        self.assertEqual(self.desk.released, len(self.desk.opened))
        return rows

    def test_timing(self):
        rows = self.run_steps([A, B, C])
        starts = {"wide/phone-use": 3, "wide/pen": 23, "app/phone-use": 45}  # opening takes 3 s, then 2
        for take, start in starts.items():
            mine = [r for r in rows if r["file"].startswith(take)]
            self.assertAlmostEqual(len(mine), 100, delta=2)  # 20 s at 5 a second
            for r in mine:
                t = float(r["seconds"]) - start
                if abs(t - 8) > 0.2 and abs(t - 19) > 0.2:
                    self.assertEqual(r["between"], "no" if 8 < t < 19 else "yes", (take, t))
            use = [r for r in rd.scored(looked(rows)) if r["file"].startswith(take)]
            self.assertAlmostEqual(len(use), 55, delta=2)
            self.assertEqual({r["phone"] for r in use}, {"no" if "pen" in take else "yes"})
        self.assertEqual(self.desk.opened, ["wide", "app"])
        self.assertEqual({(r["file"][:3], r["width"], r["height"]) for r in rows}, {("wid", "128", "72"), ("app", "64", "48")})

    def test_between_never_scored(self):
        rows = self.run_steps([A, B])
        between = [r for r in rows if r["between"] == "yes"]
        self.assertTrue(between)
        self.assertEqual({r["phone"] for r in between}, {"unsure"})
        self.assertFalse([r for r in rd.scored(looked(rows)) if r["between"] == "yes"])
        self.assertFalse([r for page in rd.pages(rows) for r in page if r and r["between"] == "yes"])
        # even if someone edits the label by hand
        self.assertFalse(rd.scored([{**r, "phone": "yes", "checked": "yes"} for r in between]))

    def test_skip(self):
        rows = self.run_steps([A, B, C], {25: "s"})
        self.assertEqual({r["file"].split("-0")[0] for r in rows}, {"wide/phone-use", "app/phone-use"})

    def test_redo_during_a_step_restarts_it(self):
        rows = self.run_steps([A, B], {15: "r"})
        first = [r for r in rows if r["step"] == "phone-use"]
        self.assertGreater(float(first[0]["seconds"]), 14.9)
        self.assertAlmostEqual(len(first), 100, delta=2)
        self.assertAlmostEqual(len(rd.scored(looked(rows))), 110, delta=3)

    def test_redo_in_the_changeover_goes_back_one(self):
        rows = self.run_steps([A, B], {25: "r"})
        first, second = ([r for r in rows if r["step"] == s] for s in ("phone-use", "pen"))
        self.assertGreater(float(first[0]["seconds"]), 24.9)
        self.assertGreater(float(second[0]["seconds"]), 44.9)
        self.assertAlmostEqual(len(rows), 200, delta=3)

    def test_redo_after_the_last_step(self):
        rows = self.run_steps([A], {30: "r"})
        self.assertGreater(float(rows[0]["seconds"]), 29.9)

    def test_stop_keeps_what_was_recorded(self):
        rows = self.run_steps([A, B, C], {35: rd.ESC})  # 12 s into the pen step
        pen = [r for r in rows if r["step"] == "pen"]
        self.assertEqual(self.desk.opened, ["wide"])
        self.assertAlmostEqual(len(pen), 60, delta=2)
        good = [float(r["seconds"]) for r in rd.scored(looked(pen))]
        self.assertGreater(min(good), 30.8)
        self.assertLess(max(good), 34.2)  # the last second before Esc is "between" too

    def test_camera_failure_keeps_what_was_recorded(self):
        with self.assertRaises(RuntimeError):
            self.run_steps([A, B], fail_at=33)
        self.assertGreater(len(rd.scored(looked(rd.read_labels(self.folder)))), 55)
        self.assertEqual(self.desk.released, 1)

    def test_saying_no_opens_and_saves_nothing(self):
        desk, folder = Desk({1: rd.ESC}), self.folder / "new"
        self.assertFalse(rd.session(folder, desk.open, desk.show, rd.Mouse(), desk.clock))
        self.assertEqual((desk.opened, folder.exists()), ([], False))

    def test_camera_waits_for_a_key(self):
        desk, folder = Desk({5: "x", 20: rd.ESC}), self.folder / "new"
        opened_at = []
        rd.session(folder, lambda v: opened_at.append(desk.now) or desk.open(v),
                   lambda img: rd.ENTER if opened_at and desk.now > 21 else desk.show(img), rd.Mouse(), desk.clock)
        self.assertGreaterEqual(opened_at[0], 5)

    def look_over(self, *actions):
        """actions: a key, or (picture, "click" / "right" / key) with the mouse on that place of the page."""
        mouse, todo, size = rd.Mouse(), list(actions), (1896, 1080)

        def show(img):
            action = todo.pop(0) if todo else rd.ESC
            if isinstance(action, tuple):
                k, action = action
                w, h = size[0] // rd.GRID[0], (size[1] - rd.TOP) // rd.GRID[1]
                mouse.at = k % 6 * w + 9, k // 6 * h + rd.TOP + 9
                if action in ("click", "right"):
                    mouse.clicks.append((*mouse.at, action == "right"))
                    return -1
            return ord(action) if isinstance(action, str) else action

        rd.review(self.folder, show, mouse, size)
        self.assertEqual(todo, [])
        return [t for t in rd.takes(rd.read_labels(self.folder))]

    def test_nothing_counts_until_looked_over(self):
        self.assertEqual(rd.scored(self.run_steps([A, B])), [])

    def test_fill_same_answer(self):
        self.run_steps([A, B])
        phone, pen = self.look_over(rd.ENTER)
        self.assertEqual([r["checked"] for r in phone[:6]], ["yes", "filled", "filled", "filled", "filled", "yes"])
        self.assertEqual(phone[-1]["checked"], "yes")
        self.assertEqual({(r["phone"], r["checked"] != "no") for r in phone}, {("yes", True)})
        self.assertEqual({r["phone"] for r in pen}, {"no"})
        self.assertEqual(len(rd.scored(phone + pen)), len(phone + pen))

    def test_fill_change_of_answer_is_unsure(self):
        self.run_steps([A])
        [take] = self.look_over((1, "click"), rd.ENTER)  # the second shown picture, take[5], has no phone
        self.assertEqual([r["phone"] for r in take[:12]], ["yes"] + ["unsure"] * 4 + ["no"] + ["unsure"] * 4 + ["yes"] * 2)
        self.assertEqual({r["checked"] for r in take[1:5]}, {"filled"})
        self.assertEqual(len(rd.scored(take)), len(take) - 8)
        # Correcting it later fills the gap again.
        [take] = self.look_over((1, "click"), rd.ENTER)
        self.assertEqual({r["phone"] for r in take}, {"yes"})

    def test_open_a_second(self):
        self.run_steps([A])
        size, large = (1896, 1080), rd.LARGE
        # In the opened second (3 across), place 2 of the page grid lies on its picture 1; from there on: no phone.
        self.assertEqual((2 * (size[0] // 6) + 9) // (size[0] // large[0]), 1)
        [take] = self.look_over((1, "click"), (0, "o"), (2, "n"), rd.ENTER, rd.ENTER)
        self.assertEqual([r["phone"] for r in take[:6]], ["yes"] + ["no"] * 5)
        self.assertEqual({r["checked"] for r in take[:6]}, {"yes"})
        self.assertEqual({r["phone"] for r in take[6:10]}, {"unsure"})

    def test_brief_shows_every_picture(self):
        self.run_steps([BRIEF])
        take = rd.takes(rd.read_labels(self.folder))[0]
        self.assertEqual(rd.shown(take), take)
        [take] = self.look_over((0, "n"), (7, "y"), (9, "n"), rd.ENTER, rd.ESC)
        self.assertEqual([r["phone"] for r in take[:11]], ["no"] * 7 + ["yes"] * 2 + ["no"] * 2)
        self.assertEqual({r["checked"] for r in take[36:]}, {"no"})  # the next page

    def test_marking_the_rest_stays_in_the_step(self):
        self.run_steps([A, B])
        phone, pen = self.look_over((0, "u"), rd.ENTER)
        self.assertEqual(({r["phone"] for r in phone}, {r["phone"] for r in pen}), ({"unsure"}, {"no"}))

    def test_resume(self):
        self.run_steps([A, B, C, A._replace(name="phone-ear"), B._replace(name="mug")])
        self.assertEqual(len(rd.pages(rd.read_labels(self.folder))), 2)
        first = self.look_over(rd.ENTER, (0, "right"), rd.ESC)  # one page done, one mark on the second
        self.assertEqual([{r["checked"] for r in t} == {"no"} for t in first], [False] * 3 + [True] * 2)
        self.assertEqual(first[3][0]["phone"], "unsure")
        done = [dict(r) for t in first[:3] for r in t]
        second = self.look_over(rd.ENTER)  # a single Enter is enough: it starts on the second page
        self.assertEqual([r for t in second[:3] for r in t], done)
        self.assertFalse([r for t in second for r in t if r["checked"] == "no"])
        self.assertEqual(second[3][0]["phone"], "unsure")  # the mark made before stopping is still there

    def test_page_count(self):
        rows = [{"file": f"{s.view}/{s.name}-{k}.jpg", "step": s.name, "between": "no"} for s in rd.plan() for k in range(55)]
        self.assertEqual(len(rd.pages(rows)), 14)

    def test_screens(self):
        mock.patch.stopall()
        for step in rd.plan():
            for changing in (True, False):
                words = rd.step_words(step, changing, 14, 32, 32)
                self.assertFalse((words[205:-50] != rd.PAPER).any(), step.name)  # nothing under the camera picture
        for size in SIZES.values():
            img = rd.step_screen(rd.plan()[0], 1, 1, 32, np.full((*size, 3), 90, np.uint8))
            self.assertEqual(img.shape, (rd.H, rd.W, 3))

    def test_plan_alternates(self):
        steps = rd.plan()
        self.assertTrue(all((a.object == "phone") != (b.object == "phone") for a, b in zip(steps, steps[1:])))
        self.assertEqual(len([s for s in steps if s.view == "app"]), len(rd.APP_STEPS))
        self.assertEqual(len({s[0] for s in rd.STEPS}), len(rd.STEPS))


if __name__ == "__main__":
    unittest.main()
