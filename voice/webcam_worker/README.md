# Webcam worker

Shipped inside the app. It reports whether a phone is in frame and whether the user is present.

The phone detector is YOLO26s fine-tuned on desk-webcam pictures (`models/phone_detector.onnx`; how, and how it compares with the stock model, in `train/README.md`), plus YuNet for faces. A second, smaller model, the phone check (`models/phone_check.onnx`: DINOv2 ViT-S/14 fine-tuned in `train/`, fp16), looks closer at the two likeliest phones the detector finds in a frame: a square crop around each box, one crop at a time. A frame has a phone when the detector's score and the check's together clear the threshold (`run_tracker.py`); there is no detector-alone rule any more. Frames where the detector sees no likely phone skip the check. `RESULTS.md` is the bakeoff that chose the detector's size.

## Dev setup

```powershell
python -m venv .venv-webcam
.\.venv-webcam\Scripts\python -m pip install -r webcam_worker\build-requirements.txt
.\.venv-webcam\Scripts\python webcam_worker\download_models.py
.\.venv-webcam\Scripts\python webcam_worker\run_tracker.py --preview
.\.venv-webcam\Scripts\python webcam_worker\run_tracker.py --self-test --device gpu
```

On macOS the venv path is `.venv-webcam/bin/python`. macOS 14 or newer.

`download_models.py` only checks the pinned files. It downloads YuNet if that file is missing.

`models/phone_detector.onnx` (38 MB) and `models/phone_check.onnx` (43 MB) are **not in git**: `.gitignore` ignores `webcam_worker/models/`. A fresh checkout must get both before the worker will start; without either it stops with an error that names the file. Either:

- copy them from the `models/` folder of an installed Supervisor (next to the frozen webcam worker), or
- export them from the trained checkpoints, the detector with `train/train.py export` and the phone check with `train/verifier.py` (the checkpoints are not in git either; see `train/README.md`).

Either way, `download_models.py` must then pass: it pins the one sha256 of each export that was judged and shipped (detector `129b3232…`, phone check `43c85dcd…`, Windows, 2026-12-23). An export with other tool versions gives different bytes and is rejected; change a pin only after the unit tests and both self-tests pass with the new file.

The phone check comes from Meta's DINOv2 under the Apache License 2.0; `LICENSE-DINOv2` is that licence, and the installer puts a copy next to the model.

## Freeze it into the installer

```powershell
.\.venv-webcam\Scripts\python scripts\build_webcam_runtime.py
npm run build -- --config src-tauri/tauri.bundle.conf.json
```

Build on the OS you ship. PyInstaller cannot cross-compile. The script refuses to finish if the frozen worker fails its CPU or GPU self-test.

On a Mac, first run `scripts/build_mac_opencv.py` with the same Python. OpenCV's own package for Apple silicon carries FFmpeg with x264 and x265, which are under the GPL, and `cv2` does not load without them. That script builds the same OpenCV version from its source without FFmpeg, checks that the worker gets exactly the same from it (`scripts/compare_opencv.py`), and installs it. It takes about ten minutes once per version and needs Apple's command line tools. For another OpenCV version, change the pin in `requirements.txt` and the source's sha256 in that script.

## Checks

```powershell
.\.venv-webcam\Scripts\python webcam_worker\test_labels.py
.\.venv-webcam\Scripts\python webcam_worker\test_detectors.py
.\.venv-webcam\Scripts\python webcam_worker\test_run_tracker.py
```
