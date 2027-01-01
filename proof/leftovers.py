"""Everything new in the home and temporary folders around runs of the published 1.0, on a throwaway Mac. leftovers.py <1.0 root with pictures> <out>"""
import json, os, signal, subprocess, sys, time
from pathlib import Path
import telemetry
HOME, root, out = Path.home(), sys.argv[1], Path(sys.argv[2]); out.mkdir(exist_ok=True)
TEMP = Path(os.environ["TMPDIR"]).resolve().parent
def files():
    found = {}
    for top in (HOME, TEMP):
        for folder, folders, names in os.walk(top, onerror=lambda e: None):
            folders[:] = [f for f in folders if f not in ("actions-runner", "work", "hostedtoolcache", "runners")]
            for name in names + folders:
                path = Path(folder) / name
                try: found[str(path)] = path.lstat().st_mtime_ns
                except OSError: pass
    return found
def around(name, command, seconds, env):
    before = files()
    child = subprocess.Popen(command, cwd=root, env=telemetry.environment(env), stdout=subprocess.DEVNULL, start_new_session=True)
    time.sleep(seconds)
    if child.poll() is None: os.killpg(child.pid, signal.SIGKILL)
    child.wait(); time.sleep(3)
    after = files()
    result = {"run": name, "new": sorted(set(after) - set(before)), "changed": sorted(p for p in after if p in before and after[p] != before[p])}
    print(json.dumps(result, indent=1)); return result
worker = [f"{root}/worker/supervisor-webcam-worker", "--models", f"{root}/models", "--fps", "2", "--device", "cpu", "--camera", "0"]
results = []
for turn in (1, 2):
    results += [around(f"nothing of ours, {turn}", ["/bin/sleep", "60"], 60, {}),
                around(f"1.0 with the variable, {turn}", worker, 60, {"ORT_DISABLE_TELEMETRY": "1"}),
                around(f"1.0 without it, {turn}", worker, 60, {})]
(out / "leftovers.json").write_text(json.dumps(results, indent=1))
