"""Score a desk test recorded with record_desk.py: the shipped phone detector against the new set-up, both
through the worker's own code and its reminder rule.

  .venv-webcam\\Scripts\\python.exe webcam_worker\\train\\score_desk.py data\\desk-own\\<date-time> [--device gpu]

Nothing here shows a picture or uses the network; it prints counts only.

Shipped: models/yolo26s.onnx (sha256 c43ce2bd...), a frame has a phone when a phone box reaches 0.24.
New: the worker as it is now (run_tracker.py), models/phone_detector.onnx with the phone check at its
frozen numbers.
Stock and stock+check: the untrained YOLO26s (data/yolo26s-stock.onnx), alone at its old 0.15 and with our
phone check. They show what the training added and decide no mark. Each picture goes through the same rule as in the app, 3 of the last 5 checks to turn the
reminder on and 2 clear ones to turn it off (labels.py), at the worker's pace: a check every half second,
five a second while any of the last five checks saw a phone (the pace after a check is chosen before it,
as in run_tracker, so a first hit still waits out the half second). Pictures were taken five a second, so the
worker takes the first one due and skips the rest, and a picture it skipped shows the reminder as the last
check left it.

State carries over from step to step, as it does in real use: the rule starts off at the start of each pass
and is never reset between steps. Each step opens with six seconds of changing over, which the rule also
sees (those pictures are never scored), so a reminder left on by a phone step has long cleared before the
next step is scored, unless the phone really is still in view. Resetting at each step would hide exactly
that case, and starting each step cold would hide a reminder that is slow to switch on.

A step counts on its scored pictures (record_desk.scored: looked over, not changing over, not "unsure"):
- a phone step is noticed when the reminder is on at a scored picture with the phone in view;
- a step with another object, or with nothing held, sets the reminder off when it is on at a scored
  picture without a phone;
in both cases only once the latest three checks that saw a phone were all on scored pictures of that step
with the same answer, so the changeover, a phone still on from the step before, or one or two stray hits
decide nothing.
The marks, fixed before any recording:
- phone steps noticed: no fewer than shipped;
- steps with another object that set off the reminder: at most half of shipped's, or none if shipped has
  one or none;
- steps with nothing held (empty hands, hand at the face, typing, leaning) that set it off: no more than
  shipped's.
The wide pass (1280x720) and the short app-view pass (the camera opened as the app opens it, what the app
sees today) are scored separately. Pictures not looked over do not count; the script says how many, and
gives no verdict until every step of both passes is recorded and looked over. A step skipped while recording
(record_desk keeps no pictures of it) is named and left out for both set-ups; a pass with no phone step, no
other-object step or no nothing-held step left gives no verdict.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

HERE = Path(__file__).resolve().parent
WORKER = HERE.parent
sys.path.insert(0, str(WORKER))
sys.path.insert(0, str(HERE))

import record_desk  # noqa: E402
from labels import TrackerState  # noqa: E402

SHIPPED = "yolo26s.onnx"
SHIPPED_SHA256 = "c43ce2bdc94bc8ed8c4feccf4d3dee953838aff98ef877894963d624e22fb5ed"
SHIPPED_SCORE = 0.24
STOCK = HERE / "data" / "yolo26s-stock.onnx"
STOCK_SCORE = 0.15  # the app's threshold while it shipped the stock model
IDLE_FPS = 2.0  # run_tracker's --fps default, the app's watch rate
NOTHING_HELD = "none"


@dataclass
class StepResult:
    view: str
    step: str
    object: str
    scored_phone: int = 0
    scored_none: int = 0
    on_phone: dict = field(default_factory=dict)  # model -> reminder on at a scored phone picture
    on_none: dict = field(default_factory=dict)  # model -> reminder on at a scored no-phone picture

    @property
    def kind(self) -> str:
        if self.object == "phone":
            return "phone"
        return "nothing held" if self.object == NOTHING_HELD else "other object"


SLACK = 0.05  # seconds: a camera's pictures do not arrive exactly every fifth of a second


def replay(rows: list[dict], raw: Callable[[dict], bool], burst_fps: float, idle_fps: float = IDLE_FPS) -> list[bool]:
    """The reminder at each picture of one pass (rows in time order), at the worker's pace. As in
    run_tracker, the pace after a check is the one chosen before it: the first hit after a quiet spell still
    waits out the idle half second, and only then do checks come five a second."""
    state = TrackerState.default().phone
    on, out, last, fps = False, [], None, idle_fps
    for r in rows:
        t = float(r["seconds"])
        if last is None or t - last >= 1.0 / fps - SLACK:
            last = t
            fps = burst_fps if state.recent_hit() else idle_fps
            on = state.update(raw(r))
        out.append(on)
    return out


def score_pass(rows: list[dict], raws: dict[str, Callable[[dict], bool]], burst_fps: float) -> list[StepResult]:
    """One pass: every picture through each model's rule, then per step what the scored pictures show.
    The reminder counts for a step only while the latest hit is a scored picture of that step with the same
    answer: a phone seen while changing over, or in the step before, decides nothing."""
    rows = sorted(rows, key=lambda r: float(r["seconds"]))
    counted = {id(r) for r in record_desk.scored(rows)}
    steps: dict[str, StepResult] = {}
    for r in rows:
        steps.setdefault(r["step"], StepResult(r["file"].split("/")[0], r["step"], r["object"]))
    for model, raw in raws.items():
        hits: set[int] = set()

        def seen(r, raw=raw, hits=hits):
            hit = raw(r)
            if hit:
                hits.add(id(r))
            return hit

        latest, run = None, 0  # (step, answer) of the latest hit, None if not on a scored picture; hits in a row with it
        for r, on in zip(rows, replay(rows, seen, burst_fps)):
            if id(r) in hits:
                now = (r["step"], r["phone"]) if id(r) in counted else None
                latest, run = now, run + 1 if now == latest else 1
            s = steps[r["step"]]
            s.on_phone.setdefault(model, False)
            s.on_none.setdefault(model, False)
            if id(r) in counted and on and latest == (r["step"], r["phone"]) and run >= 3:
                if r["phone"] == "yes":
                    s.on_phone[model] = True
                else:
                    s.on_none[model] = True
    for r in rows:
        if id(r) in counted:
            s = steps[r["step"]]
            s.scored_phone += r["phone"] == "yes"
            s.scored_none += r["phone"] == "no"
    return list(steps.values())


def tally(steps: list[StepResult], model: str) -> dict:
    return {
        "phone steps noticed": sum(1 for s in steps if s.kind == "phone" and s.scored_phone and s.on_phone[model]),
        "phone steps": sum(1 for s in steps if s.kind == "phone" and s.scored_phone),
        "other object steps set off": sum(1 for s in steps if s.kind == "other object" and s.scored_none and s.on_none[model]),
        "other object steps": sum(1 for s in steps if s.kind == "other object" and s.scored_none),
        "nothing held steps set off": sum(1 for s in steps if s.kind == "nothing held" and s.scored_none and s.on_none[model]),
        "nothing held steps": sum(1 for s in steps if s.kind == "nothing held" and s.scored_none),
    }


def marks(shipped: dict, new: dict) -> dict[str, bool]:
    s, n = shipped["other object steps set off"], new["other object steps set off"]
    return {
        "phone steps noticed, no fewer than shipped": new["phone steps noticed"] >= shipped["phone steps noticed"],
        "other objects, at most half of shipped's (none if shipped has one or none)": n == 0 if s <= 1 else 2 * n <= s,
        "nothing held, no more than shipped": new["nothing held steps set off"] <= shipped["nothing held steps set off"],
    }


def counts(rows: list[dict]) -> dict:
    kept = {id(r) for r in record_desk.scored(rows)}
    rest = [r for r in rows if id(r) not in kept]
    return {
        "pictures": len(rows),
        "scored": len(kept),
        "changing over": sum(1 for r in rest if r["between"] == "yes"),
        "not looked over": sum(1 for r in rest if r["between"] == "no" and r["checked"] not in ("yes", "filled")),
        "not sure": sum(1 for r in rest if r["between"] == "no" and r["checked"] in ("yes", "filled") and r["phone"] == "unsure"),
    }


def missing(rows: list[dict]) -> tuple[list[str], list[str]]:
    """Both passes: (steps skipped, steps not ready). Skipping leaves no pictures, so a planned step with none
    was skipped if a later one was recorded; with nothing after it, the recording stopped early."""
    plan = [(s.view, s.name) for s in record_desk.plan()]
    key = lambda r: (r["file"].split("/")[0], r["step"])
    have = {key(r) for r in rows if r["between"] == "no"}  # stopped while changing over: nothing recorded
    last = max((k for k, p in enumerate(plan) if p in have), default=-1)
    unseen = {key(r) for r in rows if r["between"] == "no" and r["checked"] not in ("yes", "filled")}
    skipped = [f"{v} {n}" for k, (v, n) in enumerate(plan) if (v, n) not in have and k < last]
    left = [f"{v} {n} (not recorded)" for k, (v, n) in enumerate(plan) if (v, n) not in have and k > last]
    return skipped, left + [f"{v} {n} (not all looked over)" for v, n in plan if (v, n) in unseen]


def report(view: str, rows: list[dict], steps: list[StepResult], models: list[str]) -> bool:
    """The table and, once every step of the pass is recorded and looked over, the marks."""
    c = counts(rows)
    print(f"\n{view} pass: {c['pictures']} pictures, {c['scored']} scored; left out: {c['changing over']} changing over, "
          f"{c['not looked over']} not looked over, {c['not sure']} not sure")
    print("  step                 kind           scored (phone/none)   " + "   ".join(f"{m:>11}" for m in models))
    for s in steps:
        if s.kind == "phone":
            cells = ["noticed" if s.on_phone[m] else "missed" for m in models] if s.scored_phone else ["-"] * len(models)
        else:
            cells = ["set off" if s.on_none[m] else "quiet" for m in models] if s.scored_none else ["-"] * len(models)
        extra = ""
        if s.kind == "phone" and s.scored_none and any(s.on_none[m] for m in models):
            extra = "  (on with the phone out of view: " + ", ".join(m for m in models if s.on_none[m]) + ")"
        print(f"  {s.step:20} {s.kind:14} {s.scored_phone:5}/{s.scored_none:<5}            " + "   ".join(f"{x:>11}" for x in cells) + extra)
    t = {m: tally(steps, m) for m in models}
    for key in ("phone steps noticed", "other object steps set off", "nothing held steps set off"):
        total = t[models[0]][key.replace(" noticed", "").replace(" set off", "")]
        print(f"  {key}: " + ", ".join(f"{m} {t[m][key]}/{total}" for m in models))
    empty = [k for k in ("phone steps", "other object steps", "nothing held steps") if not t["new"][k]]
    if empty:
        print("  NO RESULT: nothing scored for " + ", ".join(empty))
        return False
    ok = marks(t["shipped"], t["new"])
    for k, v in ok.items():
        print(f"  {'PASS' if v else 'FAIL'}  {k}")
    return all(ok.values())


def phone_finders(device: str) -> dict[str, Callable]:
    """Frame -> phone seen this check, for the shipped detector, the worker as it is now, and stock without and with the check."""
    import run_tracker as rt
    from detectors import CELL_PHONE_CLASS, UltralyticsYoloDetector
    from download_models import DETECTOR, VERIFIER, verify_models

    shipped_path = WORKER / "models" / SHIPPED
    if hashlib.sha256(shipped_path.read_bytes()).hexdigest() != SHIPPED_SHA256:
        raise SystemExit(f"{shipped_path} is not the shipped detector (sha256 {SHIPPED_SHA256[:8]}...)")
    paths = verify_models()
    shipped = UltralyticsYoloDetector(shipped_path, SHIPPED_SCORE, rt.PERSON_SCORE, threads=rt.THREADS, device=device)
    detector = UltralyticsYoloDetector(paths[DETECTOR], rt.PHONE_FLOOR, rt.PERSON_SCORE, threads=rt.THREADS, device=device)
    stock = UltralyticsYoloDetector(STOCK, STOCK_SCORE, rt.PERSON_SCORE, threads=rt.THREADS, device=device)
    stock_low = UltralyticsYoloDetector(STOCK, rt.PHONE_FLOOR, rt.PERSON_SCORE, threads=rt.THREADS, device=device)
    check = rt.load_phone_check(paths[VERIFIER], device)

    def phones(det, frame):
        return [b for b in det.detect(frame) if b.class_id == CELL_PHONE_CLASS]

    return {
        "shipped": lambda frame: bool(phones(shipped, frame)),
        "new": lambda frame: bool(check.check(frame, phones(detector, frame))),
        "stock": lambda frame: bool(phones(stock, frame)),
        "stock+check": lambda frame: bool(check.check(frame, phones(stock_low, frame))),
    }


def main() -> int:
    import cv2
    import numpy as np
    import run_tracker as rt

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--device", choices=["cpu", "gpu"], default="cpu")
    args = parser.parse_args()
    rows = record_desk.read_labels(args.folder)
    finders = phone_finders(args.device)
    cache: dict[tuple, bool] = {}

    def raw_for(model):
        def raw(r):
            key = (model, r["file"])
            if key not in cache:
                frame = cv2.imdecode(np.fromfile(str(args.folder / r["file"]), np.uint8), cv2.IMREAD_COLOR)
                cache[key] = finders[model](frame)
            return cache[key]
        return raw

    print(f"{args.folder}: shipped = {SHIPPED} at {SHIPPED_SCORE}; new = the worker now (detector, phone check at "
          f"{rt.PHONE_SCORE}, floor {rt.PHONE_FLOOR}, weight {rt.VERIFIER_WEIGHT}); reminder 3 of 5 on, 2 clear off; "
          f"checks at {IDLE_FPS:g} a second, {rt.BURST_FPS:g} after a hit; state carried over between steps")
    verdict(rows, {m: raw_for(m) for m in finders}, rt.BURST_FPS)
    return 0


def verdict(rows: list[dict], raws: dict[str, Callable[[dict], bool]], burst_fps: float) -> bool:
    """Both passes, printed; True only if every step is recorded or skipped, every recorded one is looked
    over, each pass has phone, other-object and nothing-held steps to score, and every mark passes."""
    skipped, left = missing(rows)
    if skipped:
        print("Skipped, left out for both set-ups: " + ", ".join(skipped))
    if left:
        print(f"NO RESULT: {len(left)} steps are not ready: " + "; ".join(left))
        return False
    passed = True
    for view in ("wide", "app"):
        part = [r for r in rows if r["file"].startswith(view + "/")]
        if not part:
            print(f"NO RESULT: nothing recorded in the {view} pass")
            passed = False
            continue
        passed &= report(view, part, score_pass(part, raws, burst_fps), list(raws))
    print("\nall marks pass" if passed else "\nno pass: a mark fails, or a pass has nothing to score (see above)")
    return passed


if __name__ == "__main__":
    raise SystemExit(main())
