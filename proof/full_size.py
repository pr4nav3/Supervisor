"""Test only: a phone check of the real one's shape and size with random weights, and the same graph with others.
full_size.py <dinov2 checkout> <out folder>"""
import os
if os.environ.get("GITHUB_ACTIONS") != "true": raise SystemExit("only on GitHub's machines")
import sys
from pathlib import Path
import numpy as np, onnx, torch
from onnx import numpy_helper
from onnxruntime.transformers import float16
SIZE = 168
torch.manual_seed(1)
net = torch.hub.load(sys.argv[1], "dinov2_vits14", source="local", pretrained=False)
class Check(torch.nn.Module):
    def __init__(self):
        super().__init__()
        with torch.no_grad():
            pe = net.interpolate_pos_encoding(torch.zeros(1, (SIZE // 14) ** 2 + 1, net.embed_dim), SIZE, SIZE)
        net.pos_embed = torch.nn.Parameter(pe.clone())
        self.net, self.head = net, torch.nn.Linear(2 * net.embed_dim, 1)
        # Random blocks scaled by almost nothing would hide the weights.
        for name, p in net.named_parameters():
            if "gamma" in name: torch.nn.init.normal_(p, 0.1, 0.02)
    def forward(self, crop):
        t = self.net.prepare_tokens_with_masks((crop - 116.0) / 58.0)
        for b in self.net.blocks: t = b(t)
        t = self.net.norm(t)
        return self.head(torch.cat([t[:, 0], t[:, 1:].mean(1)], 1)).squeeze(1)
out = Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)
torch.onnx.export(Check().eval(), torch.full((2, 3, SIZE, SIZE), 114.0), "/tmp/full.onnx", input_names=["crop"], output_names=["logit"],
                  dynamic_axes={"crop": {0: "N"}, "logit": {0: "N"}}, opset_version=17, dynamo=False)
model = float16.convert_float_to_float16(onnx.load("/tmp/full.onnx"), keep_io_types=True)
onnx.save(model, out / "a.onnx")
onnx.save(onnx.load("/tmp/full.onnx"), out / "a32.onnx")
import collections; print(sorted(collections.Counter(n.op_type for n in model.graph.node).items()))
rng = np.random.default_rng(2)
for w in model.graph.initializer:
    a = numpy_helper.to_array(w)
    if a.ndim == 2 and a.size > 100_000:
        w.CopyFrom(numpy_helper.from_array((a * rng.uniform(0.5, 1.5, a.shape)).astype(a.dtype), w.name))
onnx.save(model, out / "b.onnx")
print({p.name: p.stat().st_size for p in out.iterdir()})
