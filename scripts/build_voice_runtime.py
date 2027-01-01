#!/usr/bin/env python3
"""Build a Supervisor voice runtime zip for GitHub Releases.

Run this on the target OS/architecture from a clean Python 3.11 environment
with voice_worker/build-requirements.txt and voice_worker/requirements.txt
installed. The zip layout intentionally has the worker executable at archive
root because the Rust installer expects that simple contract.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

from licences import copy_licences


WORKER_NAME = "supervisor-voice-worker"
HIDDEN_IMPORTS = [
    "scipy._cyutility",
]
COPY_METADATA = [
    "requests",
]
# Chatterbox needs pykakasi (GPL-3.0-or-later) only to read Japanese, with its multilingual model.
# This engine has the English one.
LEFT_OUT = [
    "pykakasi",
]


def runtime_target() -> str:
    # The two targets build_voice_runtime_manifest.py takes; any other computer stops here.
    targets = {("Darwin", "arm64"): "macos-arm64", ("Windows", "AMD64"): "windows-x64"}
    return targets[platform.system(), platform.machine()]


def zip_dir(source: Path, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(source.rglob("*")):
            # Keep symlinks as symlinks. PyInstaller on macOS links `_internal/Python` into
            # Python.framework; stored as a copy, its @loader_path rpath points outside the
            # runtime and the worker cannot load libintl.
            if path.is_symlink():
                info = zipfile.ZipInfo(str(path.relative_to(source)))
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                archive.writestr(info, os.readlink(path))
                continue
            if path.is_dir():
                continue
            archive.write(path, path.relative_to(source))


def build_runtime(output: Path) -> None:
    repo = Path(__file__).resolve().parents[1]
    worker = repo / "voice_worker" / "chatterbox_nano_worker.py"
    hooks_dir = repo / "voice_worker" / "pyinstaller_hooks"
    build_root = repo / "build" / "voice_runtime"
    dist_dir = build_root / "dist"
    work_dir = build_root / "pyinstaller"
    spec_dir = build_root / "spec"
    runtime_dir = dist_dir / WORKER_NAME

    env = os.environ.copy()
    env.setdefault("PYINSTALLER_CONFIG_DIR", str(build_root / "config"))
    env.setdefault("MPLCONFIGDIR", str(build_root / "matplotlib"))
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        # Transformers' lazy import machinery can ask importlib/inspect for
        # external .pyc paths in frozen apps. noarchive keeps those bytecode
        # files beside the collected sources instead of only inside PYZ.
        "--debug",
        "noarchive",
        "--onedir",
        "--name",
        WORKER_NAME,
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(work_dir),
        "--specpath",
        str(spec_dir),
        "--additional-hooks-dir",
        str(hooks_dir),
    ]
    for module in HIDDEN_IMPORTS:
        command.extend(["--hidden-import", module])
    for package in COPY_METADATA:
        command.extend(["--copy-metadata", package])
    for module in LEFT_OUT:
        command.extend(["--exclude-module", module])
    command.append(str(worker))

    subprocess.run(
        command,
        check=True,
        cwd=repo,
        env=env,
    )
    copy_licences(runtime_dir / "licenses", LEFT_OUT)
    zip_dir(runtime_dir, output)


def main() -> int:
    # No options, but --help or a mistyped one shouldn't start the long build.
    argparse.ArgumentParser(description="Build a Supervisor voice runtime zip for this computer.").parse_args()
    # PyInstaller cannot cross-compile, so the zip is always for this host.
    target = runtime_target()
    repo = Path(__file__).resolve().parents[1]
    output = repo / "build" / "voice-runtime" / f"supervisor-voice-runtime-{target}.zip"
    build_runtime(output)
    with output.open("rb") as handle:
        sha256 = hashlib.file_digest(handle, "sha256").hexdigest()
    asset = {
        "target": target,
        "url": "<attach this zip to a GitHub Release and paste the asset URL here>",
        "sha256": sha256,
        "bytes": output.stat().st_size,
        "executable": f"{WORKER_NAME}.exe" if target.startswith("windows-") else WORKER_NAME,
    }
    sidecar = output.with_suffix(".asset.json")
    sidecar.write_text(json.dumps(asset, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(output)
    print(sidecar)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
