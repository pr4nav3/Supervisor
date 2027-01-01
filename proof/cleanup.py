"""What the release note tells people of 1.0 to do, tried on a throwaway Mac: 1.0's worker runs, its
three folders are deleted, the new build's webcam runs, and none of the three may come back.
cleanup.py <mac-drive folder> <1.0 root with a picture> <new.app> <out>"""
import json, os, shutil, signal, subprocess, sys, threading, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import drive, grant
import telemetry
from telemetry_names import CI
grant.refuse_unless_disposable()
v1, app, out = sys.argv[2], sys.argv[3], Path(sys.argv[4]); out.mkdir(parents=True, exist_ok=True)
LIBRARY = Path.home() / "Library"
THREE = [LIBRARY / "Application Support/Microsoft/DeveloperTools/.onnxruntime", LIBRARY / "Caches/supervisor-webcam-worker", LIBRARY / "HTTPStorages/supervisor-webcam-worker"]
COUNT = """if (window.frames1 === undefined) { window.frames1 = []; await invoke('plugin:event|listen', { event: 'webcam-frame', target: { kind: 'Any' },
  handler: window.__TAURI_INTERNALS__.transformCallback((e) => window.frames1.push([e.payload.error ?? null, !!e.payload.jpeg, e.payload.detected])) }); } window.frames1 = [];"""
def there():
    return [str(p.relative_to(LIBRARY)) for p in THREE if p.exists()]
def named_after_it():
    """Anything else in the Library that carries the worker's or onnxruntime's name."""
    found = []
    for folder, folders, names in os.walk(LIBRARY, onerror=lambda e: None):
        found += [str((Path(folder) / n).relative_to(LIBRARY)) for n in folders + names if "pyinstaller" not in folder and ("supervisor-webcam-worker" in n.lower() or "onnxruntime" in n.lower())]
    return sorted(found)
def inside():
    """What is in the folders, two levels of CoreML's own names kept and the rest counted."""
    found = {}
    for top in THREE:
        for path in top.rglob("*") if top.exists() else []:
            key = str(Path(*path.relative_to(LIBRARY).parts[:4])); found[key] = found.get(key, 0) + (path.stat().st_size if path.is_file() else 0)
    return found
def old(name):
    child = subprocess.Popen([f"{v1}/worker/supervisor-webcam-worker", "--models", f"{v1}/models", "--fps", "2", "--device", "cpu", "--camera", "0"],
                             cwd=v1, env=telemetry.environment({}), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    result = {"name": name, "before": there(), "started": time.time()}
    time.sleep(60)
    result.update(ended=time.time(), alive=child.poll() is None, pids=sorted(telemetry.family(child.pid)))
    os.killpg(child.pid, signal.SIGKILL); child.wait(); time.sleep(3)
    return {**result, "after": there(), "inside": inside(), "named": named_after_it()}
def delete():
    for folder in THREE:
        subprocess.run(["rm", "-rf", str(folder)], check=True)
    return there()
def new(mac, name, start, stop, seconds):
    result, pids, commands, done = {"name": name, "before": there(), "started": time.time()}, set(), set(), threading.Event()
    def watch():
        while not done.is_set():
            for pid in subprocess.run(["pgrep", "-f", "supervisor-webcam-worker"], capture_output=True, text=True).stdout.split():
                if pid not in pids:
                    commands.add(subprocess.run(["ps", "-o", "command=", "-p", pid], capture_output=True, text=True).stdout.strip())
                pids.add(pid)
            time.sleep(0.3)
    watcher = threading.Thread(target=watch); watcher.start()
    mac.js(COUNT); start(); time.sleep(seconds); mac.step(name)
    frames = mac.js("return window.frames1")
    stop(); time.sleep(5); done.set(); watcher.join()
    return {**result, "ended": time.time(), "pids": sorted(map(int, pids)), "commands": sorted(commands), "frames": len(frames), "pictures": sum(1 for f in frames if f[1]),
            "detections": sum(1 for f in frames if f[2] and not f[0]), "errors": sorted({f[0] for f in frames if f[0]}), "after": there(), "inside": inside(), "named": named_after_it()}
finish, results = telemetry.record(out), []
for turn in (1, 2):
    results.append(old(f"1.0's worker, {turn}"))  # the second time it is also the proof that they can come back
    left = delete()
    mac = drive.Mac(app, out / f"app-{turn}")
    for permission in ("Accessibility", "Camera"):
        grant.grant(app, permission)
    kept = {name: os.environ.pop(name) for name in CI if name in os.environ}  # the app inherits what `open` is given
    mac.start(); os.environ.update(kept)
    mac.skip_first_run()
    mac.call("update_settings", update={"webcam_enabled": True, "webcam_gpu": True})
    results.append({**new(mac, f"the new build's preview, {turn}", lambda: mac.call("start_webcam_preview"), lambda: mac.call("stop_webcam_preview"), 60), "left after deleting": left})
    results.append(new(mac, f"the new build, a session, {turn}", mac.start_session, mac.end_session, 60))
    mac.stop()
    results[-1]["after quitting"] = there()
telemetry.traffic(finish(), results)
(out / "cleanup.json").write_text(json.dumps(results, indent=1))
for r in results:
    print(json.dumps({k: v for k, v in r.items() if k not in ("started", "ended")}, indent=1))
old_runs, new_runs = [r for r in results if r["name"].startswith("1.0")], [r for r in results if r["name"].startswith("the new")]
if not all(len(r["after"]) == 3 for r in old_runs):
    sys.exit("1.0 did not leave all three, so nothing is proved by their staying away.")
bad = [r["name"] for r in new_runs if r["errors"] or not r["detections"] or r["packets"]
       or not any("/Resources/webcam/worker/supervisor-webcam-worker" in c for c in r["commands"])]
sys.exit(f"Not as the note will say: {bad}" if bad else 0)
