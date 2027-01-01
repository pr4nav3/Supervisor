#!/usr/bin/env python3
"""Build the Mac webcam worker's OpenCV without FFmpeg, and install it in this environment.

OpenCV's own package for Apple silicon carries FFmpeg with x264 and x265, and cv2 does not load
without them. The worker reads a camera and never a video file, so this builds the version pinned
in webcam_worker/requirements.txt from its source package, with FFmpeg and AVIF off.

It takes about ten minutes, once per version: the result stays in build/opencv/ (gitignored), with
the licences of what OpenCV contains in build/opencv/licenses/. It is only kept if it gives the
worker exactly what OpenCV's own package gives (scripts/compare_opencv.py).

Needs Apple silicon and Apple's command line tools. From the webcam venv, after
build-requirements.txt is installed and before build_webcam_runtime.py:
  python scripts/build_mac_opencv.py
"""

from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

from build_webcam_runtime import OPENCV, REPO, library_problems, minimum_macos

SOURCE = "https://files.pythonhosted.org/packages/source/o/opencv_python_headless/opencv_python_headless-{}.tar.gz"
# Of that file, for the version in requirements.txt. A new version needs its new sha256 here.
SOURCE_SHA256 = "4afa2ea1214453648be88259f035712454faa9039b686de7753569ba8eec1577"
# The source package does not build with scikit-build 1.
BUILD_TOOLS = "scikit-build==0.18.1\n"
FLAGS = "-DWITH_FFMPEG=OFF -DWITH_AVIF=OFF"


def pip(*args: object, **env: str) -> None:
    subprocess.run([sys.executable, "-m", "pip", *map(str, args)], check=True, env={**os.environ, **env})


def copy_licences(source: Path, dest: Path) -> None:
    """What OpenCV's own build collects, and the texts it leaves out."""
    opencv = source / "opencv"
    (collected,) = source.glob("_skbuild/*/cmake-install/share/licenses/opencv4")
    shutil.copytree(collected, dest)
    shutil.copy2(source / "LICENSE.txt", dest / "opencv-python-LICENSE.txt")
    shutil.copy2(opencv / "LICENSE", dest / "opencv-LICENSE")
    shutil.copy2(opencv / "COPYRIGHT", dest / "opencv-COPYRIGHT")
    shutil.copy2(opencv / "3rdparty/libwebp/COPYING", dest / "libwebp-COPYING")
    shutil.copy2(opencv / "3rdparty/quirc/LICENSE", dest / "quirc-LICENSE")
    # Carotene has its licence only at the top of its files.
    carotene = (opencv / "hal/carotene/src/common.cpp").read_text(encoding="utf-8")
    (dest / "carotene-LICENSE.txt").write_text(carotene[: carotene.index("*/") + 2] + "\n", encoding="utf-8")
    (kleidicv,) = source.glob("_skbuild/*/cmake-build/3rdparty/kleidicv/kleidicv-*/LICENSES")
    for text in kleidicv.iterdir():
        shutil.copy2(text, dest / f"kleidicv-{text.name}")


def build(version: str) -> None:
    work = OPENCV / "work"
    shutil.rmtree(OPENCV, ignore_errors=True)
    work.mkdir(parents=True)
    archive = work / "source.tar.gz"
    print(f"downloading the source of OpenCV {version}")
    with urllib.request.urlopen(SOURCE.format(version), timeout=180) as response, archive.open("wb") as out:
        shutil.copyfileobj(response, out)
    with archive.open("rb") as handle:
        if hashlib.file_digest(handle, "sha256").hexdigest() != SOURCE_SHA256:
            raise SystemExit(f"the source of OpenCV {version} does not match its pinned sha256")
    with tarfile.open(archive) as tar:
        tar.extractall(work / "source", filter="data")
    (source,) = (work / "source").iterdir()
    tools = work / "tools.txt"
    tools.write_text(BUILD_TOOLS, encoding="utf-8")
    pip(
        "wheel", "--no-deps", "--build-constraint", tools, "-w", work, source,
        CMAKE_ARGS=FLAGS, ENABLE_HEADLESS="1", ENABLE_CONTRIB="0",
        MACOSX_DEPLOYMENT_TARGET=minimum_macos(), CMAKE_BUILD_PARALLEL_LEVEL=str(os.cpu_count()),
    )  # fmt: skip
    (wheel,) = work.glob("*.whl")

    pip("install", "-q", "--no-deps", "--target", work / "ours", wheel)
    if problems := library_problems(work / "ours"):
        raise SystemExit("this OpenCV cannot ship:\n  " + "\n  ".join(problems))
    pip("install", "-q", "--no-deps", "--only-binary", ":all:", "--target", work / "official", f"opencv-python-headless=={version}")
    compare = REPO / "scripts" / "compare_opencv.py"
    subprocess.run([sys.executable, str(compare), str(work / "official"), str(work / "ours")], check=True)

    copy_licences(source, OPENCV / "licenses")
    # Last, so a build that stopped half way is never taken for a finished one.
    shutil.move(wheel, OPENCV / wheel.name)
    shutil.rmtree(work)


def main() -> int:
    if (platform.system(), platform.machine()) != ("Darwin", "arm64"):
        raise SystemExit("only Macs with Apple silicon need this")
    requirements = (REPO / "webcam_worker" / "requirements.txt").read_text(encoding="utf-8")
    version = re.search(r"^opencv-python-headless==(\S+)", requirements, re.M)[1]
    pattern = f"opencv_python_headless-{version}-cp{sys.version_info.major}{sys.version_info.minor}-*.whl"
    if not list(OPENCV.glob(pattern)):
        build(version)
    (wheel,) = OPENCV.glob(pattern)
    pip("install", "-q", "--no-deps", "--force-reinstall", wheel)
    print(f"installed {wheel}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
