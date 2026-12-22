#!/usr/bin/env python3
"""Why does a held object (a pen) read as a phone? Scores image sets the way the worker does and
keeps, for every picture, the anchors with the highest phone score before NMS, with all 80 class
scores, so decoder rules can be judged afterwards. Run in .venv-train.

  python heldscore.py build-interim                 data/sets/interim: COCO val people holding a look-alike, or a phone
  python heldscore.py build-proct                   data/sets/proctval: the proctoring validation frames
  python heldscore.py export-teacher                data/yolo26x.onnx, exported like `train.py export`
  python heldscore.py score SET NAME MODEL.onnx [centre]  data/results/held/SET-NAME.npz
  python heldscore.py report                        tables over every scored set and model

A set is a folder with images/ and labels.csv (image, phone, kind, ...). SET is a folder path.
`centre` pads the picture on all sides as Ultralytics does, instead of the worker's bottom/right.
"""

from __future__ import annotations

import csv
import json
import os
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from detectors import CELL_PHONE_CLASS, INPUT_SIZE, PERSON_CLASS, create_session, letterbox  # noqa: E402
from dataset import COCO_NAMES  # noqa: E402

DATA = HERE / "data"
OUT = DATA / "results" / "held"
K = 10  # anchors kept per picture, by phone score
OTHER = [c for c in range(80) if c not in (PERSON_CLASS, CELL_PHONE_CLASS)]
NAMED = {"shipped": 0.36, "stock": 0.15, "teacher": 0.15}  # each model's own threshold in the app
MARGINS = [None, 0.0, 0.05, 0.1, 0.2]  # None: the worker's rule, phone column alone
ASPECTS = [2.5, 3.0, 4.0]  # shape prior: the box's long side at most this many times its short side


def read_set(root: Path) -> list[dict]:
    return list(csv.DictReader((root / "labels.csv").open(encoding="utf-8")))


def link(src: Path, dest: Path) -> None:
    if not dest.exists():
        try:
            os.link(src, dest)
        except OSError:
            dest.write_bytes(src.read_bytes())


