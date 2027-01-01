"""Test only. Does a phone check of the real one's shape start in GPU mode on a Mac, how much of it runs there, how
far is it from the processor, and how fast? phone_gpu.py <out.json>; the child part is one start."""
import os
if os.environ.get("GITHUB_ACTIONS") != "true": raise SystemExit("only on GitHub's machines")
import json, re, subprocess, sys, time
import numpy as np
if sys.argv[1] == "child":
    import onnxruntime as ort
    spec = json.loads(sys.argv[2])
    opts = ort.SessionOptions()
    opts.intra_op_num_threads, opts.inter_op_num_threads, opts.log_severity_level = 2, 1, 1
    opts.enable_mem_pattern = False
    if spec.get("fixed"): opts.add_free_dimension_override_by_name("N", 1)
    if spec.get("no_cpu"): opts.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
    opts.enable_profiling, opts.profile_file_prefix = True, f"/tmp/profile-{time.time()}"
    providers = ["CPUExecutionProvider"] if spec["on"] == "cpu" else [("CoreMLExecutionProvider", spec["options"]), "CPUExecutionProvider"]
    began = time.time(); session = ort.InferenceSession(open(spec["model"], "rb").read(), opts, providers=providers); made = time.time() - began
    shape, top = ((1, 3, 640, 640), 1) if "detector" in spec["model"] else ((1, 3, 168, 168), 255)
    rng = np.random.default_rng(0)
    pictures = [(rng.random(shape) * top).astype(np.float32) for _ in range(4)] + [np.linspace(0, top, int(np.prod(shape)), dtype=np.float32).reshape(shape)]
    name = session.get_inputs()[0].name
    began = time.time(); got = [session.run(None, {name: p})[0] for p in pictures[:1]]; first = time.time() - began
    got = [session.run(None, {name: p})[0] for p in pictures]
    took = []
    for i in range(20):
        began = time.time(); session.run(None, {name: pictures[i % 5]}); took.append(time.time() - began)
    nodes = {}
    for e in json.load(open(session.end_profiling())):
        if e.get("cat") == "Node" and "provider" in e.get("args", {}): nodes.setdefault(e["args"]["provider"], set()).add(e["name"])
    print("RESULT " + json.dumps({"start s": round(made, 2), "first ms": round(first * 1000, 1), "ms": round(1000 * float(np.median(took)), 1), "nodes run by": {k: len(v) for k, v in nodes.items()},
                                  "input": session.get_inputs()[0].shape, "out": [np.asarray(g).astype(float).ravel()[:20000].tolist() for g in got]}))
    sys.exit()
results = []
def one(what, **spec):
    try: p = subprocess.run([sys.executable, __file__, "child", json.dumps(spec)], capture_output=True, text=True, timeout=240)
    except subprocess.TimeoutExpired: results.append({"what": what, "said": "hung"}); print(results[-1], flush=True); return None
    line = next((l for l in p.stdout.splitlines() if l.startswith("RESULT ")), None)
    row = {"what": what, "exit": p.returncode, **(json.loads(line[7:]) if line else {})}
    out = row.pop("out", None)
    row["log"] = sorted({re.sub(r"^.*?\] ?|\x1b\[[\d;]*m", "", l)[:330] for l in p.stderr.splitlines() if re.search(r"GetCapability|unbounded|not support|number of partitions", l)})[:8]
    if not line: row["said"] = [l[:1100] for l in p.stderr.splitlines()][-2:]
    return row, out
def done(pair, near=None):
    if not pair: return None
    row, out = pair
    if out and near: row["furthest from the processor"] = max(float(np.abs(np.array(a) - np.array(b)).max()) for a, b in zip(out, near))
    if out and "detector" not in row["what"]: row["outputs"] = [round(o[0], 4) for o in out]
    results.append(row); print(json.dumps(row), flush=True)
    return out
ML = {"ModelFormat": "MLProgram"}
near = done(one("detector, processor", model="/tmp/finder/phone_detector.onnx", on="cpu"))
done(one("detector, GPU as today", model="/tmp/finder/phone_detector.onnx", on="gpu", options=ML), near)
for kind, model in (("float16", "/tmp/check/a.onnx"), ("float32", "/tmp/check/a32.onnx")):
    for turn in (1, 2): near = done(one(f"check {kind}, processor, {turn}", model=model, on="cpu"))
    done(one(f"check {kind}, processor, one picture fixed", model=model, on="cpu", fixed=True), near)
    for how, options in (("as today", ML), ("static shapes only", {**ML, "RequireStaticInputShapes": "1"}), ("processor and GPU, no neural engine", {**ML, "MLComputeUnits": "CPUAndGPU"}),
                         ("CoreML on the processor", {**ML, "MLComputeUnits": "CPUOnly"}), ("the old model format", {"ModelFormat": "NeuralNetwork"})):
        for fixed in (False, True):
            done(one(f"check {kind}, GPU, {how}{', one picture fixed' if fixed else ''}", model=model, on="gpu", options=options, fixed=fixed), near)
    done(one(f"check {kind}, GPU, as today, one picture fixed, nothing allowed on the processor", model=model, on="gpu", options=ML, fixed=True, no_cpu=True), near)
open(sys.argv[1], "w").write(json.dumps(results, indent=1))
