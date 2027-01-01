"""Test only. Does a start with a proposal give what a start today gives, also with a changed, damaged, locked or half
written folder? gpu_cache.py <out.json>; the child part runs one start."""
import os
if os.environ.get("GITHUB_ACTIONS") != "true": raise SystemExit("only on GitHub's machines")
import json, os, shutil, signal, subprocess, sys, time
from pathlib import Path
import numpy as np
CACHE = Path.home() / "Library/Caches/supervisor-webcam-worker"
if sys.argv[1] == "child":
    _, _, variant, file, out, device = sys.argv
    sys.path.insert(0, f"/tmp/v/{variant}")
    import detectors
    began = time.time()
    session = detectors.create_session(Path(file), device, 2)
    made = time.time() - began
    rng, shape = np.random.default_rng(0), (1, 3, 168, 168) if "check" in file else (1, 3, 640, 640)
    top = 255 if "check" in file else 1
    inputs = [(rng.random(shape) * top).astype(np.float32) for _ in range(4)] + [np.linspace(0, top, int(np.prod(shape)), dtype=np.float32).reshape(shape)]
    got = [session.run(None, {session.get_inputs()[0].name: x}) for x in inputs]
    np.savez(out, *[o for one in got for o in one])
    print(json.dumps({"seconds": round(made, 2), "provider": session.get_providers()[0]}))
    sys.exit()

results, n = [], 0
CHECK, OTHER, FINDER = "/tmp/check/a.onnx", "/tmp/check/b.onnx", "/tmp/finder/phone_detector.onnx"
def begin(variant, file=CHECK, device="gpu"):
    global n
    n += 1
    return subprocess.Popen([sys.executable, __file__, "child", variant, file, f"/tmp/o{n}.npz", device], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True), f"/tmp/o{n}.npz"
def end(started):
    child, out = started
    try: said, wrong = child.communicate(timeout=300)
    except subprocess.TimeoutExpired: child.kill(); return {"exit": "hung"}, None
    about = {"exit": child.returncode, **(json.loads(said) if child.returncode == 0 else {})}
    wrong = [l[:900] for l in wrong.splitlines() if "GPU mode" in l or child.returncode]
    if wrong: about["said"] = wrong[-3:]
    return about, (np.load(out) if child.returncode == 0 else None)
def apart(a, b):
    """The largest difference between two starts' raw outputs; 0 is bit for bit."""
    if a is None or b is None: return None
    return float(max(np.abs(a[k].astype(np.float64) - b[k].astype(np.float64)).max() for k in a.files))
def note(name, about, **more):
    results.append({"name": name, **about, **more}); print(json.dumps(results[-1]), flush=True)
def folders():
    return sorted(str(p.relative_to(CACHE)) for p in CACHE.glob("*/*") if p.is_dir()) if CACHE.exists() else []
def fresh():
    subprocess.run(["chmod", "-R", "u+rwx", str(CACHE)], capture_output=True)
    shutil.rmtree(CACHE, ignore_errors=True); CACHE.is_file() and CACHE.unlink()

base = {}
for file, what in ((FINDER, "detector"), (CHECK, "check a"), (OTHER, "check b")):
    about, base[file] = end(begin("today", file)); note(f"today, {what}, 1", about, size=base[file] and [float(np.abs(base[file][k]).max()) for k in base[file].files][:2])
    for i in (2, 3):
        about, got = end(begin("today", file)); note(f"today, {what}, {i}", about, apart=apart(base[file], got))
note("check a against check b", {}, apart=apart(base[CHECK], base[OTHER]))
for file, what in ((FINDER, "detector"), (CHECK, "check a")):
    _, a = end(begin("today", file, "cpu")); note(f"processor, {what}", {}, **{v: apart(a, end(begin(v, file, "cpu"))[1]) for v in ("kept",)})
    note(f"processor against GPU, {what}", {}, apart=apart(a, base[file]))
# The same graph with other weights: one shared folder shows the mistake, if there is one.
for file in (CHECK, OTHER):
    about, got = end(begin("shared", file)); note(f"one shared folder, {Path(file).name}", about, to_a=apart(base[CHECK], got), to_b=apart(base[OTHER], got))
for variant in ("kept",):
    fresh()
    for file, what in ((FINDER, "detector"), (CHECK, "check")):
        for i in range(1, 4):
            about, got = end(begin(variant, file)); note(f"{variant}, {what}, {i}", about, apart=apart(base[file], got))
    print(folders())
    # An update: the same name, other weights.
    Path("/tmp/new/check").mkdir(parents=True, exist_ok=True)
    for file, old in ((CHECK, OTHER), (OTHER, CHECK), (OTHER, CHECK)):
        shutil.copy(file, "/tmp/new/check/check.onnx")
        about, got = end(begin(variant, "/tmp/new/check/check.onnx"))
        note(f"{variant}, the file is now {Path(file).name}", about, apart=apart(base[file], got), from_the_other=apart(base[old], got), folders=[f for f in folders() if f.startswith("check")])
    def biggest():
        return max((p for p in CACHE.rglob("*") if p.is_file()), key=lambda p: p.stat().st_size)
    def cut(): p = biggest(); os.truncate(p, p.stat().st_size // 2)
    def zeros(): p = biggest(); p.write_bytes(bytes(p.stat().st_size))
    def empty(): [os.truncate(p, 0) for p in CACHE.rglob("*") if p.is_file() and p.name != "done"]
    def half(): [p.unlink() for p in sorted(p for p in CACHE.rglob("*") if p.is_file() and p.name not in ("done", "lock"))[::2]]
    def locked(): subprocess.run(["chmod", "-R", "a-w", str(CACHE)], check=True)
    def a_file(): fresh(); CACHE.write_text("x")
    for harm in (cut, zeros, empty, half, locked, a_file):
        fresh(); end(begin(variant))
        try: harm()
        except Exception as exc: note(f"{variant}, {harm.__name__}: not done", {}, why=repr(exc)); continue
        for i in (1, 2):
            about, got = end(begin(variant)); note(f"{variant}, {harm.__name__}, start {i} after", about, apart=apart(base[CHECK], got))
    for i in (1, 2):
        fresh(); both = [begin(variant), begin(variant)]
        for which, one in enumerate(both):
            about, got = end(one); note(f"{variant}, two at once, {i}.{which + 1}", about, apart=apart(base[CHECK], got))
    for wait in (1, 2, 4, 10, 18, 23):
        fresh(); child, _ = begin(variant); time.sleep(wait); child.send_signal(signal.SIGKILL); child.wait()
        left = sum(p.stat().st_size for p in CACHE.rglob("*") if p.is_file()) if CACHE.exists() else 0
        about, got = end(begin(variant)); note(f"{variant}, killed after {wait} s", about, apart=apart(base[CHECK], got), left=left, finished=bool(list(CACHE.glob("*/*/done"))))
    fresh()
Path(sys.argv[1]).write_text(json.dumps(results, indent=1))
