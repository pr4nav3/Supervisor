import statistics, sys, time
from pathlib import Path
sys.path.insert(0, "webcam_worker")
import cv2
from detectors import CELL_PHONE_CLASS, PERSON_CLASS, UltralyticsYoloDetector
from download_models import DETECTOR, VERIFIER, verify_models
from run_tracker import PERSON_SCORE, PHONE_FLOOR, THREADS, load_phone_check
pictures = sorted(p for p in Path(sys.argv[1]).expanduser().iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png"))
frames = {p.name: cv2.imread(str(p)) for p in pictures}
frames = {name: frame for name, frame in frames.items() if frame is not None}
if not frames:
    sys.exit("No .jpg or .png pictures in that folder (HEIC photos have to be exported as JPEG first).")
paths, seen = verify_models(), {}
for device in ("cpu", "gpu"):
    began = time.perf_counter()
    detector = UltralyticsYoloDetector(paths[DETECTOR], PHONE_FLOOR, PERSON_SCORE, threads=THREADS, device=device)
    check = load_phone_check(paths[VERIFIER], device)
    print(f"{device}: {detector.provider}, loaded in {time.perf_counter() - began:.1f} s")
    for name, frame in frames.items():
        times = []
        for look in range(11):
            began = time.perf_counter()
            boxes = detector.detect(frame)
            phones = check.check(frame, [b for b in boxes if b.class_id == CELL_PHONE_CLASS])
            times.append(1000 * (time.perf_counter() - began))
        likely = [b for b in boxes if b.class_id == CELL_PHONE_CLASS]
        check.threshold, kept = 0.0, check.threshold
        scores = [b.score for b in check.check(frame, likely)]
        check.threshold = kept
        seen[device, name] = (bool(phones), any(b.class_id == PERSON_CLASS for b in boxes), max(scores, default=0.0), times[0], statistics.median(times[1:]))
print(f"\n{'picture':32} {'phone':>11} {'person':>11} {'phone score':>15} {'first look ms':>15} {'usual look ms':>15}   (processor / GPU)")
different = 0
for name in frames:
    a, b = seen["cpu", name], seen["gpu", name]
    same = a[:2] == b[:2] and abs(a[2] - b[2]) < 0.05
    different += not same
    word = lambda yes: "yes" if yes else "no"
    print(f"{name[:32]:32} {word(a[0]) + ' / ' + word(b[0]):>11} {word(a[1]) + ' / ' + word(b[1]):>11} {a[2]:>7.3f} / {b[2]:.3f} {a[3]:>7.0f} / {b[3]:<5.0f} {a[4]:>7.0f} / {b[4]:<5.0f} {'' if same else '  DIFFERENT'}")
print(f"\n{len(frames)} pictures, {different} with a different answer")
