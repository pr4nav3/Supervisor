"""Test only: GPU mode on, and a phone check that doesn't start in it. What a person sees and gets, with the worker
as it was and as repaired. fallback.py <mac-drive folder> <app> <worker as it was> <worded> <cured> <out>"""
import json, os, subprocess, sys, threading, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import drive, grant
from telemetry_names import CI
grant.refuse_unless_disposable()
app, out = sys.argv[2], Path(sys.argv[6]); out.mkdir(parents=True, exist_ok=True)
COUNT = """if (window.frames1 === undefined) { window.frames1 = []; await invoke('plugin:event|listen', { event: 'webcam-frame', target: { kind: 'Any' },
  handler: window.__TAURI_INTERNALS__.transformCallback((e) => window.frames1.push([Date.now(), e.payload.error ?? null, !!e.payload.detected, e.payload.device ?? null])) }); } window.frames1 = [];
  if (!window.said1) { window.said1 = []; new MutationObserver(() => { const words = /[^.\\n]*GPU couldn.t run[^.]*\\.|[^.\\n]*[Cc]amera[^.]*(could not|stopped)[^.]*\\./.exec(document.body.innerText)?.[0];
    if (words && !window.said1.includes(words)) window.said1.push(words); }).observe(document.body, { childList: true, subtree: true, characterData: true }); } window.said1.length = 0;"""
def watched(mac, name, start, stop, seconds):
    runs, done = [], threading.Event()
    def watch():
        known = set()
        while not done.is_set():
            for pid in subprocess.run(["pgrep", "-f", "Resources/webcam/worker/supervisor-webcam-worker"], capture_output=True, text=True).stdout.split():
                if pid not in known:
                    known.add(pid); words = subprocess.run(["ps", "-o", "command=", "-p", pid], capture_output=True, text=True).stdout.split()
                    runs.append([round(time.time() - began, 1), words[words.index("--device") + 1] if "--device" in words else "?"])
            time.sleep(0.2)
    mac.js(COUNT); began = time.time(); watcher = threading.Thread(target=watch); watcher.start()
    start(); shown = []
    for at in (3, 10, 20, 32, 45, seconds):
        time.sleep(max(0, began + at - time.time())); mac.step(f"{name}, after {at} s")
        session = mac.session()
        shown.append([at, mac.text(".webcam-stage"), mac.text(".notice-access"), session and session["metrics"]["focused_seconds"]])
    frames, said = mac.js("return window.frames1"), mac.js("return window.said1")
    stop(); time.sleep(4); done.set(); watcher.join()
    return {"name": name, "workers started": runs, "readings": len(frames), "detections": sum(1 for f in frames if f[2] and not f[1]),
            "first detection s": next((round(f[0] / 1000 - began, 1) for f in frames if f[2] and not f[1]), None), "errors": sorted({f[1] for f in frames if f[1]}), "the page said": said, "after s, the stage, a notice, focused seconds": shown}
CACHE = Path.home() / "Library/Caches/supervisor-webcam-worker"
results = []
for which, worker, turns in (("as it was", sys.argv[3], 1), ("worded", sys.argv[4], 1), ("cured", sys.argv[5], 2)):
    subprocess.run(["rsync", "-a", "--delete", f"{worker}/", f"{app}/Contents/Resources/webcam/"], check=True)
    subprocess.run(["sh", f"{sys.argv[1]}/sign.sh", app, os.environ["RIGHTS"]], check=True)
    mac = drive.Mac(app, out / which.replace(" ", "-"))
    for permission in ("Accessibility", "Camera"): grant.grant(app, permission)
    def begin():
        kept = {name: os.environ.pop(name) for name in CI if name in os.environ}  # the app inherits what `open` is given
        mac.start(); os.environ.update(kept); mac.skip_first_run()
        mac.call("update_settings", update={"webcam_enabled": True, "webcam_gpu": True})
    for turn in range(1, turns + 1):
        if turn == 1: subprocess.run(["rm", "-rf", str(CACHE)])
        begin()
        results.append(watched(mac, f"{which}: a session, {turn}", mac.start_session, mac.end_session, 75)); print(json.dumps(results[-1]), flush=True)
        mac.stop()
        if turn == 1: subprocess.run(["rm", "-rf", str(CACHE)])
        begin()
        mac.js("""document.querySelector('[data-tab="settings"]').click()"""); time.sleep(1)
        # The page starts its preview by itself, as for a person.
        results.append(watched(mac, f"{which}: the webcam page, {turn}", lambda: mac.press("open-webcam-settings"),
                               lambda: mac.js("""document.querySelector('[data-tab="session"]').click()"""), 60)); print(json.dumps(results[-1]), flush=True)
        mac.stop()
(out / "fallback.json").write_text(json.dumps(results, indent=1))
