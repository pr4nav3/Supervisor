"""Test only: GPU mode on, and a phone check that doesn't start in it. What a person sees and gets, with workers
that can't start, start slowly or never finish loading. fallback.py <mac-drive folder> <out> [split]"""
import json, os, subprocess, sys, threading, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import drive, grant
from telemetry_names import CI
grant.refuse_unless_disposable()
out = Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)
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
    for at in [t for t in (3, 10, 20, 32, 45, 75, 120, 299, 310) if t < seconds] + [seconds]:
        time.sleep(max(0, began + at - time.time())); mac.step(f"{name}, after {at} s")
        session = mac.session()
        shown.append([at, mac.text(".webcam-stage"), mac.text(".notice-access"), session and session["metrics"]["focused_seconds"]])
    frames, said = mac.js("return window.frames1"), mac.js("return window.said1")
    stop(); time.sleep(4); done.set(); watcher.join()
    return {"name": name, "workers started": runs, "readings": len(frames), "detections": sum(1 for f in frames if f[2] and not f[1]),
            "first detection s": next((round(f[0] / 1000 - began, 1) for f in frames if f[2] and not f[1]), None), "errors": sorted({f[1] for f in frames if f[1]}), "the page said": said, "after s, the stage, a notice, focused seconds": shown}
CACHE = Path.home() / "Library/Caches/supervisor-webcam-worker"
results = []
SESSION, PAGE = "a session", "the webcam page"
# The app, its worker, and what is watched for how long. `old` is main, `new` has the longer limit; `slow` needs
# 70 s for its models in GPU mode, `stuck` never has them.
PLAN = [("old", "before", [(SESSION, 75), (PAGE, 60)]), ("old", "worded", [(SESSION, 75), (PAGE, 60)]), ("old", "slow", [(SESSION, 150)]),
        ("new", "tip", [(SESSION, 75), (SESSION, 45), (PAGE, 45)]), ("new", "slow", [(SESSION, 120), (PAGE, 100)]), ("new", "stuck", [(SESSION, 345), (PAGE, 345)])]
# `broken`: the detector itself is refused by CoreML.
SPLIT = [("new", "split", [(SESSION, 45), (PAGE, 45), (SESSION, 30)]), ("new", "broken", [(SESSION, 75), (PAGE, 60)])]
# A GPU start that never ends: 60 s, then the processor. The app before that repair starts on the GPU again.
HUNG = [("new", "stuck", [(SESSION, 120), (PAGE, 100)]), ("old", "stuck", [(SESSION, 150)])]
for version, worker, watching in {"split": SPLIT, "hung": HUNG}.get("".join(sys.argv[3:]), PLAN):
    which, app = f"{version} app, {worker}", f"/tmp/{version}/Supervisor.app"
    subprocess.run(["rsync", "-a", "--delete", f"/tmp/w-{version}-{worker}/", f"{app}/Contents/Resources/webcam/"], check=True)
    subprocess.run(["sh", f"{sys.argv[1]}/sign.sh", app, os.environ["RIGHTS"]], check=True)
    mac = drive.Mac(app, out / f"{version}-{worker}")
    for permission in ("Accessibility", "Camera"): grant.grant(app, permission)
    subprocess.run(["rm", "-rf", str(CACHE)])
    for turn, (what, seconds) in enumerate(watching, 1):
        kept = {name: os.environ.pop(name) for name in CI if name in os.environ}  # the app inherits what `open` is given
        mac.start(); os.environ.update(kept); mac.skip_first_run()
        mac.call("update_settings", update={"webcam_enabled": True, "webcam_gpu": True})
        start, stop = mac.start_session, mac.end_session
        if what == PAGE:
            mac.js("""document.querySelector('[data-tab="settings"]').click()"""); time.sleep(1)
            # The page starts its preview by itself, as for a person.
            start, stop = (lambda: mac.press("open-webcam-settings")), (lambda: mac.js("""document.querySelector('[data-tab="session"]').click()"""))
        try: results.append(watched(mac, f"{which}: {what}, {turn}", start, stop, seconds))
        except Exception as error: results.append({"name": f"{which}: {what}, {turn}", "not seen": repr(error)[:600]})
        print(json.dumps(results[-1]), flush=True); (out / "fallback.json").write_text(json.dumps(results, indent=1))
        mac.stop()