def write_set(root: Path, rows: list[tuple[Path, int, str]]) -> None:
    (root / "images").mkdir(parents=True, exist_ok=True)
    with (root / "labels.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["image", "phone", "kind"])
        for src, phone, kind in rows:
            link(src, root / "images" / src.name)
            w.writerow([src.name, phone, kind])


def build_interim() -> None:
    """COCO val: a person with a small look-alike touching their box and no phone in the photo, and
    people with a phone touching their box."""
    coco = json.loads((DATA / "raw" / "coco" / "annotations" / "instances_val2017.json").read_text())
    names = {c["id"]: c["name"] for c in coco["categories"]}
    looks = {"remote", "toothbrush", "scissors", "cup", "knife", "spoon", "fork"}
    by_img = defaultdict(list)
    for a in coco["annotations"]:
        if not a.get("iscrowd"):
            by_img[a["image_id"]].append((names[a["category_id"]], a["bbox"]))
    files = {i["id"]: i["file_name"] for i in coco["images"]}
    del coco

    def touches(a, b):
        return min(a[0] + a[2], b[0] + b[2]) > max(a[0], b[0]) and min(a[1] + a[3], b[1] + b[3]) > max(a[1], b[1])

    def held(anns, wanted):
        people = [b for n, b in anns if n == "person"]
        for n, b in anns:
            if n in wanted and any(touches(b, p) and b[2] * b[3] < 0.15 * p[2] * p[3] for p in people):
                return n
        return None

    neg, pos = [], []
    for i, anns in sorted(by_img.items()):
        kinds = {n for n, _ in anns}
        if "cell phone" in kinds:
            if held(anns, {"cell phone"}):
                pos.append((i, 1, "phone"))
        elif (k := held(anns, looks)):
            neg.append((i, 0, k))
    rng = random.Random(7)
    rows = rng.sample(neg, min(200, len(neg))) + rng.sample(pos, min(200, len(pos)))
    write_set(DATA / "sets" / "interim", [(DATA / "raw" / "coco" / "val2017" / files[i], p, k) for i, p, k in rows])
    print(f"interim: {len(neg)} look-alike and {len(pos)} phone photos found;", Counter(k for _, _, k in rows))


def build_proct() -> None:
    rows = []
    for img in sorted((DATA / "yolo" / "images" / "val").glob("online-proct*")):
        lines = (DATA / "yolo" / "labels" / "val" / (img.stem + ".txt")).read_text().split("\n")
        phone = int(any(line.split()[:1] == [str(CELL_PHONE_CLASS)] for line in lines))
        rows.append((img, phone, "phone" if phone else "none"))
    write_set(DATA / "sets" / "proctval", rows)
    print(f"proctval: {len(rows)} frames, {sum(r[1] for r in rows)} with a phone")


def export_teacher() -> None:
    from ultralytics import YOLO

    os.chdir(DATA)
    print(YOLO(str(DATA / "yolo26x.pt")).export(format="onnx", imgsz=640, simplify=True, device="cpu"))


def run(session, name: str, bgr: np.ndarray, centre: bool) -> np.ndarray:
    """The worker's detect() up to NMS. Returns the K anchors with the highest phone score among
    boxes the worker keeps (8 px or more after clipping): x1 y1 x2 y2 in picture pixels, 80 scores."""
    height, width = bgr.shape[:2]
    if centre:
        scale = min(INPUT_SIZE / height, INPUT_SIZE / width)
        nw, nh = int(round(width * scale)), int(round(height * scale))
        left, top = round((INPUT_SIZE - nw) / 2 - 0.1), round((INPUT_SIZE - nh) / 2 - 0.1)
        padded = np.full((INPUT_SIZE, INPUT_SIZE, 3), 114, np.uint8)
        padded[top:top + nh, left:left + nw] = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
    else:
        padded, scale = letterbox(bgr, INPUT_SIZE)
        left = top = 0
    rgb = padded[:, :, ::-1].astype(np.float32) / 255.0
    blob = np.ascontiguousarray(np.transpose(rgb, (2, 0, 1))[None])
    preds = session.run(None, {name: blob})[0][0].T
    cx, cy, w, h = (preds[:, i] for i in range(4))
    x1 = np.clip((cx - w / 2 - left) / scale, 0, width - 1)
    y1 = np.clip((cy - h / 2 - top) / scale, 0, height - 1)
    x2 = np.minimum((cx + w / 2 - left) / scale, width)
    y2 = np.minimum((cy + h / 2 - top) / scale, height)
    phone = np.where((x2 - x1 >= 8) & (y2 - y1 >= 8), preds[:, 4 + CELL_PHONE_CLASS], -1.0)
    order = np.argsort(-phone)[:K]
    return np.concatenate([np.stack([x1, y1, x2, y2], 1)[order], preds[order, 4:]], 1).astype(np.float32)


def score(set_dir: Path, name: str, onnx: Path, centre: bool) -> None:
    session = create_session(onnx, "cpu", int(os.environ.get("THREADS", "4")))
    input_name = session.get_inputs()[0].name
    rows = read_set(set_dir)
    tops, sizes = [], []
    for n, r in enumerate(rows):
        bgr = cv2.imread(str(set_dir / "images" / r["image"]))
        tops.append(run(session, input_name, bgr, centre))
        sizes.append(bgr.shape[:2])
        if n % 200 == 0:
            print(f"{name} {set_dir.name}: {n}/{len(rows)}", flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(OUT / f"{set_dir.name}-{name}{'-centre' if centre else ''}.npz", top=np.stack(tops),
                        hw=np.array(sizes), phone=np.array([int(r["phone"]) for r in rows]),
                        kind=np.array([r["kind"] or ("phone" if r["phone"] == "1" else "none") for r in rows]),
                        image=np.array([r["image"] for r in rows]))


# ---- report ----

def load(set_name: str, model: str) -> dict | None:
    f = OUT / f"{set_name}-{model}.npz"
    if not f.is_file():
        return None
    z = np.load(f)
    top = z["top"]
    phone = top[:, :, 4 + CELL_PHONE_CLASS]
    runner = top[:, :, 4:][:, :, OTHER].max(2)
    w, h = top[:, :, 2] - top[:, :, 0], top[:, :, 3] - top[:, :, 1]
    return {"top": top, "phone": phone, "margin": phone - runner, "aspect": np.maximum(w, h) / np.maximum(np.minimum(w, h), 1), "truth": z["phone"], "kind": z["kind"],
            "hw": z["hw"], "image": z["image"]}


def alarms(d: dict, t: float, m: float | None, aspect: float | None = None) -> np.ndarray:
    ok = d["phone"] >= t
    if m is not None:
        ok &= d["margin"] >= m - 1e-9
    if aspect is not None:
        ok &= d["aspect"] <= aspect
    return ok.any(1)


def matched(d: dict, budget: int) -> float:
    neg = d["truth"] == 0
    return next(t for t in np.round(np.arange(0.05, 0.96, 0.01), 2) if alarms(d, t, None)[neg].sum() <= budget)


def pct(a, b) -> str:
    return f"{a}/{b} ({100 * a / b:.1f} %)" if b else "-"


def report() -> None:
    sets = sorted({f.stem.split("-")[0] for f in OUT.glob("*.npz")}, key=lambda s: ["desk", "proctval", "interim", "held"].index(s) if s in ("desk", "proctval", "interim", "held") else 9)
    models = ["shipped", "stock", "teacher"]
    desk = {m: load("desk", m) for m in models}
    budget = int(alarms(desk["stock"], 0.15, None)[desk["stock"]["truth"] == 0].sum())
    thr = {m: {"own": NAMED[m], "matched": matched(desk[m], budget)} for m in models if desk[m] is not None}
    print(f"Desk no-phone false alarms of stock at 0.15: {budget}. Matched thresholds:",
          {m: t["matched"] for m, t in thr.items()})

    for s in sets:
        print(f"\n## {s}\n")
        data = {m: load(s, m) for m in models}
        kinds = sorted(set(next(d for d in data.values() if d is not None)["kind"]), key=lambda k: (k == "phone", k))
        print("| model @ threshold | " + " | ".join(kinds) + " |\n|---|" + "---|" * len(kinds))
        for m, d in data.items():
            if d is None:
                continue
            for label, t in thr[m].items():
                a = alarms(d, t, None)
                cells = [pct(int(a[d["kind"] == k].sum()), int((d["kind"] == k).sum())) for k in kinds]
                print(f"| {m} @ {t} ({label}) | " + " | ".join(cells) + " |")
        centred = load(s, "shipped-centre")
        if centred is not None and data["shipped"] is not None:
            a, b = data["shipped"]["phone"][:, 0], centred["phone"][:, 0]
            t = NAMED["shipped"]
            print(f"\nShipped, worker padding vs centred padding: max phone score mean abs diff {np.abs(a - b).mean():.4f}, "
                  f"p95 {np.percentile(np.abs(a - b), 95):.4f}; frames over {t}: {(a >= t).sum()} vs {(b >= t).sum()}, "
                  f"crossing {((a >= t) != (b >= t)).sum()} ({((a >= t) & (b < t)).sum()} only worker, {((b >= t) & (a < t)).sum()} only centred)")
        print("\nDecoder rules (phone needs threshold AND beat best other non-person class by margin):\n")
        print("| model @ t | rule | phones caught | false alarms (no phone) |\n|---|---|---|---|")
        for m, d in data.items():
            if d is None:
                continue
            pos, neg = d["truth"] == 1, d["truth"] == 0
            pens = np.isin(d["kind"], ["pen", "pencil", "marker"])
            for label, t in thr[m].items():
                for rule, a in [("phone column only" if mg is None else f"margin {mg}", alarms(d, t, mg)) for mg in MARGINS] + \
                               [(f"box aspect <= {asp}", alarms(d, t, None, asp)) for asp in ASPECTS]:
                    print(f"| {m} @ {t} ({label}) | {rule} | {pct(int(a[pos].sum()), int(pos.sum()))} | "
                          f"{pct(int(a[neg].sum()), int(neg.sum()))}" + (f"; pens {pct(int(a[pens].sum()), int(pens.sum()))}" if pens.any() else "") + " |")
        # The top phone anchor on pens and look-alikes: what else the model thinks it is, and its shape.
        for m, d in data.items():
            if d is None:
                continue
            groups = [k for k in kinds if k in ("pen", "pencil", "marker", "remote", "toothbrush", "knife", "spoon", "fork", "scissors", "cup", "none")]
            for k in groups + ["phone"]:
                sel = d["kind"] == k
                if not sel.any():
                    continue
                top = d["top"][sel, 0]
                scores = top[:, 4:]
                ph = scores[:, CELL_PHONE_CLASS]
                best = Counter(COCO_NAMES[c] for c in scores.argmax(1))
                runner_cls = np.array(OTHER)[scores[:, OTHER].argmax(1)]
                margin = ph - scores[:, OTHER].max(1)
                w, h = top[:, 2] - top[:, 0], top[:, 3] - top[:, 1]
                aspect = np.maximum(w, h) / np.maximum(np.minimum(w, h), 1)
                size = np.maximum(w, h) / d["hw"][sel].max(1)
                hot = ph >= 0.15
                q = lambda v: "/".join(f"{x:.2f}" for x in np.percentile(v, [10, 50, 90])) if len(v) else "-"
                print(f"\n{m} {s} kind={k} n={sel.sum()}: top phone score p10/50/90 {q(ph)}; over 0.15: {hot.sum()}; "
                      f"best class {dict(best.most_common(4))}; runner-up {dict(Counter(COCO_NAMES[c] for c in runner_cls).most_common(4))}; "
                      f"margin p10/50/90 {q(margin)} (over 0.15: {q(margin[hot])}); aspect {q(aspect)} (over 0.15: {q(aspect[hot])}); "
                      f"long side / picture {q(size)} (over 0.15: {q(size[hot])})")


def main() -> int:
    a = sys.argv[1:]
    if a == ["build-interim"]:
        build_interim()
    elif a == ["build-proct"]:
        build_proct()
    elif a == ["export-teacher"]:
        export_teacher()
    elif len(a) in (4, 5) and a[0] == "score":
        score(Path(a[1]), a[2], Path(a[3]), a[4:] == ["centre"])
    elif a == ["report"]:
        report()
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
