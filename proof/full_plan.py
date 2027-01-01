"""1.0, today's worker as it is, with only the call, and with the whole change; mixed order, other way round on the second Mac."""
import json, sys
python, turned = sys.argv[1], sys.argv[2] == "turned"
def worker(build, home, stop, device="cpu"):
    root = f"/tmp/{build}"
    return {"name": f"{build}, {home} home, {'stopped as the app does' if stop == 'app' else 'clean stop'}, {device}", "build": build, "home": home, "stop": stop, "seconds": 180,
            "cwd": root, "command": [f"{root}/worker/supervisor-webcam-worker", "--models", f"{root}/models", "--fps", "2", "--device", device, "--camera", "0"]}
def control(n):
    return {"name": f"control that must show, {n}", "command": [python, "proof/contact.py"], "seconds": 30, "stop": "app"}
runs = [worker(*w) for w in [
    ("v1", "fresh", "app"), ("after", "fresh", "app"), ("before", "fresh", "clean"), ("call", "fresh", "app"),
    ("after", "used", "clean"), ("v1", "used", "clean"), ("before", "used", "app"), ("after", "fresh", "clean"),
    ("v1", "fresh", "clean"), ("before", "fresh", "app"), ("after", "used", "app"), ("call", "used", "clean"),
    ("before", "fresh", "app", "gpu"), ("after", "fresh", "app", "gpu"), ("v1", "used", "app"),
]]
if turned:
    runs.reverse()
seed = {**worker("v1", "fresh", "app"), "name": "one run of 1.0 whose folder every used home starts from", "seconds": 40, "keep": True}
json.dump([control(1), seed, *runs[:8], control(2), *runs[8:], control(3)], open("plan.json", "w"), indent=1)
