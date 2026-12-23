#!/usr/bin/env python3
"""Data for the second-stage phone verifier: candidate boxes from the worker's detector, and a label check.

  python verifier_data.py index [SETS]  candidate indexes into data/verify (train-held5.csv, test-*.csv); SETS from
                                   held desk proctval everyday train, all by default. Run it in ../../.venv-webcam
                                   for the worker's GPU path (DirectML); the train environment runs it on the CPU
  python verifier_data.py audit    out-of-fold DINOv2 scores of every training row (data/verify/oof-train-held5.csv)
                                   and contact sheets of the strongest disagreements (data/verify/sheets)
  python verifier_data.py everyday contact sheets of the everyday pictures the detector fires on at 0.24,
                                   and of the 70 loudest below it (data/verify/sheets/everyday-*.jpg)

The verifier sees what the app's detector proposes: webcam_worker/models/yolo26s.onnx (held-B round 1)
through detectors.UltralyticsYoloDetector, phone boxes at score 0.02 or more, the 3 highest per picture.
Index rows: image, x1..y2 (pixels of the original picture), label, source, group, kind, det, origin.

Training pool (train-held5.csv): the training split of data/held5, one copy per picture (the `_r` repeats
left out). Its files are hard links, so each one is traced to the original picture it was made from, and
the group (a 300-frame stretch of a video, or a photo) is the one dataset.py split by. Every labelled phone
box is a row (origin gt); a detector box is a phone when it overlaps a labelled phone at IoU > 0.4, left
out when the picture has a phone it does not match, and a negative on a picture with no phone.

Test sets (test-held, -desk, -proctval, -everyday) are labelled per picture, not per box: every candidate
row carries the picture's label, and a picture with no candidate keeps one row with a blank box, so a
picture is scored by its best candidate. Never train on them.

The crop (the one definition, production must match): a square around the box centre, side
max(w, h, 24) * SCALE, resized to SIZE with cv2.warpAffine, border (114, 114, 114).
"""

from __future__ import annotations

import csv
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
OUT = DATA / "verify"
MODEL = HERE.parent / "models" / "yolo26s.onnx"
CAND_SCORE, TOP = 0.02, 3
SCALE, SIZE = 1.8, 224
FIELDS = ["image", "x1", "y1", "x2", "y2", "label", "source", "group", "kind", "det", "origin"]
PHONE = 67
PROCT = "online-proctoring-system-x27ou"

sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from dataset import COCO_NAMES  # noqa: E402


def log(*parts: object) -> None:
    print(*parts, file=sys.stderr, flush=True)


def crop(img: np.ndarray, box, scale: float = SCALE, size: int = SIZE) -> np.ndarray:
    x1, y1, x2, y2 = box
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    side = max(x2 - x1, y2 - y1, 24) * scale
    m = np.float32([[size / side, 0, size / 2 - cx * size / side], [0, size / side, size / 2 - cy * size / side]])
    return cv2.warpAffine(img, m, (size, size), flags=cv2.INTER_AREA if side > size else cv2.INTER_CUBIC,
                          borderValue=(114, 114, 114))


def iou(a, b) -> float:
    inter = max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    return inter / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter + 1e-9)


def stretch_group(project: str, name: str) -> str:
    """dataset.roboflow_items' group: a 300-frame stretch of a video, or the original picture."""
    original = re.sub(r"_(jpg|jpeg|png)\.rf\.[0-9a-f]+$", "", Path(name).stem)
    frame = re.match(r"^(.*)_mp4-(\d+)$", original)
    return f"{project}:" + (f"{frame.group(1)}:{int(frame.group(2)) // 300}" if frame else original)


# ---------------------------------------------------------------- index


