"""Does a worker whose onnxruntime threads stop after a look answer the same, and what does it save?

  measure.py pick WORKER                      frames for the two situations, from photos/
  measure.py raw WORKER OUT                   the raw outputs of every processor model on every photo
  measure.py stops WORKER                     can the option hang? stops and starts by the thousand
  measure.py pace WORKER DEVICE SITUATION OUT the worker's own main() at 2 looks a second, for a minute
  measure.py all                              everything, in order, with the figures
"""
import hashlib, json, os, platform, statistics, subprocess, sys, time
from pathlib import Path
from types import SimpleNamespace

if os.environ.get("GITHUB_ACTIONS") != "true":
    sys.exit("only on GitHub's machines")
HERE, MODELS = Path(__file__).resolve().parent, Path("models")
WARM, LENGTH = 6.0, 30.0  # seconds
OPTION = "session.force_spinning_stop"


def load(worker):
    sys.path.insert(0, str(Path(worker).resolve()))
    import detectors, run_tracker
    assert Path(detectors.__file__).parent == Path(worker).resolve()
    sessions, real = [], detectors.create_session

    def noted(path, device, threads):
        session = real(path, device, threads)
        try:
            option = session.get_session_options().get_session_config_entry(OPTION)
        except Exception:
            option = "not set"
        sessions.append([Path(path).stem, session.get_providers()[0], threads, option])
        return session

    detectors.create_session = noted
    return detectors, run_tracker, sessions


