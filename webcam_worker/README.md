# Webcam worker

Shipped inside the app. It reports whether a phone is in frame and whether the user is present.

The phone detector is YOLO26s fine-tuned on desk-webcam pictures (`models/phone_detector.onnx`; how, and how it compares with the stock model, in `train/README.md`), plus YuNet for faces. A frame has a phone when the detector is at least 0.36 sure of one (`run_tracker.py`). `RESULTS.md` is the bakeoff that chose the detector's size.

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

`models/phone_detector.onnx` (38 MB) is **not in git**: `.gitignore` ignores `webcam_worker/models/`. A fresh checkout must get it before the worker will start; without it the worker stops with an error that names the file. **Open: where to download it from is not decided.** Until then, make it from the export of 2026-11-22, `train/runs/distil2-neck/epoch8.onnx` (`d62da80a…`, not in git either): load it with `onnx`, run `no_paths` from `train/train.py` on it and save it. That takes out the "description" entry, where Ultralytics writes the full path of the training data, and nothing else: on 300 pictures both files gave the same raw outputs, byte for byte.

`download_models.py` must then pass: it pins the one sha256 of that cleaned file (`ebbec8f4…`, saved with onnx 1.23.2). A new export gives different bytes and is rejected; change a pin only after the unit tests and both self-tests pass with the new file.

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
