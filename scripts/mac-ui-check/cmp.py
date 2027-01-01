# Testing branch only: which pictures differ between two folders, and where; both kept side by side.
import os, sys
from PIL import Image, ImageChops
a, b, out = sys.argv[1:4]
os.makedirs(out, exist_ok=True)
A, B, same, exact = set(os.listdir(a)), set(os.listdir(b)), 0, 0
print("only before", sorted(A - B)); print("only after", sorted(B - A))
for n in sorted(A & B):
    byte = open(f"{a}/{n}", "rb").read() == open(f"{b}/{n}", "rb").read()
    exact += byte
    if n.startswith("live") and "920x760" in n:
        print("normal window", n, "identical to the byte" if byte else "NOT identical")
    x, y = Image.open(f"{a}/{n}").convert("RGB"), Image.open(f"{b}/{n}").convert("RGB")
    box = "size" if x.size != y.size else ImageChops.difference(x, y).getbbox()
    if not box:
        same += 1
        continue
    print("differs", n, x.size, y.size, box)
    both = Image.new("RGB", (x.width + y.width + 20, max(x.height, y.height)), "white")
    both.paste(x, (0, 0)); both.paste(y, (x.width + 20, 0)); both.save(f"{out}/{n}")
print(same, "pictures the same in every pixel,", exact, "of them to the byte")
