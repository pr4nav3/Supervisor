"""Today's worker, without the fix, on an Intel Mac (onnxruntime 1.23.2)."""
import json, sys
def worker(home, stop):
    root = "/tmp/before"
    return {"name": f"today's worker on Intel, {home} home, {'stopped as the app does' if stop == 'app' else 'clean stop'}", "home": home, "stop": stop, "seconds": 180,
            "cwd": root, "command": [f"{root}/worker/supervisor-webcam-worker", "--models", f"{root}/models", "--fps", "2", "--device", "cpu", "--camera", "0"]}
control = lambda n: {"name": f"control that must show, {n}", "command": [sys.argv[1], "proof/contact.py"], "seconds": 30, "stop": "app"}
json.dump([control(1), worker("fresh", "app"), worker("fresh", "clean"), control(2)], open("plan.json", "w"), indent=1)
