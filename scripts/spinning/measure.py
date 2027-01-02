"""Does a worker whose onnxruntime threads stop after a look answer the same, and what does it save?

  measure.py pick WORKER                      frames for the two situations, from photos/
  measure.py raw WORKER OUT                   the raw outputs of every processor model on every photo
  measure.py stops WORKER SECONDS             can the option hang? stops and starts by the thousand
  measure.py pace WORKER DEVICE SITUATION OUT the worker's own main() at its pace
  measure.py all                              everything, in order, with the figures
"""
import faulthandler, hashlib, json, os, platform, random, statistics, subprocess, sys, threading, time
from pathlib import Path
from types import SimpleNamespace

if os.environ.get("GITHUB_ACTIONS") != "true":
    sys.exit("only on GitHub's machines")
HERE, MODELS = Path(__file__).resolve().parent, Path("models")
WARM, LENGTH = 6.0, float(os.environ.get("LENGTH", 40))  # seconds
# A hosted Mac needs some 300 ms for the detector and 140 for the check: at 2 looks a second nothing would be left to wait.
RATE = {("cpu", "calm"): 2, ("cpu", "boxes"): 1, ("gpu", "boxes"): 2}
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


def watch(count, what):
    """If count() stands still for 20 seconds: say so with the processor use, which tells a deadlock from a slow look."""
    def watching():
        seen, since = count(), time.monotonic()
        while True:
            time.sleep(1)
            if count() != seen:
                seen, since = count(), time.monotonic()
            elif time.monotonic() - since > 20:
                used = time.process_time(); time.sleep(5)
                print(f"HUNG: {what} stands still after {seen}; the process uses {(time.process_time() - used) / 5:.2f} cores", flush=True)
                if sys.platform == "darwin":
                    subprocess.run(["sample", str(os.getpid()), "2", "-mayDie"])
                sys.stdout.flush(); faulthandler.dump_traceback(); os._exit(3)
    threading.Thread(target=watching, daemon=True).start()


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
        if d.PERSON_CLASS in seen and seen.count(d.CELL_PHONE_CLASS) < 2:
            (boxes if d.CELL_PHONE_CLASS in seen else calm).append(frame)
    print(f"a person and no phone box: {len(calm)} photos; a person and one phone box: {len(boxes)}")
    if min(len(calm), len(boxes)) < 6:
        sys.exit("too few photos")
    np.save("calm.npy", np.stack(calm[:6])); np.save("boxes.npy", np.stack(boxes[:6]))


def raw(worker, out):
    import cv2
    import numpy as np
    d, rt, sessions = load(worker)
    detector = d.create_session(MODELS / "detector.onnx", "cpu", rt.THREADS)
    check = d.create_session(MODELS / "check-raw.onnx", "cpu", rt.THREADS)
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


def stops(worker, seconds):
    """Two sessions in turn, as in a look, two threads each, and pauses from none to 3 ms, so that a start often
    meets a thread just going to sleep; then the worker's own two models the same way, for a third of the time."""
    import numpy as np
    d, rt, sessions = load(worker)
    rng, done = random.Random(0), [0]
    watch(lambda: done[0], "the test for hanging")
    for files, share in (("face", "face"), 1.0), (("detector", "check"), 0.33):
        pair, done[0], slowest = [], 0, 0.0
        for file in files:
            session = d.create_session(MODELS / f"{file}.onnx", "cpu", rt.THREADS)
            one = session.get_inputs()[0]
            fed = {one.name: np.full([1, *one.shape[1:]], 0.4, np.float32)}
            pair.append((session, fed, [v.tobytes() for v in session.run(None, fed)]))
        end = time.monotonic() + float(seconds) * share
        while time.monotonic() < end:
            for session, fed, right in pair:
                start = time.monotonic()
                answer = session.run(None, fed)
                slowest = max(slowest, time.monotonic() - start); done[0] += 1
                assert [v.tobytes() for v in answer] == right
                pause = rng.choice((0, rng.uniform(0, 0.0002), rng.uniform(0, 0.003)))
                if pause > 0.0002:
                    time.sleep(pause)
                elif pause:  # shorter than a sleep can be
                    until = time.perf_counter() + pause
                    while time.perf_counter() < until: pass
        print(f"{Path(worker).name}, {os.cpu_count()} cores, {files[0]} and {files[1]}: {done[0]} stops and starts, none hung, every answer the same; slowest {1000 * slowest:.0f} ms", sessions[-1][1:], flush=True)


