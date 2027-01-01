"""Does each start of the worker in GPU mode leave more on the disk? gpu_disk.py <root with a picture> <out.json>"""
import json, os, signal, subprocess, sys, time
from pathlib import Path
import telemetry
root, LIBRARY, TEMP = sys.argv[1], Path.home() / "Library", Path(os.environ["TMPDIR"]).resolve()
CACHE = LIBRARY / "Caches/supervisor-webcam-worker"
def size(top):
    return sum(p.lstat().st_size for p in top.rglob("*") if p.is_file() and not p.is_symlink()) if top.exists() else 0
def temp():
    return {p.name for p in TEMP.iterdir()}
results, first = [], temp()
for device, stop in [("gpu", "killed as the app does")] * 5 + [("gpu", "ended normally")] * 2 + [("cpu", "killed as the app does")] * 2:
    child = subprocess.Popen([f"{root}/worker/supervisor-webcam-worker", "--models", f"{root}/models", "--fps", "2", "--device", device, "--camera", "0"],
                             cwd=root, env={**telemetry.environment({}), "ORT_DISABLE_TELEMETRY": "1"}, stdout=subprocess.PIPE, text=True, start_new_session=True)
    began, lines = time.time(), 0
    while time.time() < began + 20 and child.stdout.readline():
        lines += 1
    os.killpg(child.pid, signal.SIGKILL) if stop.startswith("killed") else child.terminate()
    child.wait(); time.sleep(2)
    new = temp() - first
    results.append({"device": device, "stop": stop, "lines": lines, "the cache in MB": round(size(CACHE) / 1e6, 1),
                    "its folders": len(list((CACHE / "com.apple.e5rt.e5bundlecache").glob("*/*"))),
                    "new in the temporary folder": len(new), "their MB": round(sum(size(TEMP / n) for n in new) / 1e6, 1), "names": sorted(new)[:6]})
    print(json.dumps(results[-1]), flush=True)
Path(sys.argv[2]).write_text(json.dumps(results, indent=1))