def detector():
    """The worker's GPU path (DirectML) where this onnxruntime has it, as in the worker's own environment
    (.venv-webcam); the train environment's onnxruntime is CPU only."""
    import onnxruntime

    from detectors import GPU_PROVIDERS, UltralyticsYoloDetector

    gpu = GPU_PROVIDERS.get(sys.platform, ("",))[0] in onnxruntime.get_available_providers()
    return UltralyticsYoloDetector(MODEL, phone_score=CAND_SCORE, person_score=1.01, threads=4,
                                   device="gpu" if gpu else "cpu")


def candidates(det, img: np.ndarray) -> list[tuple]:
    boxes = sorted((b for b in det.detect(img) if b.class_id == PHONE), key=lambda b: -b.score)[:TOP]
    return [(b.x, b.y, b.x + b.w, b.y + b.h, b.score) for b in boxes]


def origins() -> dict[int, dict]:
    """File id (hard links share it) of every picture held5 can have come from, with its source and group."""
    out = {}

    def add(path: Path, **info) -> None:
        try:
            out[os.stat(path).st_ino] = info
        except OSError:
            pass

    for p in (DATA / "unstretched" / PROCT).iterdir():
        add(p, source="proctoring", group=stretch_group(PROCT, p.name), kind="")
    for split in ("validation", "test"):
        for p in (DATA / "raw" / "oi" / split).glob("*.jpg"):
            add(p, source="openimages", group=f"oi:{p.stem}", kind="")
    for p in (DATA / "raw" / "coco" / "train2017").glob("*.jpg"):
        add(p, source="coco", group=f"coco:{int(p.stem)}", kind="")
    for it in json.loads((DATA / "heldtrain" / "items.json").read_text()):
        add(Path(it["path"]), source=f"held-{it['source']}", group=f"held:{it['group']}", kind=it["kind"])
    return out


def yolo_boxes(label: Path, w: int, h: int) -> list[tuple]:
    out = []
    for line in label.read_text().splitlines() if label.is_file() else []:
        c, x, y, bw, bh = line.split()
        x, y, bw, bh = float(x) * w, float(y) * h, float(bw) * w, float(bh) * h
        out.append((int(c), x - bw / 2, y - bh / 2, x + bw / 2, y + bh / 2))
    return out


def fmt(rows: list[dict]) -> list[dict]:
    for r in rows:
        for k in ("x1", "y1", "x2", "y2"):
            r[k] = "" if r[k] == "" else f"{r[k]:.1f}"
        r["det"] = "" if r["det"] == "" else f"{r['det']:.4f}"
    return rows


def write(path: Path, rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, FIELDS)
        writer.writeheader()
        writer.writerows(fmt(rows))


def train_rows(det) -> tuple[list[dict], Counter]:
    known = origins()
    img_dir, lbl_dir = DATA / "held5" / "images" / "train", DATA / "held5" / "labels" / "train"
    rows, skipped = [], Counter()
    files = [f for f in sorted(img_dir.iterdir()) if not re.search(r"_r\d+$", f.stem)]
    for n, f in enumerate(files):
        if n % 1000 == 0:
            log(f"  train {n}/{len(files)}")
        info = known.get(os.stat(f).st_ino)
        if info is None:
            skipped["no original found"] += 1
            continue
        img = cv2.imread(str(f))
        h, w = img.shape[:2]
        labelled = yolo_boxes(lbl_dir / (f.stem + ".txt"), w, h)
        phones = [b[1:] for b in labelled if b[0] == PHONE]
        others = [b for b in labelled if b[0] not in (PHONE, 0)]  # what a false phone sits on (people aside)
        base = {"image": str(f), "source": info["source"], "group": info["group"]}
        for g in phones:
            rows.append({**base, "x1": g[0], "y1": g[1], "x2": g[2], "y2": g[3], "label": 1, "kind": "phone",
                         "det": "", "origin": "gt"})
        for x1, y1, x2, y2, score in candidates(det, img):
            box = (x1, y1, x2, y2)
            if phones:
                if max(iou(box, g) for g in phones) <= 0.4:
                    skipped["detector box off the labelled phone"] += 1
                    continue
                label, kind = 1, "phone"
            else:
                label, kind = 0, info["kind"]
                if not kind or kind == "other":
                    over = max(others, key=lambda o: iou(box, o[1:]), default=None)
                    kind = COCO_NAMES[over[0]] if over and iou(box, over[1:]) > 0.3 else (kind or "background")
            rows.append({**base, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "label": label, "kind": kind,
                         "det": score, "origin": "detector"})
    return rows, skipped


