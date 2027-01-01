#!/usr/bin/env python3
"""A fresh test set for the phone detector and its verifier, from sources used nowhere else.

The held set and the desk video have been looked at many times, so the final candidate is judged on
pictures no run has seen: a person at a desk or laptop, front camera, about half with a phone in the
hand or on the desk and half without (empty hands and look-alikes: pens, mugs, combs, cigarettes...).

  python verifier_fresh.py fetch     the Roboflow sets below into data/raw/fresh-rf
  python verifier_fresh.py hashes    ahash of every picture already used (data/fresh/used-hashes.npy)
  python verifier_fresh.py pick      a few frames per session, none near a used picture (fresh/picks.json)
  python verifier_fresh.py sheets    contact sheets of the picks with the source's boxes (fresh/sheets)
  (the eye check: every sheet looked at, verdicts in fresh/review.csv: id,phone,kind,note, phone blank =
   dropped; phones the source left unboxed boxed in fresh/boxes.csv from the yolo26x teacher's
   proposals, each checked by eye)
  python verifier_fresh.py build     fresh/images, fresh/labels.csv, fresh/SOURCES.md
  python verifier_fresh.py cands     detector candidates into data/verify/test-fresh.csv

The labels are the eye check's, not the sources': the sources miss bystanders' phones and phones on the
desk, and now and then box a book, a TV or a face as a phone. On a phone picture only the source's phone
boxes and fresh/boxes.csv count as phones; on a picture judged phone-free none do.

Every source is checked against what is already used: none of these projects is in dataset.py or
held.py, and each pick more than NEAR bits of 256 (ahash, as dataset.dedupe) from every picture under
data/ (training sets, held and desk tests, Roboflow / Open Images / COCO caches), or, when nearer,
not correlated with that picture at 64x64 (ahash alone matches unrelated flat or letterboxed frames).
"""

from __future__ import annotations

import csv
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # run with -I: only this folder's code
import held
from dataset import DATA, RAW, ahash, log

FRESH_RF = RAW / "fresh-rf"
FRESH = DATA / "fresh"
NEAR = 20  # ahash bits of 256 under which two pictures count as the same picture

# Roboflow (workspace, project, licence), licences read through the API on 2026-12-23.
ROBOFLOW = [
    ("t3nt", "faceandobjectdetection", "CC BY 4.0"),
    ("person-phone", "personandphone", "CC BY 4.0"),
    ("mobile-dataset-1", "gadget-detection-ce0np", "CC BY 4.0"),
    ("ir-annotations", "webcam-smoking", "CC BY 4.0"),
    ("nhn-dng-vt-th", "online-exam-proctoring-wjh05", "CC BY 4.0"),
    ("cheating-5uhhn", "cheating-faalb", "CC BY 4.0"),
    ("rando-z51vm", "exam-proctoring-zewbp", "CC BY 4.0"),
    ("asl-classification", "video-call-asl-signs", "CC BY 4.0"),
    ("test-mvg1i", "phone-detection-irrs0", "CC BY 4.0"),
]


def fetch(only: list[str]) -> None:
    held.HELD_RF, held.ROBOFLOW = FRESH_RF, ROBOFLOW  # held.fetch reads these two
    held.fetch(only)


# ---------------------------------------------------------------- overlap

USED = ["yolo/images", "held5/images", "held/images", "heldtrain", "test", "sets", "unstretched", "cocoval",
        "select", "raw/roboflow", "raw/held-rf", "raw/held-oi", "raw/held-oitrain", "raw/oi", "raw/coco"]


def bits(h: int) -> list[int]:
    return [(h >> (64 * i)) & (2**64 - 1) for i in range(4)]


