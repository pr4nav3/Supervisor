#!/bin/bash
# The webcam group's 2420fbf (changed/) against main's 576e224 (plain/), in processor mode. Testing only.
#   run.sh prepare | measure
[ "$GITHUB_ACTIONS" = true ] || exit 1
set -euo pipefail
export PYTHONUNBUFFERED=1
S=scripts/spinning
if [ "$1" = measure ]; then exec env/bin/python $S/measure.py all; fi
if [ "$RUNNER_OS" = macOS ]; then sw_vers; sysctl -n machdep.cpu.brand_string hw.ncpu hw.memsize; echo "a virtual Mac: $(sysctl -n kern.hv_vmm_present)"; else uname -m; nproc; fi
curl -fsSL -o v1.zip https://github.com/pr4nav3/Supervisor/releases/download/v1.0/Supervisor-macos-aarch64.zip
python -m venv make; make/bin/python -m pip install -q torch==2.6.0 torchvision==0.21.0 onnx==1.22.0 onnxconverter-common numpy onnxruntime==1.29.0
git clone -q https://github.com/facebookresearch/dinov2 && git -C dinov2 checkout -q 7764ea0f912e53c92e82eb78a2a1631e92725fc8
make/bin/python $S/make_models.py v1.zip models 2>&1 | tail -8
python -m venv env; env/bin/python -m pip install -q numpy==2.4.6 opencv-python-headless==4.14.0.94 onnxruntime==1.29.0
env/bin/python scripts/one-detector/photos.py photos
