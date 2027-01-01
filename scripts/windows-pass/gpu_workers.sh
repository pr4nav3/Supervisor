#!/bin/bash
# TESTING BRANCH ONLY. The packaged webcam worker of main and of webcam-gpu-split at workers/main and workers/branch,
# with 1.0's public detector, a tiny phone check and a picture in place of the camera (the stand-ins are the webcam group's).
set -eu
[ "${GITHUB_ACTIONS:-}" = true ] || { echo "only on GitHub's machines"; exit 1; }
STAND_INS=aa0ca4d BRANCH=e5c4326 MAIN=e5c4326  # main has the split now
git fetch -q origin webcam-parts-proof webcam-gpu-split main
mkdir -p "$RUNNER_TEMP/s" workers
for file in stand_in_models.py pictures.py; do git show "$STAND_INS:proof/$file" > "$RUNNER_TEMP/s/$file"; done
curl -fsSL -o setup.exe https://github.com/pr4nav3/Supervisor/releases/download/v1.0/Supervisor-windows-x64-setup.exe
echo "238907ec079036e376c29e96d3477f5504f7620dea9af05635c5a4d46d46fb29 *setup.exe" | sha256sum -c
7z x -y -ounpacked setup.exe > /dev/null
models="$(dirname "$(find unpacked -name yolo26s.onnx | head -1)")"
git checkout -q "$MAIN" -- webcam_worker scripts/build_webcam_runtime.py
python -m pip install -q -r webcam_worker/requirements.txt pyinstaller==6.22.3 onnx==1.22.0
python -m pip install -q --target "$RUNNER_TEMP/pictures" scikit-image==0.25.2
python "$RUNNER_TEMP/s/stand_in_models.py" "$models"
# A hosted machine has no graphics card, so the script's GPU self-test cannot pass here; it is run below instead.
sed -i 's/for device in ("cpu", "gpu")/for device in ("cpu",)/' scripts/build_webcam_runtime.py
for kind in branch; do
  [ $kind = main ] || git checkout "$BRANCH" -- webcam_worker/detectors.py webcam_worker/run_tracker.py
  python scripts/build_webcam_runtime.py > "build-$kind.txt" 2>&1 || { tail -40 "build-$kind.txt"; exit 1; }
  mv build/webcam "workers/$kind"
  config="$(find "workers/$kind/worker" -path '*cv2/config-3*.py' | head -1)"
  cp "$(find "$RUNNER_TEMP/pictures" -name astronaut.png | head -1)" "$(dirname "$config")/picture.png"
  cat "$RUNNER_TEMP/s/pictures.py" scripts/windows-pass/no_gpu.py >> "$config"
  for refuse in "" detector check; do for device in gpu cpu; do
    echo "== $kind, refused: ${refuse:-nothing}, $device"
    TEST_REFUSE="$refuse" "workers/$kind/worker/supervisor-webcam-worker.exe" --self-test --device $device --models "workers/$kind/models" 2>&1 || echo "ended with $?"
  done; done | tee -a workers/alone.txt
done
