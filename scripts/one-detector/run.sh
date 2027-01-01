#!/bin/bash
# Testing only: the branch installed-detector (in one/) with the public 1.0 detector in the real one's
# place, its tests, its frozen worker, and its answers against the worker of 5581de6 (in old/).
[ "$GITHUB_ACTIONS" = true ] || exit 1
set -euo pipefail
case $RUNNER_OS in Windows) PY=$PWD/env/Scripts/python.exe;; *) PY=$PWD/env/bin/python;; esac
say() { echo "== $*"; }
python -m venv env
curl -fsSL -o v1.zip https://github.com/pr4nav3/Supervisor/releases/download/v1.0/Supervisor-macos-aarch64.zip
"$PY" - <<'PY'
import hashlib, io, re, zipfile
from pathlib import Path
data = Path("v1.zip").read_bytes()
assert hashlib.sha256(data).hexdigest() == "652fc1d3cee13732c193b30e6586f0c5ca0988acdca33d3e9f9268be054edd16"
models = Path("one/webcam_worker/models"); models.mkdir()
archive = zipfile.ZipFile(io.BytesIO(data)); inside = "Supervisor.app/Contents/Resources/webcam/models/"
(models / "phone_detector.onnx").write_bytes(archive.read(inside + "yolo26s.onnx"))
(models / "face_detection_yunet_2023mar.onnx").write_bytes(archive.read(inside + "face_detection_yunet_2023mar.onnx"))
pins = Path("one/webcam_worker/download_models.py"); text = pins.read_text(encoding="utf-8")
real = "d62da80acbdc3b67339a69d93e4b8b2a633b38f352a34f128beb228b5d70b57e"
stand_in = hashlib.sha256((models / "phone_detector.onnx").read_bytes()).hexdigest()
assert text.count(real) == 1
pins.write_text(text.replace(real, stand_in), encoding="utf-8")
print("stand-in detector", stand_in)
PY
"$PY" -m pip install -q -r one/webcam_worker/build-requirements.txt
if [ "$RUNNER_OS" = macOS ]; then say "OpenCV without FFmpeg, and compare_opencv.py"; (cd one && "$PY" scripts/build_mac_opencv.py > ../opencv.txt 2>&1) || { tail -40 opencv.txt; exit 1; }; tail -4 opencv.txt; fi
say "answers, the worker of 5581de6 against the branch"
"$PY" scripts/one-detector/photos.py photos; bash scripts/codecs/photos.sh photos > /dev/null
(cd photos && ls) > all.txt; head -60 all.txt > few.txt
M=one/webcam_worker/models
"$PY" scripts/one-detector/same_answers.py old/webcam_worker $M/phone_detector.onnx one/webcam_worker $M/phone_detector.onnx $M/face_detection_yunet_2023mar.onnx all.txt photos
say "the comparison notices another threshold"
cp -R one/webcam_worker other; sed -i.bak 's/^PHONE_SCORE = 0.36/PHONE_SCORE = 0.5/' other/run_tracker.py
if "$PY" scripts/one-detector/same_answers.py old/webcam_worker $M/phone_detector.onnx other $M/phone_detector.onnx $M/face_detection_yunet_2023mar.onnx few.txt photos > other.txt; then cat other.txt; echo "NOT NOTICED"; exit 1; fi; tail -1 other.txt
if [ "$RUNNER_OS" = Windows ]; then say "here.ps1, as on the laptop"; "$PY" -m pip install -q onnx==1.23.2; powershell -NoProfile -ExecutionPolicy Bypass -File scripts/one-detector/rehearse.ps1; "$PY" -m pip uninstall -q -y onnx; fi
say "tests, with the models there"
cd one
"$PY" -m unittest discover -s webcam_worker; "$PY" -m unittest discover -s webcam_worker/train
CI=true "$PY" -m unittest scripts/test_build_webcam_runtime.py scripts/test_licences.py
say "the frozen worker"
if [ "$RUNNER_OS" = Windows ]; then sed -i 's/for device in ("cpu", "gpu"):/for device in ("cpu",):/' scripts/build_webcam_runtime.py; fi # no graphics card here
"$PY" scripts/build_webcam_runtime.py > ../build.txt 2>&1 || { tail -40 ../build.txt; exit 1; }
grep -E 'self_test|^staged' ../build.txt
ls -l build/webcam/models; cat build/webcam/licenses/PACKAGES.txt
[ "$(ls build/webcam/models | tr '\n' ' ')" = "face_detection_yunet_2023mar.onnx phone_detector.onnx " ]
if grep -rliE 'dinov2|phone_check' build/webcam; then echo "the phone check is still named in the files above"; exit 1; fi
say "the frozen worker without its detector"
mkdir none; cp build/webcam/models/face* none/
if build/webcam/worker/supervisor-webcam-worker --self-test --models none; then echo "IT STARTED"; exit 1; fi
say done