def idle(worker):
    """What the process uses in the 400 ms after a run of the detector, when it has nothing to do: the waiting itself."""
    import numpy as np
    d, rt, sessions = load(worker)
    session = d.create_session(MODELS / "detector.onnx", "cpu", rt.THREADS)
    one = session.get_inputs()[0]
    fed, used, nothing = {one.name: np.full([1, *one.shape[1:]], 0.4, np.float32)}, [], []
    for look in range(40):
        session.run(None, fed)
        before = time.process_time(); time.sleep(0.4); used.append(1000 * (time.process_time() - before))
        before = time.process_time(); time.sleep(0.4); nothing.append(1000 * (time.process_time() - before))
    used, nothing = sorted(used), sorted(nothing)
    print(f"{Path(worker).name:10} processor ms in the 400 ms after a look: middle {used[20]:.2f}, from {used[0]:.2f} to {used[-1]:.2f}; in the 400 ms after that: middle {nothing[20]:.2f}, up to {nothing[-1]:.2f}", flush=True)


def pace(worker, device, situation, out):
    import cv2
    import numpy as np
    d, rt, sessions = load(worker)
    looked = [0]
    frames, starts, looks, checks = np.load(situation + ".npy"), [], [], []

    class Camera:
        def __init__(self, *_): pass
        def read(self):
            if not starts:
                watch(lambda: looked[0], "a worker")
            looked[0] += 1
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
    sys.argv = ["run_tracker.py", "--device", device, "--fps", str(RATE[device, situation])]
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
        subprocess.run([sys.executable, "-X", "faulthandler", __file__, *map(str, arguments)], check=True, timeout=900 if arguments[0] in ("stops", "raw") else 240)
    except subprocess.TimeoutExpired:
        sys.exit(f"HUNG, or slower than its limit: {arguments}")


def compare(a, b):
    return {model: sum(a[k] != b[k] for k in a if f"|{model}" in k) for model in ("detector", "check", "face finder")}


def everything():
    print(os.cpu_count(), "cores")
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
    step("stops", plain, 40); step("stops", changed, float(os.environ.get("STOPS", 120)))
    runs = {"plain": plain, "changed": changed, "misspelled": wrong}
    print("\n== the waiting itself", flush=True)
    for name in "plain changed misspelled changed plain".split():
        step("idle", runs[name])
    total = 0
    for device, situation in ("cpu", "calm"), ("cpu", "boxes"), ("gpu", "boxes"):
        if device == "gpu" and platform.system() != "Darwin":
            continue
        print(f"\n== {device}, {situation}, {RATE[device, situation]} looks a second", flush=True)
        kept = {name: [] for name in runs}
        order = "plain changed changed plain changed plain plain changed".split() + ["misspelled"] * ((device, situation) == ("cpu", "calm"))
        if device == "gpu":  # CoreML prepares its copy at the first start; not part of any figure
            try:
                step("pace", plain, device, situation, "pace.json")
            except (subprocess.CalledProcessError, SystemExit) as problem:
                print("GPU mode, plain, does not run on this machine:", problem)
                continue
        for name in order:
            for wait in range(6):  # a hosted Mac is busy with itself at first
                if os.getloadavg()[0] < 2: break
                time.sleep(10)
            load_before = os.getloadavg()[0]
            step("pace", runs[name], device, situation, "pace.json")
            got = json.loads(Path("pace.json").read_text()); sessions = got.pop("sessions"); total += name == "changed"; kept[name].append(got)
            print(f"{name:10}", ", ".join(f"{k} {v:.1f}" for k, v in got.items()), f"; load before {load_before:.1f}", [s[1:] for s in sessions] if len(kept[name]) == 1 else "", flush=True)
        for key in ("processor seconds a minute", "middle ms", "95th ms"):
            for name, rows in kept.items():
                v = [row[key] for row in rows]
                if v: print(f"  {key}, {name}: mean {statistics.mean(v):.1f}, from {min(v):.1f} to {max(v):.1f} ({len(v)} runs)")
    print(f"\n{total} worker starts with the option, none hung or failed")
    return 0 if same else 1


if __name__ == "__main__":
    sys.exit({"pick": pick, "raw": raw, "pace": pace, "stops": stops, "idle": idle, "all": everything}[sys.argv[1]](*sys.argv[2:]))
