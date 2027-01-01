import json, sys
exact, pictures, python = sys.argv[1:4]
def worker(root, *more):
    return [f"{root}/worker/supervisor-webcam-worker", "--models", f"{root}/models", *more]
def app(root, device="cpu"):  # webcam.rs, a session with the default settings
    return worker(root, "--fps", "2", "--device", device, "--camera", "0")
contact = {"command": [python, "proof/contact.py"], "seconds": 30, "stop": "app"}
idle = {"command": ["/bin/sleep", "20"], "seconds": 30, "stop": "app"}
json.dump([
    {"name": "control that must show, 1", **contact},
    {"name": "nothing running", "home": "fresh", **idle},
    {"name": "1.0 as published, its own self-test", "home": "fresh", "command": worker(exact, "--self-test"), "cwd": exact, "seconds": 60, "stop": "app"},
    {"name": "1.0 as published, started as the app does, no camera here", "home": "fresh", "command": app(exact), "cwd": exact, "seconds": 60, "stop": "app"},
    {"name": "1.0 on pictures, fresh home", "home": "fresh", "command": app(pictures), "cwd": pictures, "seconds": 120, "stop": "app"},
    {"name": "1.0 on pictures, home used before", "command": app(pictures), "cwd": pictures, "seconds": 120, "stop": "clean"},
    {"name": "1.0 as a CI machine, fresh home", "home": "fresh", "env": {"CI": "true"}, "command": app(pictures), "cwd": pictures, "seconds": 60, "stop": "app"},
    {"name": "control that must show, 2", **contact},
], open("plan.json", "w"), indent=1)
