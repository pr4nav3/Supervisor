"""The trained models are not public. Detector: the public one inside 1.0. Phone check: a tiny model of the same shape."""
import os
if os.environ.get("GITHUB_ACTIONS") != "true": raise SystemExit("only on GitHub's machines")
import hashlib, re, shutil, sys
from pathlib import Path
import onnx
from onnx import TensorProto as T, helper as h
models = Path("webcam_worker/models"); models.mkdir(exist_ok=True)
v1 = Path(sys.argv[1])
shutil.copy2(v1 / "yolo26s.onnx", models / "phone_detector.onnx")
shutil.copy2(v1 / "face_detection_yunet_2023mar.onnx", models)
graph = h.make_graph([h.make_node("ReduceMean", ["crop"], ["logit"], axes=[1, 2, 3], keepdims=0)], "stand-in",
                     [h.make_tensor_value_info("crop", T.FLOAT, ["N", 3, 168, 168])], [h.make_tensor_value_info("logit", T.FLOAT, ["N"])])
onnx.save(h.make_model(graph, opset_imports=[h.make_opsetid("", 17)], ir_version=8), models / "phone_check.onnx")
pins = Path("webcam_worker/download_models.py"); text = pins.read_text(encoding="utf-8")
for name, old in (("phone_detector.onnx", "129b3232a88c34b2eac04a6ca6bf82f7496759fee859faa14764de37eb4f2d79"),
                  ("phone_check.onnx", "43c85dcda1542dace8f5e7d1fa1b1bec0e3be7365690b153153641048e482e51")):
    assert old in text
    text = text.replace(old, hashlib.sha256((models / name).read_bytes()).hexdigest())
pins.write_text(text, encoding="utf-8")
