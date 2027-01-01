# Testing only: the two small programs, the model, and the DirectML.dll that goes into the app.
[ "$GITHUB_ACTIONS" = true ] || exit 1
set -euo pipefail
W=$PWD/dml-work; mkdir -p "$W/ort"
python -m pip install -q onnxruntime-directml==1.24.4 onnx==1.22.0 pefile==2024.8.26
SITE=$(cygpath -u "$(python -c 'import onnxruntime, os; print(os.path.dirname(onnxruntime.__file__))')")
ls -la "$SITE/capi" | grep -iE 'dll|pyd'
curl -fsSL -o setup.exe https://github.com/pr4nav3/Supervisor/releases/download/v1.0/Supervisor-windows-x64-setup.exe
echo "238907ec079036e376c29e96d3477f5504f7620dea9af05635c5a4d46d46fb29 *setup.exe" | sha256sum -c
7z x -y -ounpacked setup.exe > /dev/null
sha256sum "$(find unpacked -iname DirectML.dll)" "$SITE/capi/DirectML.dll"
curl -fsSL -o ort.zip https://api.nuget.org/v3-flatcontainer/microsoft.ml.onnxruntime.directml/1.24.4/microsoft.ml.onnxruntime.directml.1.24.4.nupkg
7z x -y -o"$W/ort" ort.zip > /dev/null
cp "$SITE/capi/DirectML.dll" "$W/ort/runtimes/win-x64/native/onnxruntime.dll" "$W/"
python - "$W/model.onnx" <<'PY'
import sys, numpy as np, onnx
from onnx import helper as h, numpy_helper as n, TensorProto as T
rng = np.random.default_rng(1)
weights = [n.from_array(rng.normal(size=s).astype(np.float32), k) for k, s in (("w1", (16, 3, 3, 3)), ("w2", (32, 16, 3, 3)))]
nodes = [h.make_node("Conv", ["x", "w1"], ["a"], pads=[1] * 4), h.make_node("Relu", ["a"], ["b"]), h.make_node("Conv", ["b", "w2"], ["c"], pads=[1] * 4, strides=[2, 2]),
         h.make_node("Sigmoid", ["c"], ["d"]), h.make_node("GlobalAveragePool", ["d"], ["y"])]
graph = h.make_graph(nodes, "small", [h.make_tensor_value_info("x", T.FLOAT, [1, 3, 64, 64])], [h.make_tensor_value_info("y", T.FLOAT, [1, 32, 1, 1])], weights)
onnx.save(h.make_model(graph, opset_imports=[h.make_opsetid("", 17)], ir_version=9), sys.argv[1])
PY
VS=$("/c/Program Files (x86)/Microsoft Visual Studio/Installer/vswhere.exe" -latest -property installationPath)
cat > build.cmd <<CMD
call "$VS\\VC\\Auxiliary\\Build\\vcvars64.bat" || exit /b 1
cd /d "$(cygpath -w "$W")" || exit /b 1
cl /nologo /std:c++17 /EHsc /O2 /Fe:plain.exe ..\\scripts\\directml\\dml.cpp d3d12.lib dxgi.lib dxguid.lib ws2_32.lib || exit /b 1
cl /nologo /std:c++17 /EHsc /O2 /DMODEL /Iort\\build\\native\\include /Fe:model.exe ..\\scripts\\directml\\dml.cpp d3d12.lib dxgi.lib dxguid.lib DirectML.lib ort\\runtimes\\win-x64\\native\\onnxruntime.lib || exit /b 1
CMD
cmd //c build.cmd
# Our own onnxruntime, asked the ordinary way: does it take the software adapter?
python - "$W/model.onnx" <<'PY' || true
import sys, onnxruntime as ort
for device in range(3):
    try:
        s = ort.InferenceSession(sys.argv[1], providers=[("DmlExecutionProvider", {"device_id": device})]); print("python, adapter", device, s.get_providers())
    except Exception as error: print("python, adapter", device, "refused:", str(error)[:200])
PY