def test_sets() -> dict[str, list[dict]]:
    """Each test picture with its label, source, group and kind."""
    sets = {}
    rows = list(csv.DictReader((DATA / "held" / "labels.csv").open(encoding="utf-8")))
    sets["held"] = [{"image": str(DATA / "held" / "images" / r["image"]), "label": int(r["phone"]), "source": r["source"],
                     "group": stretch_group(*r["origin"].split("/", 1)) if "/" in r["origin"] else r["origin"],
                     "kind": r["kind"]} for r in rows]
    rows = list(csv.DictReader((DATA / "test" / "desk" / "labels.csv").open(encoding="utf-8")))
    sets["desk"] = [{"image": str(DATA / "test" / "desk" / "images" / r["image"]), "label": int(r["phone"]),
                     "source": "laptop-and-phone", "group": "laptop-and-phone:video",
                     "kind": "phone" if r["phone"] == "1" else "none"} for r in rows]
    proct = {os.stat(p).st_ino: stretch_group(PROCT, p.name) for p in (DATA / "unstretched" / PROCT).iterdir()}
    rows = list(csv.DictReader((DATA / "sets" / "proctval" / "labels.csv").open(encoding="utf-8")))
    sets["proctval"] = []
    for r in rows:
        path = DATA / "sets" / "proctval" / "images" / r["image"]
        sets["proctval"].append({"image": str(path), "label": int(r["phone"]), "source": "proctoring",
                                 "group": proct.get(os.stat(path).st_ino, "proctoring:?"), "kind": r["kind"]})
    rows = list(csv.DictReader((DATA / "everyday" / "labels.csv").open(encoding="utf-8")))
    sets["everyday"] = [{"image": str(DATA / "everyday" / "images" / r["image"]), "label": int(r["phone"]),
                         "source": f"openimages-{r['split']}", "group": f"oi:{Path(r['image']).stem}", "kind": r["kind"]}
                        for r in rows]
    return sets


def index(only: list[str]) -> None:
    """Every set, or only the ones named (held desk proctval everyday train); appends to index.log."""
    OUT.mkdir(parents=True, exist_ok=True)
    det = detector()
    report = [f"{time.strftime('%Y-%m-%d %H:%M')} detector {MODEL.name} on {det.provider}, "
              f"phone boxes >= {CAND_SCORE}, top {TOP} a picture"]
    for name, items in test_sets().items():
        if only and name not in only:
            continue
        start, rows = time.time(), []
        for n, it in enumerate(items):
            if n % 500 == 0:
                log(f"  {name} {n}/{len(items)}")
            found = candidates(det, cv2.imread(it["image"]))
            for x1, y1, x2, y2, score in found:
                rows.append({**it, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "det": score, "origin": "detector"})
            if not found:
                rows.append({**it, "x1": "", "y1": "", "x2": "", "y2": "", "det": "", "origin": "detector"})
        write(OUT / f"test-{name}.csv", rows)
        pictures = Counter(it["label"] for it in items)
        boxes = Counter(r["label"] for r in rows if r["det"] != "")
        report.append(f"test-{name}: {len(items)} pictures ({pictures[1]} phone, {pictures[0]} not), "
                      f"{sum(boxes.values())} candidate boxes ({boxes[1]} on phone pictures, {boxes[0]} on others), "
                      f"{sum(1 for r in rows if r['det'] == '')} pictures with none; {time.time() - start:.0f} s")
        log(report[-1])
    if only and "train" not in only:
        with (OUT / "index.log").open("a", encoding="utf-8") as fh:
            fh.write("\n".join(report) + "\n")
        return
    start = time.time()
    rows, skipped = train_rows(det)
    write(OUT / "train-held5.csv", rows)
    report.append(f"train-held5: {len({r['image'] for r in rows})} pictures with a row, {len(rows)} rows; "
                  f"{time.time() - start:.0f} s; left out: {dict(skipped)}")
    table = defaultdict(Counter)
    for r in rows:
        table[r["source"]][(r["label"], r["origin"])] += 1
    report.append(f"{'source':34} {'phone gt':>9} {'phone det':>10} {'not phone':>10} {'groups':>7}")
    groups = defaultdict(set)
    for r in rows:
        groups[r["source"]].add(r["group"])
    for s in sorted(table):
        c = table[s]
        report.append(f"{s:34} {c[(1, 'gt')]:9} {c[(1, 'detector')]:10} {c[(0, 'detector')]:10} {len(groups[s]):7}")
    kinds = Counter(r["kind"] for r in rows if r["label"] == 0)
    report.append("negative kinds: " + ", ".join(f"{k} {v}" for k, v in kinds.most_common(30)))
    with (OUT / "index.log").open("a", encoding="utf-8") as fh:
        fh.write("\n".join(report) + "\n")
    print("\n".join(report))


