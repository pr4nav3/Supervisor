"""Trial: empty libraries in place of FFmpeg's, inside an installed opencv-python-headless (Mac).
Each answers 0 to every call, and "failed" to opening a file. libavif and what it needs stay."""
import importlib.util, re, subprocess, sys
from pathlib import Path
cv2 = Path(importlib.util.find_spec("cv2").origin).parent
so, libs = next(cv2.glob("cv2*.so")), cv2 / ".dylibs"
run = lambda *a: subprocess.run(a, check=True, capture_output=True, text=True).stdout
needs = lambda f: re.findall(r"^\t(\S+/([^/ ]+\.dylib)) \(compatibility version (\S+), current version (\S+)\)", run("otool", "-L", str(f)), re.M)
wanted = {}
for symbol, lib in re.findall(r"external _(\w+) \(from (lib(?:av(?!if)|sw)\w+)\)", run("nm", "-mu", str(so))):
    wanted.setdefault(lib, []).append(symbol)
print({lib: len(names) for lib, names in wanted.items()})
ours = [n for n in needs(so) if re.match(r"lib(av(?!if)|sw)", n[1])]
keep, todo = set(), [n[1] for n in needs(so) if n[1].startswith("libavif")]
while todo:
    name = todo.pop()
    if name not in keep and (libs / name).exists():
        keep.add(name); todo += [n[1] for n in needs(libs / name)]
print("kept:", sorted(keep))
for f in libs.iterdir():
    if f.name not in keep: f.unlink()
for path, name, compat, current in ours:
    code = "".join(f"void *{s}(void) {{ return (void *){-1 if s == 'avformat_open_input' else 0}L; }}\n" for s in wanted.get(name.split(".")[0], []))
    source = Path(sys.argv[1]) / (name + ".c"); source.write_text(code + "const int supervisor_stand_in = 1;\n")
    run("clang", "-dynamiclib", "-arch", "arm64", "-mmacosx-version-min=14.0", "-fno-builtin", "-install_name", path,
        "-compatibility_version", compat, "-current_version", current, "-o", str(libs / name), str(source))
    print(name, (libs / name).stat().st_size, "bytes")
