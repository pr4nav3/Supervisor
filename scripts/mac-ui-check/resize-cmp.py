# Testing branch only: each picture after a resize against the one opened at that size.
import glob, os, sys
from collections import defaultdict
from PIL import Image, ImageChops
src, out = sys.argv[1:3]
os.makedirs(out, exist_ok=True)
sets = defaultdict(dict)
for path in glob.glob(f"{src}/*.png"):
    state, size, rest = os.path.basename(path)[:-4].split("__")
    way, page = rest.rsplit("-p", 1)
    sets[state, size].setdefault(way, {})[int(page)] = path
same = 0
for (state, size), ways in sorted(sets.items()):
    opened = ways.pop("opened", {})
    for way, pages in sorted(ways.items()):
        if len(pages) != len(opened):
            print(f"PICTURE {state} {way} {size}: {len(opened)} screenfuls opened there, {len(pages)} now")
        for n in sorted(set(pages) & set(opened)):
            a, b = Image.open(opened[n]).convert("RGB"), Image.open(pages[n]).convert("RGB")
            if a.size != b.size:
                box = f"size {a.size} {b.size}"
            else:
                diff = ImageChops.difference(a, b).convert("L").point(lambda v: 255 if v > 8 else 0)
                box = diff.getbbox()
            if not box:
                same += 1
                continue
            print(f"PICTURE {state} {way} {size} p{n}: {box}")
            both = Image.new("RGB", (a.width + b.width + 20, max(a.height, b.height)), "magenta")
            both.paste(a, (0, 0)); both.paste(b, (a.width + 20, 0)); both.save(f"{out}/{state}__{way}-p{n}.png")
print(f"PICTURES {same} the same")