# ---------------------------------------------------------------- label check


def read(path: Path) -> list[dict]:
    return list(csv.DictReader(path.open(encoding="utf-8")))


def box_of(r: dict) -> tuple:
    return tuple(float(r[k]) for k in ("x1", "y1", "x2", "y2"))


def features(rows: list[dict], scale: float = SCALE, size: int = SIZE):
    """Frozen DINOv2 ViT-S/14 class token of each row's crop (cached hub repo and weights, no network)."""
    import torch

    torch.set_num_threads(4)
    hub = Path(torch.hub.get_dir()) / "facebookresearch_dinov2_main"
    net = torch.hub.load(str(hub), "dinov2_vits14", source="local").cuda().eval().half()
    mean = torch.tensor([0.485, 0.456, 0.406], device="cuda").view(1, 3, 1, 1).half()
    std = torch.tensor([0.229, 0.224, 0.225], device="cuda").view(1, 3, 1, 1).half()
    by_image = defaultdict(list)
    for i, r in enumerate(rows):
        by_image[r["image"]].append(i)
    out = np.zeros((len(rows), net.embed_dim), np.float32)
    batch, idx = [], []

    def flush() -> None:
        with torch.no_grad():
            x = torch.from_numpy(np.stack(batch)).cuda().permute(0, 3, 1, 2).half() / 255
            out[idx] = net((x - mean) / std).float().cpu().numpy()
        batch.clear()
        idx.clear()

    for n, (image, members) in enumerate(by_image.items()):
        if n % 2000 == 0:
            log(f"  features {n}/{len(by_image)} pictures")
        img = cv2.imread(image)
        for i in members:
            batch.append(np.ascontiguousarray(crop(img, box_of(rows[i]), scale, size)[:, :, ::-1]))
            idx.append(i)
        if len(batch) >= 128:
            flush()
    if batch:
        flush()
    return out


def group_folds(groups: list[str], k: int = 5) -> np.ndarray:
    """GroupKFold as scikit-learn does it: the largest groups first, each into the fold with fewest rows."""
    sizes = Counter(groups)
    fold_of, load = {}, [0] * k
    for g, s in sorted(sizes.items(), key=lambda gs: (-gs[1], gs[0])):
        f = load.index(min(load))
        fold_of[g] = f
        load[f] += s
    return np.array([fold_of[g] for g in groups])


