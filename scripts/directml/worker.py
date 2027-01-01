"""Testing only. onnxruntime as the webcam worker loads it, on the processor.  worker.py <seconds> <model.onnx> <quiet|loud>"""
import os, sys, time
if os.environ.get("GITHUB_ACTIONS") != "true":
    sys.exit("Only on GitHub's machines.")
if sys.argv[3] == "quiet":
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
import onnxruntime as ort
if sys.argv[3] == "quiet":
    ort.disable_telemetry_events()
import numpy as np
session, end, runs = ort.InferenceSession(sys.argv[2], providers=["CPUExecutionProvider"]), time.time() + int(sys.argv[1]), 0
while time.time() < end:
    session.run(None, {"x": np.full((1, 3, 64, 64), 0.5, np.float32)}); runs += 1; time.sleep(0.2)
print("runs on the processor:", runs, session.get_providers())
