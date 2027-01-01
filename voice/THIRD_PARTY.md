# Third-party work in Supervisor

What the app ships or downloads that other people made, and the terms it comes under. The app's own code is MIT (`LICENSE`); the webcam worker is AGPL-3.0 (`webcam_worker/LICENSE`).

## Downloaded on first use (the voice engine)

- **Chatterbox-Nano**, Resemble AI. The voice model: [ResembleAI/chatterbox-nano](https://huggingface.co/ResembleAI/chatterbox-nano), revision `71ccd1d0081b430592cea481f4307e764e07bc64`, [MIT](https://huggingface.co/ResembleAI/chatterbox-nano/blob/main/README.md). The app fetches byte-for-byte copies from this repo's `voice-runtime` release so it does not depend on huggingface.co; `src-tauri/src/voice.rs` pins each file's size and sha256. Resemble's Perth watermark is turned off in `voice_worker/chatterbox_nano_worker.py`, so generated lines do not carry it.
- **Chatterbox** code, Resemble AI. [resemble-ai/chatterbox](https://github.com/resemble-ai/chatterbox), [MIT](https://github.com/resemble-ai/chatterbox/blob/master/LICENSE). Frozen into the voice engine zip together with Python 3.11 and the packages it needs, per `voice_worker/requirements.txt`.
- **Python packages** in the voice engine, about a hundred on each system. This list was read from the published engine, version 2026-11-05.2; the next one will have newer versions of some of them. Most are under MIT, BSD, ISC or Apache-2.0 terms: PyTorch and torchaudio (BSD-3-Clause), Transformers, Diffusers, Tokenizers and Safetensors (Apache-2.0), NumPy, SciPy and scikit-learn (BSD-3-Clause), librosa (ISC). These have other terms:
  - soxr, with libsoxr inside: LGPL-2.1-or-later.
  - soundfile (BSD-3-Clause) brings libsndfile 1.2.2 (LGPL-2.1-or-later), which contains LAME 3.100 (LGPL) and mpg123 (LGPL-2.1).
  - certifi: MPL-2.0. tqdm: MPL-2.0 and MIT. orjson: partly MPL-2.0.
  - matplotlib: its own licence, based on Python's. Only in the Windows engine.
  - pykakasi: GPL-3.0-or-later. Version 2026-11-05.2 contains it. `scripts/build_voice_runtime.py` now leaves it out, so later engines do not.
- **Libraries** that come with those packages: OpenBLAS (BSD-3-Clause) and OpenMP (on Windows Intel's, on the Mac LLVM's); on the Mac also GCC's libgfortran, libgcc (both GPL-3.0 with the GCC Runtime Library Exception) and libquadmath (LGPL-2.1-or-later).

Engines after version 2026-11-05.2 carry the licence texts in their `licenses` folder, with every package and its stated licence in `licenses/PACKAGES.txt`. Version 2026-11-05.2 does not have that folder.

## Bundled with the installer (the webcam worker)

- **YOLO26s**, Ultralytics. The phone detector is Ultralytics' YOLO26s fine-tuned in `webcam_worker/train/` and exported to ONNX. Ultralytics licenses its models and code under the [AGPL-3.0](https://github.com/ultralytics/ultralytics/blob/main/LICENSE), which is why the worker is a separate AGPL program. Training data and their licences are listed in `webcam_worker/train/README.md`.
- **DINOv2**, Meta Platforms, Inc. and affiliates. The phone check is DINOv2 ViT-S/14 from [facebookresearch/dinov2](https://github.com/facebookresearch/dinov2), fine-tuned in `webcam_worker/train/` (its last four blocks and a new head) and exported to ONNX as `phone_check.onnx`, so the shipped file is a modified version of Meta's weights. [Apache License 2.0](https://github.com/facebookresearch/dinov2/blob/main/LICENSE); a copy ships next to the model as `webcam/models/LICENSE-DINOv2`. Notice: "Copyright (c) Meta Platforms, Inc. and affiliates." DINOv2 has no NOTICE file.
- **YuNet** face detector, OpenCV Zoo. `face_detection_yunet_2023mar.onnx` from [opencv/face_detection_yunet](https://huggingface.co/opencv/face_detection_yunet), [MIT](https://github.com/opencv/opencv_zoo/blob/main/models/face_detection_yunet/LICENSE) (Shiqi Yu).
- **Python**, 3.12 on Windows and 3.13 on the Mac, [PSF-2.0](https://docs.python.org/3/license.html), with OpenSSL 3 (Apache-2.0), libffi (MIT), expat (MIT), bzip2 and, for decimal numbers, libmpdec (BSD-2-Clause).
- **PyInstaller**, whose starter program opens the worker: GPL-2.0-or-later with [an exception for the programs it packs](https://github.com/pyinstaller/pyinstaller/blob/develop/COPYING.txt).
- **Python packages** frozen into the worker: numpy ([BSD-3-Clause](https://github.com/numpy/numpy/blob/main/LICENSE.txt)), opencv-python-headless ([MIT](https://github.com/opencv/opencv-python/blob/4.x/LICENSE.txt) wrapper around OpenCV, [Apache-2.0](https://github.com/opencv/opencv/blob/4.x/LICENSE)), onnxruntime, on Windows onnxruntime-directml ([MIT](https://pypi.org/project/onnxruntime/)). Exact versions in `webcam_worker/requirements.txt`. NumPy's Windows package brings OpenBLAS (BSD-3-Clause).
- **Inside OpenCV**, on both systems: libjpeg-turbo (IJG, BSD-3-Clause and Zlib), libpng, libtiff, libwebp (BSD-3-Clause), OpenJPEG (BSD-2-Clause), OpenEXR (BSD-3-Clause), zlib, Protocol Buffers (BSD-3-Clause), FlatBuffers (Apache-2.0), ADE (Apache-2.0), and Intel's ittnotify (BSD-3-Clause or GPL-2.0). On Windows also Intel's IPP (Intel Simplified Software License); on the Mac also Carotene (BSD-3-Clause) and KleidiCV (Apache-2.0).
- **FFmpeg** is not in the worker. On Windows the build removes OpenCV's FFmpeg file. On the Mac `scripts/build_mac_opencv.py` builds OpenCV from its source without it. Version 1.0 for the Mac used OpenCV's own package, and so contains FFmpeg built with its GPL parts, x264 and x265 (GPL-2.0-or-later).
- **DirectML** 1.15.4, Microsoft, Windows only: the library through which the worker uses the graphics card. [Microsoft's own terms](https://www.nuget.org/packages/Microsoft.AI.DirectML/1.15.4/License).
- **Microsoft's C++ runtime** and Universal C Runtime, Windows only, under Microsoft's terms for redistributable files.

From the version after 1.0, the licence texts are in the app's `webcam/licenses` folder, with the Python packages listed in `PACKAGES.txt`, and the worker's own is `webcam/LICENSE`.

## Compiled into the app

- **Public Suffix List**, Mozilla. The list of registrable domains the app uses to turn a browser's address into a site name, compiled into the [`psl`](https://crates.io/crates/psl) crate from [publicsuffix.org](https://publicsuffix.org/list/), [Mozilla Public License 2.0](https://github.com/publicsuffix/list/blob/main/LICENSE).
- **SQLite**, D. Richard Hipp and contributors. The session database, built in through rusqlite's `bundled` feature; [public domain](https://sqlite.org/copyright.html).

## App and website

- **Inter** typeface, Rasmus Andersson. The font of the app (`src/styles/base.css`) and the website: `website/assets/fonts/inter-variable.woff2`, [SIL Open Font License 1.1](https://github.com/rsms/inter/blob/master/LICENSE.txt).
- **The Windows installer** is made with [NSIS](https://nsis.sourceforge.io/License) (zlib licence; its LZMA part Common Public License 1.0 with an exception) and carries Microsoft's WebView2 setup, under Microsoft's terms, for computers without WebView2.

The other Rust and npm libraries the app is built from are pinned in `src-tauri/Cargo.lock` and `package-lock.json`, each under its own licence: about 300 Rust crates on each system, most of them MIT or Apache-2.0. cssparser, cssparser-macros, dtoa-short, option-ext and selectors are MPL-2.0; the ICU4X crates are Unicode-3.0. The one npm library in the app is `@tauri-apps/api` (MIT or Apache-2.0).
