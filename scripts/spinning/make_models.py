"""The public 1.0 models, and a stand-in for the phone check, which isn't public: the same network (DINOv2
ViT-S/14 at 168 pixels, half precision, exported the same way) with random weights. It always says "no
phone", so the worker stays at 2 looks a second while the check runs.   make_models.py V1.zip FOLDER"""
import hashlib, io, os, sys, zipfile
from pathlib import Path
if os.environ.get("GITHUB_ACTIONS") != "true":
    sys.exit("only on GitHub's machines")
os.environ["ORT_DISABLE_TELEMETRY"] = "1"
from collections import Counter
import numpy as np, onnx, onnxruntime as ort, torch
from onnxconverter_common import float16

data, out = Path(sys.argv[1]).read_bytes(), Path(sys.argv[2])
assert hashlib.sha256(data).hexdigest() == "652fc1d3cee13732c193b30e6586f0c5ca0988acdca33d3e9f9268be054edd16"
out.mkdir()
inside = "Supervisor.app/Contents/Resources/webcam/models/"
with zipfile.ZipFile(io.BytesIO(data)) as archive:
    (out / "detector.onnx").write_bytes(archive.read(inside + "yolo26s.onnx"))
    (out / "face.onnx").write_bytes(archive.read(inside + "face_detection_yunet_2023mar.onnx"))

torch.manual_seed(1)
SIZE = 168
net = torch.hub.load("dinov2", "dinov2_vits14", source="local", pretrained=False)
class Check(torch.nn.Module):
    def __init__(self):
        super().__init__()
        with torch.no_grad():
            places = net.interpolate_pos_encoding(torch.zeros(1, (SIZE // 14) ** 2 + 1, net.embed_dim), SIZE, SIZE)
        net.pos_embed = torch.nn.Parameter(places.clone())
        self.net, self.head = net, torch.nn.Linear(2 * net.embed_dim, 1)
        torch.nn.init.constant_(self.head.bias, -20)
        for name, weight in net.named_parameters():
            if "gamma" in name: torch.nn.init.constant_(weight, 0.1)
    def forward(self, crop):
        t = self.net.prepare_tokens_with_masks((crop - 116.0) / 58.0)
        for block in self.net.blocks: t = block(t)
        t = self.net.norm(t)
        return self.head(torch.cat([t[:, 0], t[:, 1:].mean(1)], 1)).squeeze(1)
torch.onnx.export(Check().eval(), torch.full((2, 3, SIZE, SIZE), 114.0), "check32.onnx", input_names=["crop"], output_names=["logit"],
                  dynamic_axes={"crop": {0: "N"}, "logit": {0: "N"}}, opset_version=17, dynamo=False)
model = float16.convert_float_to_float16(onnx.load("check32.onnx"), keep_io_types=True)
for node in model.graph.node:  # some versions of the converter leave the network's own casts at full precision; the real one has them halved
    if node.op_type == "Cast" and node.attribute[0].i == onnx.TensorProto.FLOAT and node.output[0] != "logit":
        node.attribute[0].i = onnx.TensorProto.FLOAT16
casts = Counter(onnx.TensorProto.DataType.Name(node.attribute[0].i) for node in model.graph.node if node.op_type == "Cast")
print("casts, stand-in:", dict(casts), "real: FLOAT16 25, INT64 24, FLOAT 1")
# The real one's nodes, counted type by type. Anything else would be another network to onnxruntime.
REAL = dict(Constant=280, Add=85, Unsqueeze=73, Mul=73, MatMul=72, Shape=51, Cast=50, Transpose=49, Gather=38, Div=37, Squeeze=37, Sqrt=36, Concat=28, Reshape=26, LayerNormalization=25,
            Slice=14, Split=12, Softmax=12, Erf=12, Sub=1, Conv=1, ConstantOfShape=1, Equal=1, Where=1, Expand=1, ReduceMean=1, Gemm=1)
found = Counter(node.op_type for node in model.graph.node)
print("nodes, stand-in and real:", sum(found.values()), sum(REAL.values()), "other counts:", {k: (found[k], REAL.get(k, 0)) for k in found.keys() | REAL.keys() if found[k] != REAL.get(k, 0)})
onnx.save(model, str(out / "check.onnx"))
# For the raw answers also everything the last layer says: one rounded number would hide small differences.
last = [node for node in model.graph.node if node.op_type == "LayerNormalization"][-1].output[0]
model.graph.output.append(onnx.helper.make_tensor_value_info(last, onnx.TensorProto.FLOAT16, None))
onnx.save(model, str(out / "check-raw.onnx"))
fed = {"crop": np.random.default_rng(0).integers(0, 256, (1, 3, SIZE, SIZE)).astype(np.float32)}
full, half = (ort.InferenceSession(path, providers=["CPUExecutionProvider"]).run(None, fed)[0] for path in ("check32.onnx", str(out / "check.onnx")))
print("the stand-in says", full, "in full and", half, "in half precision")
assert abs(full - half) < 0.2 and half < -10
for path in sorted(out.iterdir()):
    print(path.name, path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest()[:16])
