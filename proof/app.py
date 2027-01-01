"""The real app, webcam on, a session and then the preview, on a throwaway Mac: what its worker leaves and contacts.
app.py <mac-drive folder> <before.app> <quiet.app> <out>"""
import json, os, shutil, subprocess, sys, threading, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import drive, grant
import telemetry
from telemetry_names import CI
grant.refuse_unless_disposable()
out = Path(sys.argv[4]); out.mkdir(parents=True, exist_ok=True)

COUNT = """if (window.frames1 === undefined) { window.frames1 = []; await invoke('plugin:event|listen', { event: 'webcam-frame', target: { kind: 'Any' },
  handler: window.__TAURI_INTERNALS__.transformCallback((e) => window.frames1.push([e.payload.error ?? null, !!e.payload.jpeg, e.payload.detected])) }); } window.frames1 = [];"""


def workers():
    return {int(p) for p in subprocess.run(["pgrep", "-f", "run_tracker.py"], capture_output=True, text=True).stdout.split()}


def part(mac, name, start, stop, seconds):
    shutil.rmtree(telemetry.STORE, ignore_errors=True)
    result = {"name": name, "before": telemetry.on_disk(), "started": time.time()}
    pids, commands, done = set(), set(), threading.Event()
    def watch():
        while not done.is_set():
            for pid in workers():
                if pid not in pids:
                    commands.add(subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout.strip())
                pids.add(pid)
            time.sleep(0.3)
    watcher = threading.Thread(target=watch); watcher.start()
    mac.js(COUNT)
    start(); time.sleep(seconds)
    mac.step(name)
    frames = mac.js("return window.frames1")
    stop(); time.sleep(4); done.set(); watcher.join()
    result.update(ended=time.time(), pids=sorted(pids), commands=sorted(commands), left_running=sorted(workers()), frames=len(frames),
                  detections=sum(1 for f in frames if f[2] and not f[0]), pictures=sum(1 for f in frames if f[1]), errors=sorted({f[0] for f in frames if f[0]}), after=telemetry.on_disk())
    return result


builds = {"main a4a8e44": sys.argv[2], "webcam-quiet 08539b3": sys.argv[3]}
finish, results = telemetry.record(out), []
for turn in (1, 2):
    for build, app in (builds.items() if turn == 1 else reversed(builds.items())):
        mac = drive.Mac(app, out / f"{build.split()[0]}-{turn}")
        for permission in ("Accessibility", "Camera"):
            grant.grant(app, permission)
        kept = {name: os.environ.pop(name) for name in CI if name in os.environ}  # the app inherits what `open` is given
        mac.start(); os.environ.update(kept)
        mac.skip_first_run()
        mac.call("update_settings", update={"webcam_enabled": True})
        results.append(part(mac, f"{build}, a session, {turn}", lambda: mac.start_session(), mac.end_session, 90))
        results.append(part(mac, f"{build}, the preview, {turn}", lambda: mac.call("start_webcam_preview"), lambda: mac.call("stop_webcam_preview"), 60))
        mac.stop()
        (out / "app-results.json").write_text(json.dumps(results, indent=1))
telemetry.traffic(finish(), results)
(out / "app-results.json").write_text(json.dumps(results, indent=1))
for r in results:
    print(json.dumps({k: v for k, v in r.items() if k not in ("started", "ended")}, indent=1))
if not all(r["pids"] and r["after"] and r["packets"] for r in results if r["name"].startswith("main")):
    sys.exit("Without the change it should have shown up every time, so silence with it would prove nothing.")