def hashes() -> None:
    """ahash of every picture already used anywhere, as (n, 4) uint64, with the paths beside."""
    import os
    import numpy as np
    from concurrent.futures import ThreadPoolExecutor

    paths = [os.path.join(root, f) for d in USED for root, _, files in os.walk(DATA / d)
             for f in files if f.lower().endswith((".jpg", ".jpeg", ".png"))]
    log(f"hashing {len(paths)} used pictures")
    with ThreadPoolExecutor(4) as pool:
        hs = list(pool.map(ahash, map(Path, paths), chunksize=256))
    kept = [(p, h) for p, h in zip(paths, hs) if h is not None]
    FRESH.mkdir(parents=True, exist_ok=True)
    np.save(FRESH / "used-hashes.npy", np.array([bits(h) for _, h in kept], dtype=np.uint64))
    (FRESH / "used-paths.json").write_text(json.dumps([p for p, _ in kept]))
    log(f"{len(kept)} hashes in {FRESH / 'used-hashes.npy'}")


def bars(img) -> tuple[int, int, int, int]:
    """The picture inside Roboflow's black letterbox bars: (top, bottom, left, right)."""
    import numpy as np

    grey = img.max(axis=2) if img.ndim == 3 else img
    rows, cols = np.flatnonzero(grey.max(axis=1) > 12), np.flatnonzero(grey.max(axis=0) > 12)
    if not len(rows) or not len(cols):
        return 0, img.shape[0], 0, img.shape[1]
    return int(rows[0]), int(rows[-1]) + 1, int(cols[0]), int(cols[-1]) + 1


def same_picture(a: str, b: str) -> bool:
    """A second look at an ahash match: flat or letterboxed frames share an ahash with unrelated
    photos, so the two, bars cut off, must also correlate pixel for pixel at 64x64."""
    import cv2
    import numpy as np

    def small(path):
        img = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
        t, b, l, r = bars(img)
        return cv2.resize(img[t:b, l:r], (64, 64), interpolation=cv2.INTER_AREA).astype(np.float32).ravel()

    return float(np.corrcoef(small(a), small(b))[0, 1]) > 0.9


def nearest_used(hs: list[int]) -> list[tuple[int, str]]:
    """For each hash, the fewest differing bits to any used picture, and that picture."""
    import numpy as np

    used = np.load(FRESH / "used-hashes.npy")
    paths = json.loads((FRESH / "used-paths.json").read_text())
    out = []
    for h in hs:
        x = np.bitwise_xor(used, np.array(bits(h), dtype=np.uint64))
        d = np.unpackbits(x.view(np.uint8), axis=1).sum(1)
        out.append((int(d.min()), paths[int(d.argmin())]))
    return out


# ---------------------------------------------------------------- picks


# Per source: the session a frame belongs to (one video, or one sitting of one person), the source
# labels that mean a phone is in view, and how many frames to look at: per session with a phone,
# per session without, and in all. Frames are spread evenly through each session.
SOURCES = {
    "online-exam-proctoring-wjh05": (lambda n: re.match(r"(.+?)_frame", n).group(1), {"phone"}, 3, 3, 240),
    "cheating-faalb": (lambda n: n.split("_")[0], {"phone"}, 3, 2, 90),
    "exam-proctoring-zewbp": (lambda n: re.sub(r"_mp4-\d+$", "", n), {"phone"}, 4, 4, 40),
    "faceandobjectdetection": (lambda n: "sitting", {"phone"}, 14, 30, 44),
    "personandphone": (lambda n: "sitting", {"cell phone"}, 15, 15, 30),
    "gadget-detection-ce0np": (lambda n: "sitting", {"phone"}, 15, 0, 15),
    "webcam-smoking": (lambda n: "video", {"3_phone"}, 0, 15, 15),
    "video-call-asl-signs": (lambda n: re.sub(r"_mp4-.*$", "", n), set(), 0, 4, 40),
    "phone-detection-irrs0": (lambda n: "sitting", {"cell_phone"}, 10, 8, 18),
}


def frame_number(name: str) -> int:
    m = re.findall(r"\d+", name)
    return int(m[-1]) if m else 0


