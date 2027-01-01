"""The published 1.0 worker with the variable already in its environment, and without it, by turns."""
import json, sys
python = sys.argv[1]
QUIET = {"ORT_DISABLE_TELEMETRY": "1"}
def step(build, name, more, home, stop, seconds, quiet):
    root = {"exact": "/tmp/v1-zip/Supervisor.app/Contents/Resources/webcam", "pictures": "/tmp/v1"}[build]
    return {"name": f"1.0 {name}, {home} home, {'WITH the variable' if quiet else 'without it'}, {'stopped as the app does' if stop == 'app' else 'clean stop'}",
            "home": home, "stop": stop, "seconds": seconds, "cwd": root, "env": QUIET if quiet else {},
            "command": [f"{root}/worker/supervisor-webcam-worker", "--models", f"{root}/models", *more]}
app = ["--fps", "2", "--device", "cpu", "--camera", "0"]
control = lambda n: {"name": f"control that must show, {n}", "command": [python, "proof/contact.py"], "seconds": 30, "stop": "app"}
json.dump([
    control(1),
    {**step("pictures", "on pictures", app, "fresh", "app", 40, False), "name": "one run of 1.0 whose folder every used home starts from", "keep": True},
    step("exact", "exactly as published, self-test", ["--self-test"], "fresh", "app", 60, True),
    step("exact", "exactly as published, no camera", app, "fresh", "app", 60, True),
    step("exact", "exactly as published, no camera", app, "fresh", "app", 60, False),
    step("pictures", "on pictures", app, "fresh", "app", 180, True),
    step("pictures", "on pictures", app, "fresh", "app", 180, False),
    step("pictures", "on pictures", app, "used", "clean", 180, True),
    step("pictures", "on pictures", app, "used", "clean", 180, False),
    step("pictures", "on pictures", app, "fresh", "clean", 180, True),
    step("exact", "exactly as published, no camera", app, "used", "app", 60, True),
    control(2),
], open("plan.json", "w"), indent=1)
