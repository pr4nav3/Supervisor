"""The licence texts that go into a frozen worker's download: Python's own, and those of every
Python package installed in the environment the worker is frozen from."""

import re
import shutil
import sys
import sysconfig
from importlib import metadata
from pathlib import Path

# The texts that do not come with a package, and, in a folder of its name, those of each package that
# brings none: from its own repository, at the version we ship.
TEXTS = Path(__file__).resolve().parent / "licence-texts"
TEXT = re.compile(r"(licen[cs]e|copying|notice|copyright|third.?party)[^/]*$", re.I)
CODE = {".py", ".pyc", ".pyi", ".xml", ".json", ".js", ".html"}
# They build a worker and are not in it.
BUILD_TOOLS = ["pip", "wheel", "altgraph", "macholib", "pefile", "pywin32-ctypes", "pyinstaller-hooks-contrib"]


def stated_licence(package: metadata.Distribution) -> str:
    about = package.metadata
    named = [line.split(" :: ")[-1] for line in about.get_all("Classifier") or [] if line.startswith("License ::")]
    return about.get("License-Expression") or ", ".join(named) or (about.get("License") or "not stated").splitlines()[0]


def copy_licences(dest: Path, left_out: list[str] = []) -> None:
    """Copy them into dest, one folder a package, with PACKAGES.txt listing every package. Stops at
    a package without any text."""
    dest.mkdir(parents=True, exist_ok=True)
    # Where Python's own license() finds it, on Windows and elsewhere.
    places = [Path(sys.base_prefix), Path(sysconfig.get_path("stdlib"))]
    text = next(place / "LICENSE.txt" for place in places if (place / "LICENSE.txt").is_file())
    shutil.copy2(text, dest / f"Python-{sys.version_info.major}.{sys.version_info.minor}-LICENSE.txt")
    # OpenSSL, libffi, expat, mpdecimal and the rest inside Python.
    shutil.copy2(TEXTS / "Python-3.13-incorporated-software.rst", dest)
    lines = []
    for package in metadata.distributions():
        name = package.metadata["Name"]
        if name.lower() in BUILD_TOOLS + left_out:
            continue
        texts = [file for file in package.files or [] if TEXT.search(file.name) and file.suffix not in CODE and ".." not in file.parts]
        if not texts:
            if not (TEXTS / name).is_dir():
                raise SystemExit(f"{name} {package.version} brings no licence text: put the one from its repository in {TEXTS / name}")
            shutil.copytree(TEXTS / name, dest / f"{name}-{package.version}")
        for file in texts:
            # Without the folder names every package repeats, so the paths stay short on Windows.
            parts = [part for part in file.parts if not part.endswith(".dist-info") and part != "licenses"]
            target = dest / f"{name}-{package.version}" / Path(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file.locate(), target)
        lines.append(f"{name} {package.version}: {stated_licence(package)}")
    (dest / "PACKAGES.txt").write_text("\n".join(sorted(lines, key=str.lower)) + "\n", encoding="utf-8")
