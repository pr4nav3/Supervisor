#!/bin/sh
# Test only, for a throwaway Mac. In a checkout: the stand-in models, and one frozen worker for each
# "name=detectors.py" at /tmp/w-<name>. sh workers.sh <proof folder> name=file ...
set -eu
[ "${GITHUB_ACTIONS:-}" = true ] || { echo "only on GitHub's machines"; exit 1; }
proof="$1"; shift
curl -fsSL -o /tmp/v1.zip https://github.com/pr4nav3/Supervisor/releases/download/v1.0/Supervisor-macos-aarch64.zip
echo "652fc1d3cee13732c193b30e6586f0c5ca0988acdca33d3e9f9268be054edd16  /tmp/v1.zip" | shasum -a 256 -c
[ -d /tmp/v1-zip ] || ditto -xk /tmp/v1.zip /tmp/v1-zip
python -m venv .venv-webcam
.venv-webcam/bin/pip install -q -r webcam_worker/requirements.txt pyinstaller==6.22.3 onnx==1.22.0
.venv-webcam/bin/python "$proof/stand_in_models.py" /tmp/v1-zip/Supervisor.app/Contents/Resources/webcam/models
.venv-webcam/bin/python "$proof/swap_check.py"
picture() {  # a stand-in camera for that worker
  config="$(find "$1/worker" -path '*cv2/config-3*.py' | head -1)"
  cp "$(find /tmp/pictures -name astronaut.png | head -1)" "$(dirname "$config")/picture.png"
  cat "$proof/pictures.py" >> "$config"
}
[ -d /tmp/pictures ] || python -m pip install -q --target /tmp/pictures scikit-image==0.25.2
[ -d /tmp/w-1.0 ] || { ditto /tmp/v1-zip/Supervisor.app/Contents/Resources/webcam /tmp/w-1.0; picture /tmp/w-1.0; }
for one in "$@"; do
  name="${one%%=*}"; cp "${one#*=}" webcam_worker/detectors.py
  .venv-webcam/bin/python scripts/build_webcam_runtime.py > "/tmp/build-$name.txt" 2>&1 || { tail -20 "/tmp/build-$name.txt"; exit 1; }
  mv build/webcam "/tmp/w-$name"
  grep self_test "/tmp/build-$name.txt" | sed "s/^/$name: /"
  picture "/tmp/w-$name"
done