def copies(project: str) -> dict[str, list[Path]]:
    """Every exported copy of each original frame (Roboflow exports a frame several times), by the
    original's name. held.fetch cuts long names to 60 characters and a hash, so a cut name is read
    up to the cut, less whatever part of "_jpg.rf.<hex>" made it in."""
    out = defaultdict(list)
    for image in sorted((FRESH_RF / project).glob("*/images/*")):
        name = image.stem[:60] if re.search(r"^.{60}_[0-9a-f]{10}$", image.stem) else image.stem
        name = re.sub(r"_(jpe?g|png|webp)\.rf\..*$", "", name, flags=re.I)
        name = re.sub(r"_(j(p(g(\.(r(f(\.[0-9a-f]*)?)?)?)?)?)?)?$", "", name, flags=re.I)
        out[name].append(image)
    return out


def plainest(paths: list[Path]) -> Path:
    """The copy least touched by augmentation: one from valid/test if there is one (Roboflow augments
    only the training split), else the one with the fewest pure-black pixels (rotations leave black
    corners)."""
    import cv2

    untouched = [p for p in paths if p.parent.parent.name in ("valid", "test")]
    if untouched:
        return untouched[0]
    return min(paths, key=lambda p: int((cv2.imread(str(p), cv2.IMREAD_GRAYSCALE) < 3).sum()))


