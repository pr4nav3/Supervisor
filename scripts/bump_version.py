"""Set the app's version everywhere it is written down.

    python scripts/bump_version.py 1.0.1

Edits tauri.conf.json, Cargo.toml, Cargo.lock, package.json and package-lock.json in place and
prints what changed. Run cargo or a build afterwards as usual; this never does.
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
# (file, pattern whose first group is the old version)
TARGETS = [
    (ROOT / "src-tauri" / "tauri.conf.json", r'^  "version": "([^"]+)"'),
    (ROOT / "package.json", r'^  "version": "([^"]+)"'),
    (ROOT / "package-lock.json", r'^  "version": "([^"]+)"'),
    (ROOT / "package-lock.json", r'^    "": \{\r?\n      "name": "supervisor",\r?\n      "version": "([^"]+)"'),
    (ROOT / "src-tauri" / "Cargo.toml", r'^\[package\]\r?\nname = "supervisor"\r?\nversion = "([^"]+)"'),
    (ROOT / "src-tauri" / "Cargo.lock", r'^name = "supervisor"\r?\nversion = "([^"]+)"'),
]


def main() -> int:
    if len(sys.argv) != 2 or not re.fullmatch(r"\d+\.\d+\.\d+", sys.argv[1]):
        print("usage: bump_version.py MAJOR.MINOR.PATCH", file=sys.stderr)
        return 2
    new = sys.argv[1]
    # Read and match every file before writing any, so a miss leaves the tree untouched.
    texts = {}
    changes = []
    try:
        for path, pattern in TARGETS:
            if path not in texts:
                # newline="" both ways: the files keep their own line endings.
                with path.open(encoding="utf-8", newline="") as f:
                    texts[path] = f.read()
            text = texts[path]
            match = re.search(pattern, text, re.MULTILINE)
            if not match:
                print(f"{path}: no version found", file=sys.stderr)
                return 1
            start, end = match.span(1)
            texts[path] = text[:start] + new + text[end:]
            changes.append(f"{path.relative_to(ROOT)}: {match.group(1)} -> {new}")
        for path, text in texts.items():
            path.write_text(text, encoding="utf-8", newline="")
        print("\n".join(changes))
    except OSError as e:
        raise SystemExit(str(e))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
