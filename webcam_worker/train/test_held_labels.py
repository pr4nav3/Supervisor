"""A picture its source calls a phone picture must never reach training as one with no phone.

  python -m unittest test_held_labels     (in .venv-train, from this folder)

Runs held.build_train and dataset.held_items / teacher_phones on made-up candidates, with the teacher
stubbed out. Until 2026-12-23 "holding phone", "use_phone" and "phone_in_hand" pictures the teacher saw no
phone in were kept with no phone, and repeated as hard negatives.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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
            with mock.patch.object(held, "CACHE", tmp), mock.patch.object(held, "HELDTRAIN", tmp / "heldtrain"), \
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


if __name__ == "__main__":
    unittest.main()
