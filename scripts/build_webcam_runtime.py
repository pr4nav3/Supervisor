#!/usr/bin/env python3
"""Freeze the webcam worker and stage it next to its models for the installer.

Output (gitignored): build/webcam/
  worker/   PyInstaller folder, run supervisor-webcam-worker
  models/   the ONNX files the worker checks by hash (face, phone detector, phone check), and the
            phone check's Apache-2.0 licence (LICENSE-DINOv2)
  licenses/ the licences of what worker/ contains

On a Mac, run scripts/build_mac_opencv.py first: OpenCV's own package carries FFmpeg with GPL
parts, and this script stops when it finds them.

Run this on the OS you ship. PyInstaller cannot build for another OS.
From the webcam venv:  python scripts/build_webcam_runtime.py
"""

from __future__ import annotations

import json
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "webcam_worker"))

from download_models import REQUIRED, verify_models  # noqa: E402
from licences import TEXTS, copy_licences  # noqa: E402

WORKER_NAME = "supervisor-webcam-worker"
WORKER_DIR = REPO / "webcam_worker"
STAGED = REPO / "build" / "webcam"
OPENCV = REPO / "build" / "opencv"  # scripts/build_mac_opencv.py

# FFmpeg and the GPL libraries that come with it. The worker reads a camera, never a video file.
VIDEO_LIBRARY = re.compile(
    r"^lib(av(codec|device|filter|format|util)|sw(resample|scale)|postproc|x26[45]|xvid|vidstab|rubberband)|ffmpeg", re.I
)


def minimum_macos() -> str:
    config = json.loads((REPO / "src-tauri" / "tauri.bundle.conf.json").read_text(encoding="utf-8"))
    return config["bundle"]["macOS"]["minimumSystemVersion"]


def library_problems(folder: Path) -> list[str]:
    """Why these files cannot ship: a video library, or on a Mac a cv2 without the camera or a
    library for a newer macOS than the app's."""
    files = [path for path in sorted(folder.rglob("*")) if path.is_file()]
    problems = [f"{path.relative_to(folder)} is a video library" for path in files if VIDEO_LIBRARY.search(path.name)]
    if platform.system() != "Darwin":
        return problems
    oldest = tuple(map(int, minimum_macos().split(".")))
    camera = False
    for path in files:
        data = path.read_bytes()
        if data[:4] not in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"):  # not a program or library
            continue
        name = path.relative_to(folder)
        if b"--enable-gpl" in data:
            problems.append(f"{name} was built with FFmpeg's GPL parts")
        load = subprocess.run(["otool", "-l", str(path)], check=True, capture_output=True, text=True).stdout
        needs = re.findall(r"^ +name (\S+)", load, re.M)
        problems += [f"{name} needs {need}" for need in needs if VIDEO_LIBRARY.search(Path(need).name)]
        for version in set(re.findall(r"^ +minos (\d+\.\d+)", load, re.M)):
            if tuple(map(int, version.split("."))) > oldest:
                problems.append(f"{name} needs macOS {version}")
        if path.name.startswith("cv2."):
            camera = any(Path(need).name == "AVFoundation" for need in needs)
    if not camera:
        problems.append("cv2 cannot open a camera: it was built without AVFoundation")
    return problems


def main() -> int:
    models = verify_models(WORKER_DIR / "models")
    build_root = REPO / "build" / "webcam_pyinstaller"
    subprocess.check_call(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--onedir",
            "--name",
            WORKER_NAME,
            "--distpath",
            str(build_root / "dist"),
            "--workpath",
            str(build_root / "work"),
            "--specpath",
            str(build_root),
            "--collect-all",
            "onnxruntime",
            str(WORKER_DIR / "run_tracker.py"),
        ],
        cwd=REPO,
    )

    frozen = build_root / "dist" / WORKER_NAME
    if STAGED.exists():
        shutil.rmtree(STAGED)
    worker_dir = STAGED / "worker"
    shutil.copytree(frozen, worker_dir)
    # Camera capture does not use this codec library. It is about 29 MB.
    for extra in worker_dir.rglob("opencv_videoio_ffmpeg*.dll"):
        extra.unlink()
    if problems := library_problems(worker_dir):
        print("the frozen worker cannot ship:\n  " + "\n  ".join(problems), file=sys.stderr)
        if platform.system() == "Darwin":
            print("run scripts/build_mac_opencv.py in this environment first", file=sys.stderr)
        return 1
    if platform.system() == "Darwin":
        shutil.copytree(OPENCV / "licenses", STAGED / "licenses" / "opencv")

    models_dir = STAGED / "models"
    models_dir.mkdir()
    for name in REQUIRED:
        shutil.copy2(models[name], models_dir / name)
    shutil.copy2(WORKER_DIR / "LICENSE-DINOv2", models_dir / "LICENSE-DINOv2")
    copy_licences(STAGED / "licenses")
    if platform.system() == "Windows":  # its package, onnxruntime-directml, leaves them out
        shutil.copytree(TEXTS / "DirectML", STAGED / "licenses" / "DirectML")

    exe = worker_dir / (WORKER_NAME + (".exe" if platform.system() == "Windows" else ""))
    for device in ("cpu", "gpu"):
        result = subprocess.run(
            [str(exe), "--self-test", "--device", device, "--models", str(models_dir)],
            cwd=worker_dir,
        )
        if result.returncode != 0:
            print(f"frozen worker failed its {device} self-test", file=sys.stderr)
            return result.returncode

    size_mb = sum(p.stat().st_size for p in STAGED.rglob("*") if p.is_file()) / (1024 * 1024)
    print(f"staged {STAGED}  {size_mb:.0f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
