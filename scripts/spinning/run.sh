#!/bin/bash
# The webcam group's 2420fbf (changed/) against main's 576e224 (plain/), in processor mode. Testing only.
#   run.sh models | prepare | measure | stops
[ "$GITHUB_ACTIONS" = true ] || exit 1
set -euo pipefail
export PYTHONUNBUFFERED=1
S=scripts/spinning
if [ "$RUNNER_OS" = Windows ]; then B=Scripts ORT=onnxruntime-directml==1.24.4; elif [ "$(uname -sm)" = "Darwin x86_64" ]; then B=bin ORT=onnxruntime==1.23.2; else B=bin ORT=onnxruntime==1.29.0; fi # as the worker's requirements
case $1 in
measure) exec env/$B/python $S/measure.py all;;
stops) # plain and changed on their own, so that a stop can be told apart
  for worker in changed plain; do env/$B/python $S/measure.py stops $S/$worker $([ $worker = changed ] && echo 240 || echo 60); done; exit;;
esac
if [ "$RUNNER_OS" = macOS ]; then sw_vers; sysctl -n machdep.cpu.brand_string hw.ncpu hw.memsize; echo "a virtual Mac: $(sysctl -n kern.hv_vmm_present)"; fi
if [ ! -d models ]; then
curl -fsSL -o v1.zip https://github.com/pr4nav3/Supervisor/releases/download/v1.0/Supervisor-macos-aarch64.zip
python -m venv make; make/$B/python -m pip install -q torch==2.6.0 torchvision==0.21.0 onnx==1.22.0 onnxconverter-common numpy onnxruntime==1.29.0
git clone -q https://github.com/facebookresearch/dinov2 && git -C dinov2 checkout -q 7764ea0f912e53c92e82eb78a2a1631e92725fc8
make/$B/python $S/make_models.py v1.zip models
fi
if [ "$1" = models ]; then exit; fi
python -m venv env; env/$B/python -m pip install -q numpy==2.4.6 opencv-python-headless==4.14.0.94 $ORT
if [ "$RUNNER_OS" != Windows ]; then env/$B/python scripts/one-detector/photos.py photos; fi