def boxes_of(image: Path) -> list[tuple]:
    """The source's boxes on this copy, as (name, cx, cy, w, h) in 0-1; outlines become boxes."""
    text = (image.parent.parent.parent / "data.yaml").read_text(encoding="utf-8")
    names = [n.strip().strip("'\"").lower() for n in re.search(r"names:\s*\[(.*?)\]", text, re.S).group(1).split(",")]
    label = image.parent.parent / "labels" / (image.stem + ".txt")
    boxes = []
    for line in label.read_text().splitlines() if label.is_file() else []:
        v = line.split()
        if len(v) == 5:
            boxes.append((names[int(v[0])], *map(float, v[1:])))
        elif len(v) >= 7:
            xs, ys = list(map(float, v[1::2])), list(map(float, v[2::2]))
            boxes.append((names[int(v[0])], (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, max(xs) - min(xs), max(ys) - min(ys)))
    return boxes


def spread(items: list, k: int) -> list:
    if len(items) <= k:
        return items
    return [items[round(i * (len(items) - 1) / max(k - 1, 1))] for i in range(k)]


def pick() -> None:
    """A few frames per session from each source, none near a picture used anywhere else."""
    rng = random.Random(0)
    picks, dropped = [], []
    for project, (session, phone_names, per_phone, per_none, total) in SOURCES.items():
        items = []
        for name, paths in copies(project).items():
            labels = {b[0] for b in boxes_of(paths[0])}
            items.append({"source": project, "origin": f"{project}/{name}", "copies": paths, "labels": labels,
                          "group": f"{project}:{session(name)}", "phone_src": bool(labels & phone_names)})
        by_session = defaultdict(list)
        for it in items:
            by_session[it["group"]].append(it)
        chosen = []
        for sess, its in sorted(by_session.items()):
            its.sort(key=lambda it: frame_number(it["origin"]))
            chosen += spread([it for it in its if it["phone_src"]], per_phone)
            chosen += spread([it for it in its if not it["phone_src"]], per_none)
        rng.shuffle(chosen)
        chosen = sorted(chosen[:total], key=lambda it: it["origin"])
        for it in chosen:
            it["path"] = str(plainest(it.pop("copies")))
            it["boxes"] = boxes_of(Path(it["path"]))  # flips move boxes: the chosen copy's own
            it["hash"] = ahash(Path(it["path"]))
        for it, (d, used) in zip(chosen, nearest_used([it["hash"] for it in chosen])):
            it["near"], it["near_path"] = d, used
            it["same"] = d <= NEAR and same_picture(it["path"], used)
        kept = [it for it in chosen if not it["same"]]
        log(f"{project}: {len(chosen)} picked from {len(items)} in {len(by_session)} sessions, "
            f"{sum(it['near'] <= NEAR for it in chosen)} within {NEAR} bits of a used picture, "
            f"{len(chosen) - len(kept)} of them the same picture")
        picks += kept
        dropped += [it for it in chosen if it["near"] <= NEAR]
    for i, it in enumerate(picks):
        it["id"] = i
        it["labels"] = sorted(it["labels"])
        it["hash"] = str(it["hash"])
    for it in dropped:
        it["labels"], it["hash"] = sorted(it["labels"]), str(it["hash"])
    (FRESH / "picks.json").write_text(json.dumps(picks, indent=0))
    (FRESH / "near-used.json").write_text(json.dumps(dropped, indent=0))  # kept to look at
    log(f"{len(picks)} picks, {sum(it['phone_src'] for it in picks)} with a phone by the source's labels")


def sheets() -> None:
    """Contact sheets of the picks, 16 a sheet, with the source's boxes, for the eye check."""
    import cv2
    import numpy as np

    picks = json.loads((FRESH / "picks.json").read_text())
    out = FRESH / "sheets"
    out.mkdir(exist_ok=True)
    W, H = 420, 300
    for n in range(0, len(picks), 16):
        tiles = []
        for it in picks[n:n + 16]:
            img = cv2.imread(it["path"])
            h, w = img.shape[:2]
            for name, cx, cy, bw, bh in it["boxes"]:
                colour = (0, 255, 0) if "phone" in name else (200, 120, 0)
                cv2.rectangle(img, (int((cx - bw / 2) * w), int((cy - bh / 2) * h)), (int((cx + bw / 2) * w), int((cy + bh / 2) * h)), colour, max(1, w // 400))
            s = min(W / w, H / h)
            img = cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
            tile = np.full((H, W, 3), 40, np.uint8)
            tile[:img.shape[0], :img.shape[1]] = img
            text = f"{it['id']} {'P' if it['phone_src'] else '-'} {it['source'][:14]}"
            cv2.putText(tile, text, (3, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 3)
            cv2.putText(tile, text, (3, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)
            tiles.append(tile)
        while len(tiles) % 4:
            tiles.append(np.full((H, W, 3), 40, np.uint8))
        grid = np.vstack([np.hstack(tiles[i:i + 4]) for i in range(0, len(tiles), 4)])
        cv2.imwrite(str(out / f"{n // 16:03d}.jpg"), grid, [cv2.IMWRITE_JPEG_QUALITY, 88])
    log(f"{len(picks)} picks on {(len(picks) + 15) // 16} sheets in {out}")


# ---------------------------------------------------------------- the set


def build() -> None:
    """The kept picks, letterbox bars cut off, as fresh/images/<id>.jpg with labels.csv and SOURCES.md.
    labels.csv: image, phone, kind, source, group, licence, origin, boxes (phone boxes in pixels,
    "x1 y1 x2 y2" joined by ";"), note."""
    import cv2

    picks = {it["id"]: it for it in json.loads((FRESH / "picks.json").read_text())}
    review = [r for r in csv.DictReader((FRESH / "review.csv").open(encoding="utf-8")) if r["phone"] != ""]
    extra = defaultdict(list)
    for r in csv.DictReader((FRESH / "boxes.csv").open(encoding="utf-8")):
        extra[int(r["id"])].append(tuple(float(r[k]) for k in ("x1", "y1", "x2", "y2")))
    licence = {project: lic for _, project, lic in ROBOFLOW}
    images = FRESH / "images"
    images.mkdir(exist_ok=True)
    for old in images.glob("*.jpg"):
        old.unlink()
    rows = []
    for r in review:
        it = picks[int(r["id"])]
        img = cv2.imread(it["path"])
        h, w = img.shape[:2]
        t, b, l, rt = bars(img)
        phones = []
        if r["phone"] == "1":
            names = SOURCES[it["source"]][1]
            phones = [((cx - bw / 2) * w, (cy - bh / 2) * h, (cx + bw / 2) * w, (cy + bh / 2) * h)
                      for name, cx, cy, bw, bh in it["boxes"] if name in names] + extra[it["id"]]
        phones = [(max(x1 - l, 0), max(y1 - t, 0), min(x2 - l, rt - l), min(y2 - t, b - t)) for x1, y1, x2, y2 in phones]
        name = f"{it['id']:03d}.jpg"
        cv2.imwrite(str(images / name), img[t:b, l:rt], [cv2.IMWRITE_JPEG_QUALITY, 95])
        rows.append({"image": name, "phone": r["phone"], "kind": r["kind"], "source": it["source"],
                     "group": it["group"], "licence": licence[it["source"]], "origin": it["origin"],
                     "boxes": ";".join(" ".join(f"{v:.0f}" for v in box) for box in phones), "note": r["note"]})
    with (FRESH / "labels.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    lines = ["# Fresh desk-webcam test set: sources", "",
             "Pictures from these Roboflow Universe projects, a few frames per video or sitting, every one",
             "labelled by eye (see verifier_fresh.py). Licences as the Roboflow API gave them on 2026-12-23.", "",
             "| source | licence | pictures | phone | no phone | kinds without a phone |", "|---|---|---|---|---|---|"]
    for ws, project, lic in ROBOFLOW:
        mine = [r for r in rows if r["source"] == project]
        kinds = Counter(r["kind"] for r in mine if r["phone"] == "0")
        lines.append(f"| [{project}](https://universe.roboflow.com/{ws}/{project}) | {lic} | {len(mine)} | "
                     f"{sum(r['phone'] == '1' for r in mine)} | {sum(r['phone'] == '0' for r in mine)} | "
                     + ", ".join(f"{k} {n}" for k, n in kinds.most_common()) + " |")
    kinds = Counter(r["kind"] for r in rows)
    lines += ["", f"In all {len(rows)} pictures: " + ", ".join(f"{k} {n}" for k, n in kinds.most_common()) + "."]
    (FRESH / "SOURCES.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    no_box = sum(1 for r in rows if r["phone"] == "1" and not r["boxes"])
    log(f"{len(rows)} pictures ({sum(r['phone'] == '1' for r in rows)} phone, {no_box} of them without a box) "
        f"in {images}; dropped {len(picks) - len(rows)} unclear")


def cands() -> None:
    """data/verify/test-fresh.csv: the worker's detector's phone boxes (yolo26s, score >= 0.02, top 3)
    per picture, rows as verifier_data's. On a phone-free picture every box is a negative of the
    picture's kind; on a phone picture a box over a labelled phone (IoU > 0.4) is a positive and any
    other box is left out. A picture left with no row keeps one with a blank box and its own label."""
    import cv2
    from verifier_data import CAND_SCORE, MODEL, OUT, candidates, iou, write

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from detectors import UltralyticsYoloDetector

    det = UltralyticsYoloDetector(MODEL, phone_score=CAND_SCORE, person_score=1.01, threads=4, device="cpu")
    rows = []
    for r in csv.DictReader((FRESH / "labels.csv").open(encoding="utf-8")):
        path = str(FRESH / "images" / r["image"])
        phone = int(r["phone"])
        phones = [tuple(map(float, b.split())) for b in r["boxes"].split(";") if b]
        it = {"image": path, "source": r["source"], "group": r["group"], "kind": r["kind"]}
        mine = []
        for x1, y1, x2, y2, score in candidates(det, cv2.imread(path)):
            if phone and max((iou((x1, y1, x2, y2), g) for g in phones), default=0) <= 0.4:
                continue
            mine.append({**it, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "label": phone, "det": score, "origin": "detector"})
        rows += mine or [{**it, "x1": "", "y1": "", "x2": "", "y2": "", "label": phone, "det": "", "origin": "detector"}]
    write(OUT / "test-fresh.csv", rows)
    boxes = Counter(r["label"] for r in rows if r["det"] != "")
    blank = Counter(r["label"] for r in rows if r["det"] == "")
    log(f"test-fresh: {boxes[1]} phone boxes, {boxes[0]} not-phone boxes; pictures with no box: "
        f"{blank[1]} phone, {blank[0]} not")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "fetch":
        fetch(sys.argv[2:])
    elif cmd == "hashes":
        hashes()
    elif cmd == "pick":
        pick()
    elif cmd == "sheets":
        sheets()
    elif cmd == "build":
        build()
    elif cmd == "cands":
        cands()
    else:
        sys.exit(__doc__)
