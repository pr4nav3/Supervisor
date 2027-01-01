"""Put our FFmpeg in an installed opencv-python-headless (Mac) and drop every library nothing needs now.   swap_ffmpeg.py LIB"""
import importlib.util, re, shutil, subprocess, sys
from pathlib import Path
cv2 = Path(importlib.util.find_spec("cv2").origin).parent
so, libs, ours = next(cv2.glob("cv2*.so")), cv2 / ".dylibs", Path(sys.argv[1])
run = lambda *a: subprocess.run([str(x) for x in a], check=True, capture_output=True, text=True).stdout
needs = lambda f: re.findall(r"^\t(\S+/([^/ ]+\.dylib)) \(compat", run("otool", "-L", f), re.M)
new = {}
for f in sorted(ours.glob("lib*.dylib")):
    if not f.is_symlink() and re.fullmatch(r"lib(av\w+|sw\w+)\.\d+\.\d+\.\d+\.dylib", f.name): new[f.name] = f
print("ours:", list(new)); short = {re.sub(r"(\.\d+)\.\d+\.\d+\.dylib$", r"\1.dylib", n): n for n in new}
for name, f in new.items():
    assert (libs / name).exists(), f"{name}: OpenCV's package has another version"
    (libs / name).unlink(); shutil.copy2(f, libs / name)
    change = [x for path, n in needs(libs / name) if n in short for x in ("-change", path, "@loader_path/" + short[n])]
    run("install_name_tool", "-id", "@loader_path/" + name, *change, libs / name); run("codesign", "--force", "--sign", "-", libs / name)
keep, todo = set(), [n for _, n in needs(so)]
while todo:
    name = todo.pop()
    if name not in keep and (libs / name).exists(): keep.add(name); todo += [n for _, n in needs(libs / name)]
gone = [f.name for f in libs.iterdir() if f.name not in keep]
for name in gone: (libs / name).unlink()
print("dropped", len(gone), "libraries; left:", {n: (libs / n).stat().st_size for n in sorted(keep)})
missing = {s for s in re.findall(r"external (_\w+) \(from lib(?:av(?!if)|sw)", run("nm", "-mu", so))} - {s for n in new if n in keep for s in re.findall(r" [TSD] (_\w+)", run("nm", "-gU", libs / n))}
print("asked for by cv2 and not there:", sorted(missing))
