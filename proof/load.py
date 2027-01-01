"""Test only. What the worker costs once it runs: its share of the processor, the looks it reaches and the time of each,
calm and while the detector keeps seeing one or two likely phones. load.py <out.json> name=root ..."""
import json, os, signal, statistics, subprocess, sys, time
from pathlib import Path
import telemetry
roots = dict(one.split("=", 1) for one in sys.argv[2:])
PLAN = [(name, device, boxes) for name in roots for device in ("cpu", "gpu") for boxes in (0, 1, 2)
        if not (name == "1.0" and boxes == 1) and not (name == "all on CoreML" and device == "cpu")]
def spent():
    """Seconds of processor time so far, by process."""
    table = {}
    for line in subprocess.run(["ps", "-A", "-o", "pid=,time=,comm="], capture_output=True, text=True).stdout.splitlines():
        pid, used, name = line.split(None, 2); seconds = 0.0
        for part in used.split(":"): seconds = 60 * seconds + float(part)
        table[int(pid)] = (seconds, name.rsplit("/", 1)[-1])
    return table
results = []
for name, device, boxes in PLAN + PLAN[::-1]:
    root, out = roots[name], Path("/tmp/load.json"); out.unlink(missing_ok=True)
    child = subprocess.Popen([f"{root}/worker/supervisor-webcam-worker", "--models", f"{root}/models", "--fps", "2", "--device", device, "--camera", "0"], cwd=root, start_new_session=True,
                             env={**telemetry.environment({}), "ORT_DISABLE_TELEMETRY": "1", "LOAD_OUT": str(out), "LOAD_BOXES": str(boxes)}, stdout=open("/tmp/load.txt", "w"))
    began, lines = time.time(), lambda: sum(line.startswith("{") for line in open("/tmp/load.txt"))
    while not lines() and child.poll() is None and time.time() < began + 150: time.sleep(0.05)
    first = round(time.time() - began, 1); time.sleep(8)
    at, before, looks = time.time(), spent(), lines(); time.sleep(30)
    after, looks, seconds = spent(), lines() - looks, time.time() - at
    if child.poll() is not None: results.append({"worker": name, "device": device, "ended by itself": Path("/tmp/load.txt").read_text()[-300:]}); print(json.dumps(results[-1]), flush=True); continue
    os.killpg(child.pid, signal.SIGKILL); child.wait()
    times = json.loads(out.read_text()); share = lambda pid: round(100 * (after[pid][0] - before.get(pid, (0,))[0]) / seconds)
    others = sorted(((share(pid), after[pid][1]) for pid in after if pid != child.pid), reverse=True)
    results.append({"worker": name, "device": device, "likely phones": boxes, "first line s": first, "the worker's % of one core": share(child.pid), "looks a second": round(looks / seconds, 2),
                    "detector ms": round(statistics.median(times["detector"])), "check ms": round(statistics.median(times["check"])) if times["check"] else None, "everything else %": sum(o[0] for o in others), "most of it": others[:3]})
    print(json.dumps(results[-1]), flush=True); Path(sys.argv[1]).write_text(json.dumps(results, indent=1)); time.sleep(3)
