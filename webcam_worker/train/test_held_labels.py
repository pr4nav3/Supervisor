"""Label rules of the detector's training build. A picture its source calls a phone picture must never reach
training as one with no phone; one phone gets one box; outlines are boxes; a fix that makes a phone wins.

  python -m unittest test_held_labels     (in .venv-train, from this folder)

Runs held.build_train and dataset.held_items / teacher_phones on made-up candidates, with the teacher
stubbed out. Until 2026-12-23 "holding phone", "use_phone" and "phone_in_hand" pictures the teacher saw no
phone in were kept with no phone, and repeated as hard negatives.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

import dataset
import held

PHONE = dataset.PHONE
REGION = (0.5, 0.5, 0.4, 0.6)  # a hand-and-phone region, as cx, cy, w, h


class HeldPhoneLabels(unittest.TestCase):
    def pool(self, cands: list[dict], teacher: list[list]) -> list[dict]:
        """build_train, then what dataset.build does with the held phone pictures; teacher: its boxes on every
        picture, [cls, cx, cy, w, h, conf]. Returns the pictures kept."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "heldtrain").mkdir()
            for n, c in enumerate(cands):
                c.update(path=str(tmp / f"{n}.jpg"), group=f"g{n}", origin=f"test {n}", kind=c.get("kind", "phone"))
                Path(c["path"]).write_bytes(b"")
            (tmp / "train-cands.json").write_text(json.dumps(cands))
            with mock.patch.object(held, "CACHE", tmp), mock.patch.object(held, "DATA", tmp), \
                 mock.patch.object(held, "teacher_phones", lambda items: [it.update(teacher=0.0) for it in items]), \
                 mock.patch.object(dataset, "DATA", tmp), \
                 mock.patch.object(dataset, "teacher_boxes", lambda paths: {str(p): teacher for p in paths}):
                held.build_train()
                items = dataset.held_items()
                return dataset.teacher_phones([it for it in items if it["phone"]])

    def test_region_labels_never_become_negatives(self):
        for source, label in (("hold-oghj8", "holding phone"), ("exam_cheating-keaor", "use_phone"),
                              ("phoneinhand", "phone_in_hand")):
            with self.subTest(label):
                kept = self.pool([{"source": source, "phone": 1, "boxes": [[label, *REGION]]}], teacher=[])
                self.assertEqual([it["path"].name for it in kept if not any(b[0] == PHONE for b in it["boxes"])], [])

    def test_teacher_phone_inside_the_region_is_kept(self):
        kept = self.pool([{"source": "hold-oghj8", "phone": 1, "boxes": [["holding phone", *REGION]]}],
                         teacher=[[PHONE, 0.5, 0.5, 0.1, 0.2, 0.9]])
        self.assertEqual([[b for b in it["boxes"] if b[0] == PHONE] for it in kept], [[(PHONE, 0.5, 0.5, 0.1, 0.2)]])

    def test_teacher_phone_outside_the_region_is_left_out(self):
        kept = self.pool([{"source": "hold-oghj8", "phone": 1, "boxes": [["holding phone", *REGION]]}],
                         teacher=[[PHONE, 0.05, 0.05, 0.05, 0.05, 0.9]])
        self.assertEqual(kept, [])

    def test_phone_picture_without_a_phone_box_stops_the_build(self):
        with self.assertRaises(ValueError):
            self.pool([{"source": "study-detection", "phone": 1, "boxes": [["smartphone", *REGION]]}], teacher=[])



class BuildRules(unittest.TestCase):
    def test_a_loose_box_round_a_teacher_phone_is_not_a_second_phone(self):
        """human_phones keeps a drawn phone the teacher misses, but not a hand-and-phone box round the
        teacher's own phone (275 proctoring frames had two boxes on one phone until 2026-12-23)."""
        loose, elsewhere = (0.5, 0.5, 0.4, 0.4), (0.1, 0.1, 0.05, 0.05)
        item = {"path": Path("f.jpg"), "source": "online-proctoring-system-x27ou", "phone": True, "labelled": set(),
                "boxes": [(PHONE, *loose), (PHONE, *elsewhere)]}
        with mock.patch.object(dataset, "teacher_boxes", lambda paths: {"f.jpg": [[PHONE, 0.5, 0.5, 0.1, 0.1, 0.9]]}):
            kept = dataset.teacher_phones([item], human_phones=True)
        self.assertEqual(sorted(b[1:] for b in kept[0]["boxes"] if b[0] == PHONE), [elsewhere, (0.5, 0.5, 0.1, 0.1)])

    def test_an_outline_label_is_read_as_its_box(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "roboflow" / "set"
            (root / "train" / "images").mkdir(parents=True)
            (root / "train" / "labels").mkdir()
            (root / "data.yaml").write_text("names: ['cell phone', 'laptop']\n")
            (root / "train" / "images" / "a_jpg.rf.0a.jpg").write_bytes(b"")
            (root / "train" / "labels" / "a_jpg.rf.0a.txt").write_text("0 0.2 0.2 0.4 0.2 0.4 0.6 0.2 0.6\n")
            with mock.patch.object(dataset, "RAW", Path(tmp)):
                item = dataset.roboflow_items("set")[0]
        self.assertTrue(item["phone"])
        self.assertEqual([tuple(round(v, 6) for v in b) for b in item["boxes"]], [(PHONE, 0.3, 0.4, 0.2, 0.4)])

    def test_a_fix_that_makes_a_phone_wins_over_a_drop(self):
        """relabel 1 and a drop not on a labelled phone, on one picture: it stays, with the phone."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for d in ("old/images/train", "old/labels/train", "set/images/train", "set/labels/train"):
                (tmp / d).mkdir(parents=True)
            src = tmp / "old" / "images" / "train" / "held-x_000001.jpg"
            cv2.imwrite(str(src), np.zeros((100, 200, 3), np.uint8))
            (tmp / "old" / "labels" / "train" / "held-x_000001.txt").write_text("")
            os.link(src, tmp / "set" / "images" / "train" / "held-x_000007.jpg")
            (tmp / "set" / "labels" / "train" / "held-x_000007.txt").write_text("0 0.5 0.5 0.5 0.9\n")
            fixes = tmp / "fixes.csv"
            fixes.write_text("image,x1,y1,x2,y2,action,new_label,reason\n"
                             f"{src},20,20,60,80,relabel,1,a phone\n{src},120,10,190,90,drop,,unclear\n")
            with mock.patch.object(dataset, "DATA", tmp):
                dataset.apply_fixes("set", fixes)
            labels = list((tmp / "set" / "labels" / "train").iterdir())
            self.assertEqual([p.name for p in labels], ["nodistil-held-x_000007.txt"])
            self.assertIn(f"{PHONE} 0.200000 0.500000 0.200000 0.600000", labels[0].read_text())


if __name__ == "__main__":
    unittest.main()