def logistic(x, y, wd: float = 1e-2):
    """Class-balanced L2 logistic regression by LBFGS on the GPU; returns (w, b)."""
    import torch

    x, y = torch.tensor(x, device="cuda"), torch.tensor(y, device="cuda").float()
    w = torch.zeros(x.shape[1] + 1, device="cuda", requires_grad=True)
    pos_weight = (y == 0).sum() / (y == 1).sum()
    opt = torch.optim.LBFGS([w], max_iter=200, line_search_fn="strong_wolfe")

    def loss():
        opt.zero_grad()
        value = torch.nn.functional.binary_cross_entropy_with_logits(x @ w[:-1] + w[-1], y, pos_weight=pos_weight)
        value = value + wd * (w[:-1] ** 2).sum()
        value.backward()
        return value

    opt.step(loss)
    w = w.detach().cpu().numpy()
    return w[:-1], w[-1]


def sheet(rows: list[dict], picks: list[int], scores: np.ndarray, path: Path, start: int) -> None:
    """20 tiles (5 x 4): a wide crop (3x the box) with the box drawn, numbered start.. for the labelfix notes."""
    tiles = []
    for n, i in enumerate(picks):
        r, img = rows[i], cv2.imread(rows[i]["image"])
        x1, y1, x2, y2 = box_of(r)
        t = 256
        side = max(x2 - x1, y2 - y1, 24) * 3.0
        s = t / side
        tile = crop(img, (x1, y1, x2, y2), 3.0, t)
        cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
        p1 = (int(t / 2 + (x1 - cx) * s), int(t / 2 + (y1 - cy) * s))
        p2 = (int(t / 2 + (x2 - cx) * s), int(t / 2 + (y2 - cy) * s))
        cv2.rectangle(tile, p1, p2, (0, 255, 0), 1)
        text = f"{start + n} {r['source'][:16]} {scores[i]:.2f}"
        cv2.rectangle(tile, (0, 0), (t, 16), (0, 0, 0), -1)
        cv2.putText(tile, text, (2, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (255, 255, 255), 1)
        tiles.append(tile)
    while len(tiles) % 5:
        tiles.append(np.zeros_like(tiles[0]))
    cv2.imwrite(str(path), np.vstack([np.hstack(tiles[i:i + 5]) for i in range(0, len(tiles), 5)]),
                [cv2.IMWRITE_JPEG_QUALITY, 90])


def audit(more: int = 100) -> None:
    rows = read(OUT / "train-held5.csv")
    start = time.time()
    cache = OUT / f"feats-train-held5-s{SCALE}-{SIZE}.npy"
    if cache.is_file() and np.load(cache, mmap_mode="r").shape[0] == len(rows):
        feats = np.load(cache)
    else:
        feats = features(rows)
        np.save(cache, feats)
    log(f"features {feats.shape} in {time.time() - start:.0f} s")
    y = np.array([int(r["label"]) for r in rows])
    fold = group_folds([r["group"] for r in rows])
    p = np.zeros(len(rows))
    for k in range(5):
        tr = fold != k
        mu, sd = feats[tr].mean(0), feats[tr].std(0) + 1e-6
        w, b = logistic((feats[tr] - mu) / sd, y[tr])
        p[~tr] = 1 / (1 + np.exp(-(((feats[~tr] - mu) / sd) @ w + b)))
        log(f"  fold {k}: {(~tr).sum()} rows, {len(set(r['group'] for r, f in zip(rows, fold) if f == k))} groups")
    with (OUT / "oof-train-held5.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["row", "image", "x1", "y1", "x2", "y2", "label", "source", "fold", "p"])
        for i, r in enumerate(rows):
            writer.writerow([i, r["image"], r["x1"], r["y1"], r["x2"], r["y2"], r["label"], r["source"], fold[i], f"{p[i]:.4f}"])
    print(f"{'source':34} {'phones':>7} {'p<0.1':>6} {'negs':>6} {'p>0.9':>6}")
    for s in sorted({r["source"] for r in rows}):
        a = np.array([r["source"] == s for r in rows])
        print(f"{s:34} {(a & (y == 1)).sum():7} {(a & (y == 1) & (p < 0.1)).sum():6} "
              f"{(a & (y == 0)).sum():6} {(a & (y == 0) & (p > 0.9)).sum():6}")

    def worst(label: int, sign: int) -> list[int]:
        seen, out = set(), []
        for i in np.argsort(sign * p):
            if y[i] == label and rows[i]["image"] not in seen:
                seen.add(rows[i]["image"])
                out.append(int(i))
            if len(out) == more:
                break
        return out

    sheets = OUT / "sheets"
    sheets.mkdir(exist_ok=True)
    for name, picks in (("phones", worst(1, 1)), ("negs", worst(0, -1))):
        with (sheets / f"audit-{name}.csv").open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(["n", "row", "image", "x1", "y1", "x2", "y2", "label", "source", "kind", "p"])
            for n, i in enumerate(picks):
                r = rows[i]
                writer.writerow([n, i, r["image"], r["x1"], r["y1"], r["x2"], r["y2"], r["label"], r["source"], r["kind"], f"{p[i]:.3f}"])
        for s in range(0, len(picks), 20):
            sheet(rows, picks[s:s + 20], p, sheets / f"audit-{name}-{s // 20:02d}.jpg", s)


# ---------------------------------------------------------------- everyday


def everyday(threshold: float = 0.24, loudest: int = 70) -> None:
    rows = [r for r in read(OUT / "test-everyday.csv") if r["det"]]
    best = {}
    for i, r in enumerate(rows):
        if r["image"] not in best or float(r["det"]) > float(rows[best[r["image"]]]["det"]):
            best[r["image"]] = i
    order = sorted(best.values(), key=lambda i: -float(rows[i]["det"]))
    fire = [i for i in order if float(rows[i]["det"]) >= threshold]
    picks = fire + [i for i in order if float(rows[i]["det"]) < threshold][:loudest]
    print(f"everyday: {len(fire)} pictures fire at {threshold}; sheets of those and the {loudest} loudest below")
    scores = np.array([float(r["det"]) for r in rows])
    with (OUT / "sheets" / "everyday.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["n", "image", "kind", "det"])
        for n, i in enumerate(picks):
            writer.writerow([n, Path(rows[i]["image"]).name, rows[i]["kind"], rows[i]["det"]])
    for s in range(0, len(picks), 20):
        whole_sheet(rows, picks[s:s + 20], scores, OUT / "sheets" / f"everyday-{s // 20:02d}.jpg", s)


def whole_sheet(rows: list[dict], picks: list[int], scores: np.ndarray, path: Path, start: int) -> None:
    """Whole pictures (a screen or poster with a phone on it shows only at full view), the best box drawn."""
    tiles, t = [], 320
    for n, i in enumerate(picks):
        img = cv2.imread(rows[i]["image"])
        x1, y1, x2, y2 = (int(v) for v in box_of(rows[i]))
        cv2.rectangle(img, (x1, y1), (x2, y2), (0, 255, 0), max(2, img.shape[1] // 300))
        s = t / max(img.shape[:2])
        img = cv2.resize(img, (int(img.shape[1] * s), int(img.shape[0] * s)), interpolation=cv2.INTER_AREA)
        tile = np.full((t, t, 3), 40, np.uint8)
        tile[:img.shape[0], :img.shape[1]] = img
        cv2.rectangle(tile, (0, 0), (t, 16), (0, 0, 0), -1)
        cv2.putText(tile, f"{start + n} {rows[i]['kind'][:14]} {scores[i]:.2f}", (2, 12), cv2.FONT_HERSHEY_SIMPLEX,
                    0.42, (255, 255, 255), 1)
        tiles.append(tile)
    while len(tiles) % 5:
        tiles.append(np.zeros_like(tiles[0]))
    cv2.imwrite(str(path), np.vstack([np.hstack(tiles[i:i + 5]) for i in range(0, len(tiles), 5)]),
                [cv2.IMWRITE_JPEG_QUALITY, 90])


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "index":
        index(sys.argv[2:])
    elif cmd == "audit":
        audit()
    elif cmd == "everyday":
        everyday()
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
