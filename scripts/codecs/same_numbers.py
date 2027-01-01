"""What the worker asks of OpenCV, on pictures, so two builds can be compared.
   same_numbers.py make OUT.npz MODELS PICTURE...   |   same_numbers.py compare A.npz B.npz"""
import sys
from pathlib import Path
import numpy as np
if sys.argv[1] == "compare":
    a, b = np.load(sys.argv[2]), np.load(sys.argv[3]); off = 0
    print(sys.argv[2], "against", sys.argv[3], "-", len(a.files), "results, same names:", sorted(a.files) == sorted(b.files))
    for k in a.files:
        x, y = a[k], b[k]
        if x.shape != y.shape: off += 1; print("  DIFFERENT SIZE", k, x.shape, y.shape)
        elif not np.array_equal(x, y):
            off += 1; d = np.abs(x.astype(np.float64) - y.astype(np.float64)); print(f"  different {k}: {np.count_nonzero(d)} of {d.size} values, largest {d.max():.6g}")
    print("  results that differ:", off); sys.exit()
sys.path.insert(0, "app/webcam_worker")
import cv2
import detectors as D, run_tracker as R
out, models = {}, Path(sys.argv[3])
yolo = D.UltralyticsYoloDetector(models / "phone_detector.onnx", 0.001, 0.05, threads=2, device="cpu")
rng = np.random.default_rng(7)
def face_model(score):
    return cv2.FaceDetectorYN.create("onnx", np.fromfile(str(models / R.FACE_MODEL), dtype=np.uint8), np.empty(0, np.uint8), (320, 320), score, 0.3, 5000)
for path in sys.argv[4:]:
    image, name = cv2.imread(path), Path(path).stem
    out[name + " read"] = image
    for w, h in ((1280, 720), (1920, 1080), (640, 480)):
        frame = cv2.resize(image, (w, h)); at = f"{name} {w}x{h} "
        out[at + "frame"] = frame
        out[at + "letterbox"] = D.letterbox(frame, 640)[0]
        for score in (R.FACE_SCORE, 0.05):
            face, _ = R.detect_face(face_model(score), frame, None)
            out[at + f"face {score}"] = np.zeros(0) if face is None else face
        boxes = yolo.detect(frame)
        out[at + "boxes"] = np.array([[b.x, b.y, b.w, b.h, b.score, b.class_id] for b in sorted(boxes, key=lambda b: (b.class_id, -b.score, b.x))])
        for i in range(60):
            x, y, bw, bh = rng.uniform(0, w * .8), rng.uniform(0, h * .8), *rng.uniform(8, h * .5, 2)
            out[at + f"crop {i}"] = D.crop(frame, D.Box(x, y, bw, bh, .5, 67), 1.8, 168)
        ok, jpg = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 55]); out[at + "jpg"] = jpg
        out[at + "grey"] = R.three_channels(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
        drawn = frame.copy(); R.draw_boxes(drawn, None, boxes, boxes); out[at + "drawn"] = drawn
np.savez(sys.argv[2], **out)
print(cv2.__version__, len(out), "results; faces:", sum(1 for k, v in out.items() if "face" in k and v.size), "boxes:", sum(len(v) for k, v in out.items() if k.endswith("boxes")))
