"""Events 1.0 left unsent: do they go out once the variable is set? The same waiting events, with it and without."""
import json, sys
python, exact, pictures = sys.argv[1], "/tmp/v1-zip/Supervisor.app/Contents/Resources/webcam", "/tmp/v1"
def app(root): return [f"{root}/worker/supervisor-webcam-worker", "--models", f"{root}/models", "--fps", "2", "--device", "cpu", "--camera", "0"]
control = lambda n: {"name": f"control that must show, {n}", "command": [python, "proof/contact.py"], "seconds": 30, "stop": "app"}
QUIET = {"ORT_DISABLE_TELEMETRY": "1"}
def used(name, env, stop): return {"name": name, "home": "used", "env": env, "command": app(pictures), "cwd": pictures, "seconds": 120, "stop": stop}
json.dump([control(1),
    {"name": "1.0 as published, no camera: leaves events waiting", "home": "fresh", "keep": True, "command": app(exact), "cwd": exact, "seconds": 60, "stop": "app"},
    used("waiting events, WITH the variable, 1", QUIET, "app"), used("waiting events, without it, 1", {}, "app"),
    used("waiting events, without it, 2", {}, "clean"), used("waiting events, WITH the variable, 2", QUIET, "clean"), control(2)], open("plan.json", "w"), indent=1)
