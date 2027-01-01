"""The licence texts that go into a frozen worker's download: Python's own, and those of every
Python package installed in the environment the worker is frozen from."""

import re
import shutil
import sys
import sysconfig
from importlib import metadata
from pathlib import Path

TEXT = re.compile(r"(licen[cs]e|copying|notice|copyright|third.?party)[^/]*$", re.I)
CODE = {".py", ".pyc", ".pyi", ".xml", ".json", ".js", ".html"}
# They build the worker and are not in it.
BUILD_TOOLS = {"pip", "wheel", "altgraph", "macholib", "pefile", "pywin32-ctypes", "pyinstaller-hooks-contrib"}


def copy_licences(dest: Path) -> list[str]:
    """Copy them into dest, one folder a package. Returns the packages that bring no licence text."""
    dest.mkdir(parents=True, exist_ok=True)
    # Where Python's own license() finds it, on Windows and elsewhere.
    places = [Path(sys.base_prefix), Path(sysconfig.get_path("stdlib"))]
    text = next(place / "LICENSE.txt" for place in places if (place / "LICENSE.txt").is_file())
    shutil.copy2(text, dest / f"Python-{sys.version_info.major}.{sys.version_info.minor}-LICENSE.txt")
    without = []
    for package in metadata.distributions():
        name = package.metadata["Name"]
        if name.lower() in BUILD_TOOLS:
            continue
        texts = [file for file in package.files or [] if TEXT.search(file.name) and file.suffix not in CODE and ".." not in file.parts]
        for file in texts:
            # Without the folder names every package repeats, so the paths stay short on Windows.
            parts = [part for part in file.parts if not part.endswith(".dist-info") and part != "licenses"]
            target = dest / f"{name}-{package.version}" / Path(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file.locate(), target)
        if not texts:
            without.append(f"{name} {package.version}")
    return sorted(without, key=str.lower)
