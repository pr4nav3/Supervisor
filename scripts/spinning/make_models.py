"""The public 1.0 models, and a stand-in for the phone check, which isn't public: the same network (DINOv2
ViT-S/14 at 168 pixels, half precision, exported the same way) with random weights. It always says "no
phone", so the worker stays at 2 looks a second while the check runs.   make_models.py V1.zip FOLDER"""
import hashlib, io, os, sys, zipfile
from pathlib import Path
if os.environ.get("GITHUB_ACTIONS") != "true":
    sys.exit("only on GitHub's machines")
os.environ["ORT_DISABLE_TELEMETRY"] = "1"
import numpy as np, onnx, onnxruntime as ort, torch
from onnxconverter_common import float16

data, out = Path(sys.argv[1]).read_bytes(), Path(sys.argv[2])
assert hashlib.sha256(data).hexdigest() == "652fc1d3cee13732c193b30e6586f0c5ca0988acdca33d3e9f9268be054edd16"
out.mkdir()
inside = "Supervisor.app/Contents/Resources/webcam/models/"
with zipfile.ZipFile(io.BytesIO(data)) as archive:
    (out / "detector.onnx").write_bytes(archive.read(inside + "yolo26s.onnx"))
    (out / "face.onnx").write_bytes(archive.read(inside + "face_detection_yunet_2023mar.onnx"))

torch.manual_seed(0)
SIZE = 168
class Check(torch.nn.Module):
    def __init__(self):
        super().__init__()
        net = torch.hub.load("facebookresearch/dinov2", "dinov2_vits14", pretrained=False, trust_repo=True)
        with torch.no_grad():
            places = net.interpolate_pos_encoding(torch.zeros(1, (SIZE // 14) ** 2 + 1, net.embed_dim), SIZE, SIZE)
        net.pos_embed = torch.nn.Parameter(places.clone())
        self.net, self.head = net, torch.nn.Linear(2 * net.embed_dim, 1)
        torch.nn.init.constant_(self.head.bias, -20)
    def forward(self, crop):
        t = self.net.prepare_tokens_with_masks((crop - 116) / 58)
        for block in self.net.blocks:
            t = block(t)
        t = self.net.norm(t)
        features = torch.cat([t[:, 0], t[:, 1:].mean(1)], 1)
        return self.head(features).squeeze(1), features
torch.onnx.export(Check().eval(), torch.full((2, 3, SIZE, SIZE), 114.0), "check32.onnx", input_names=["crop"], output_names=["logit", "features"],
                  dynamic_axes={"crop": {0: "N"}, "logit": {0: "N"}, "features": {0: "N"}}, opset_version=17, dynamo=False)
whole = onnx.load("check32.onnx")
casts = {node.name for node in whole.graph.node if node.op_type == "Cast" and node.attribute[0].i == onnx.TensorProto.FLOAT}
half = float16.convert_float_to_float16(whole, keep_io_types=True)
for node in half.graph.node:  # the converter leaves the network's own casts at full precision, and then nothing fits
    if node.name in casts:
        node.attribute[0].i = onnx.TensorProto.FLOAT16
onnx.save(half, str(out / "check.onnx"))
fed = {"crop": np.random.default_rng(0).integers(0, 256, (1, 3, SIZE, SIZE)).astype(np.float32)}
a, b = (ort.InferenceSession(path, providers=["CPUExecutionProvider"]).run(None, fed) for path in ("check32.onnx", str(out / "check.onnx")))
print("the stand-in says", a[0], "in full and", b[0], "in half precision; largest difference in its", a[1].size, "features", np.abs(a[1] - b[1]).max())
assert np.abs(a[1] - b[1]).max() < 0.1 and b[0] < -10
for path in sorted(out.iterdir()):
    print(path.name, path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest()[:16])