def frame_of(path):
    import cv2
    import numpy as np
    picture = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_COLOR)
    if picture is None:
        return None
    h, w = picture.shape[:2]  # the middle, cut to 16:9, as a webcam gives it
    tall = min(h, round(w * 9 / 16)); wide = min(w, round(h * 16 / 9))
    return cv2.resize(picture[(h - tall) // 2:][:tall, (w - wide) // 2:][:, :wide], (1280, 720), interpolation=cv2.INTER_AREA)


def photos():
    return [(p.name, f) for p in sorted(Path("photos").iterdir())[:80] if (f := frame_of(p)) is not None]


def pick(worker):
    import numpy as np
    d, rt, _ = load(worker)
    detector = d.UltralyticsYoloDetector(MODELS / "detector.onnx", rt.PHONE_FLOOR, rt.PERSON_SCORE, threads=2, device="cpu")
    calm, boxes = [], []
    for _, frame in photos():
        seen = [b.class_id for b in detector.detect(frame)]
        if d.PERSON_CLASS in seen:
            (boxes if d.CELL_PHONE_CLASS in seen else calm).append(frame)
    print(f"a person and no phone box: {len(calm)} photos; a person and a phone box: {len(boxes)}")
    if min(len(calm), len(boxes)) < 6:
        sys.exit("too few photos")
    np.save("calm.npy", np.stack(calm[:6])); np.save("boxes.npy", np.stack(boxes[:6]))


def raw(worker, out):
    import cv2
    import numpy as np
    d, rt, sessions = load(worker)
    detector = d.create_session(MODELS / "detector.onnx", "cpu", rt.THREADS)
    check = d.create_session(MODELS / "check.onnx", "cpu", rt.THREADS)
    face = cv2.FaceDetectorYN.create("onnx", np.fromfile(str(MODELS / "face.onnx"), np.uint8), np.empty(0, np.uint8), (320, 320), 0.05, 0.3, 5000)
    found, faces = {}, 0
    for name, frame in photos():
        fed = d.letterbox(frame, d.INPUT_SIZE)[0][:, :, ::-1].astype(np.float32) / 255.0
        answers = {"detector": detector.run(None, {detector.get_inputs()[0].name: np.ascontiguousarray(fed.transpose(2, 0, 1)[None])})}
        for i, box in enumerate(((400, 200, 200, 300), (0, 0, 90, 120))):
            cut = d.crop(frame, d.Box(*box, 0.5, d.CELL_PHONE_CLASS), rt.VERIFIER_SCALE, rt.VERIFIER_SIZE)
            answers[f"check {i}"] = check.run(None, {"crop": np.ascontiguousarray(cut[:, :, ::-1].transpose(2, 0, 1)[None]).astype(np.float32)})
        face.setInputSize((960, 540))
        rows = face.detect(cv2.resize(frame, (960, 540), interpolation=cv2.INTER_AREA))[1]
        faces += rows is not None
        answers["face finder"] = [np.zeros(0) if rows is None else rows]
        for model, values in answers.items():
            assert all(np.isfinite(v).all() for v in values), (name, model)
            found[f"{name}|{model}"] = hashlib.sha256(b"".join(str((v.dtype, v.shape)).encode() + v.tobytes() for v in values)).hexdigest()
    Path(out).write_text(json.dumps({"sessions": sessions, "faces": faces, "found": found}))


def stops(worker):
    """The smallest model, so the threads stop and start as often as possible, with pauses from none to past any spinning."""
    import numpy as np
    d, rt, sessions = load(worker)
    one, two = (d.create_session(MODELS / "face.onnx", "cpu", rt.THREADS) for _ in range(2))  # the worker has two as well
    fed = {one.get_inputs()[0].name: np.full([n if isinstance(n, int) else 1 for n in one.get_inputs()[0].shape], 114, np.float32)}
    right, slowest, runs, end = [v.tobytes() for v in one.run(None, fed)], 0.0, 0, time.monotonic() + 60
    while time.monotonic() < end:
        for pause in (0, 0, 0, 0.0001, 0, 0.001, 0, 0.01, 0, 0.1):
            for session in (one, two):
                start = time.monotonic()
                answer = session.run(None, fed)
                slowest = max(slowest, time.monotonic() - start); runs += 1
                assert [v.tobytes() for v in answer] == right
            time.sleep(pause)
    print(f"{runs} runs in a minute, none hung, all answers the same; slowest {1000 * slowest:.0f} ms", sessions[0][1:], flush=True)


def pace(worker, device, situation, out):
    import cv2
    import numpy as np
    d, rt, sessions = load(worker)
    frames, starts, looks, checks = np.load(situation + ".npy"), [], [], []

    class Camera:
        def __init__(self, *_): pass
        def read(self):
            starts.append((time.monotonic(), time.process_time()))  # the processor time of every thread
            if starts[-1][0] - starts[0][0] > WARM + LENGTH:
                return False, None
            return True, frames[len(starts) % len(frames)].copy()
        isOpened = lambda self: True
        set = release = lambda self, *_: None

    real = d.PhoneVerifier.logits
    d.PhoneVerifier.logits = lambda self, crops: checks.append(len(crops)) or real(self, crops)
    rt.cv2 = SimpleNamespace(**{**vars(cv2), "VideoCapture": Camera})
    rt.emit = lambda row: looks.append((time.monotonic() - starts[-1][0], row))
    rt.verify_models = lambda *_: {rt.DETECTOR: MODELS / "detector.onnx", rt.VERIFIER: MODELS / "check.onnx", rt.FACE_MODEL: MODELS / "face.onnx"}
    sys.argv = ["run_tracker.py", "--device", device]
    before = time.monotonic()
    rt.main()
    last = looks.pop()[1]
    assert last.get("error") == "The camera stopped sending frames.", last
    assert not any(row["phone_in_frame"] for _, row in looks)
    first = next(i for i, (at, _) in enumerate(starts) if at - starts[0][0] >= WARM)
    wall, used = starts[-1][0] - starts[first][0], starts[-1][1] - starts[first][1]
    ms = sorted(1000 * took for took, row in looks[first:] if row["detected"])  # now and then a frame comes a hair early and waits
    Path(out).write_text(json.dumps({"processor seconds a minute": 60 * used / wall, "looks a second": len(ms) / wall, "middle ms": statistics.median(ms),
                                     "95th ms": ms[int(0.95 * len(ms))], "slowest ms": ms[-1], "start s": starts[0][0] - before, "checks": sum(checks), "sessions": sessions}))


def step(*arguments):
    try:
        subprocess.run([sys.executable, "-X", "faulthandler", __file__, *map(str, arguments)], check=True, timeout=240)
    except subprocess.TimeoutExpired:
        sys.exit(f"HUNG, or slower than 4 minutes: {arguments}")


def compare(a, b):
    return {model: sum(a[k] != b[k] for k in a if f"|{model}" in k) for model in ("detector", "check", "face finder")}


def everything():
    plain, changed, wrong = HERE / "plain", HERE / "changed", Path("misspelled")
    wrong.mkdir()
    for path in changed.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        (wrong / path.name).write_text(text.replace(OPTION, OPTION + "ped"), encoding="utf-8")
    step("pick", plain)
    print("\n== the same answers?")
    for name, worker in ("plain 1", plain), ("changed 1", changed), ("plain 2", plain), ("changed 2", changed):
        step("raw", worker, name + ".json")
    r = {name: json.loads(Path(name + ".json").read_text()) for name in ("plain 1", "plain 2", "changed 1", "changed 2")}
    print("sessions, plain:", r["plain 1"]["sessions"]); print("sessions, changed:", r["changed 1"]["sessions"])
    print(len(r["plain 1"]["found"]) // 4, "photos; a face in", r["plain 1"]["faces"])
    same = True
    for a, b in ("plain 1", "plain 2"), ("changed 1", "changed 2"), ("plain 1", "changed 1"), ("plain 2", "changed 2"):
        off = compare(r[a]["found"], r[b]["found"]); same &= not any(off.values())
        print(f"{a} against {b}: answers that differ: {off}")
    if not same:
        print("so the figures below only say what it costs, not that it may be used")
    print("\n== can it hang?", flush=True)
    step("stops", plain); step("stops", changed)
    runs = {"plain": plain, "changed": changed, "misspelled": wrong}
    for device, situation in ("cpu", "calm"), ("cpu", "boxes"), ("gpu", "boxes"):
        if device == "gpu" and platform.system() != "Darwin":
            continue
        print(f"\n== {device}, {situation}", flush=True)
        kept = {name: [] for name in runs}
        order = "plain changed changed plain changed plain plain changed".split() + ["misspelled"] * ((device, situation) == ("cpu", "calm"))
        if device == "gpu":  # CoreML prepares its copy at the first start; not part of any figure
            step("pace", plain, device, situation, "pace.json")
        for name in order:
            load_before = os.getloadavg()[0]
            step("pace", runs[name], device, situation, "pace.json")
            got = json.loads(Path("pace.json").read_text()); sessions = got.pop("sessions"); kept[name].append(got)
            print(f"{name:10}", ", ".join(f"{k} {v:.1f}" for k, v in got.items()), f"; load before {load_before:.1f}", [s[1:] for s in sessions] if len(kept[name]) == 1 else "", flush=True)
        for key in ("processor seconds a minute", "middle ms", "95th ms"):
            for name, rows in kept.items():
                v = [row[key] for row in rows]
                if v: print(f"  {key}, {name}: mean {statistics.mean(v):.1f}, from {min(v):.1f} to {max(v):.1f} ({len(v)} runs)")
    return 0 if same else 1


if __name__ == "__main__":
    sys.exit({"pick": pick, "raw": raw, "pace": pace, "stops": stops, "all": everything}[sys.argv[1]](*sys.argv[2:]))
