#!/usr/bin/env python3
"""Fetch the public sources and build the fine-tuning set. Run in .venv-train.

  python dataset.py fetch    downloads everything into data/raw (resumable)
  python dataset.py teacher  runs the teacher over the non-COCO pictures into a cache (CPU is fine)
  python dataset.py build    pseudo-labels, dedupes, splits; writes data/yolo, data/test, data/cocoval
  python dataset.py build NAME [SURE] [clear] [phones] [audit] [pool=POOL]   the training set alone, into data/NAME (tests left as they are);
                                 SURE raises the teacher's phone cut (frames between 0.05 and it are left out);
                                 clear keeps desk frames with no human phone as negatives when the teacher is unsure;
                                 phones keeps the phones people drew on desk frames where the teacher sees none;
                                 audit applies the lists of the 2026-12-23 audit and the val3 hold-out (see build);
                                 pool= the held training pool (held.py build-train POOL)
  python dataset.py fix NAME FIXES.csv [pool=POOL]   box fixes from an eye check (data/verify/labelfix.csv), before repeat
  python dataset.py repeat NAME MODEL.onnx   repeats held negatives in data/NAME, the ones MODEL gets wrong most

Every picture carries all 80 COCO classes, in COCO numbering so the app's detector is
unchanged: COCO photos as COCO drew them, the rest from the source's own boxes where it has the
class and YOLO26x everywhere else. Outside COCO, every phone box is YOLO26x's: the small model
learns to see phones the way the big one does (distillation), and pictures where the big model is
unsure, or disagrees with the people who labelled them, are left out. Sources and licences are in
README.md.
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import random
import re
import shutil
import sys
import time
import urllib.request
import zipfile
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
RAW = DATA / "raw"
KEY_FILE = Path.home() / ".supervisor-train" / "roboflow.key"
PHONE = 67
SEED = 42

# Roboflow (workspace, project, role). Train: desk-webcam frames. Test: unrelated sources, scored
# only on "is there a phone in this picture". Desk: laptop-and-phone, the one source in the app's own
# view (a person at a laptop webcam), held out of training and relabelled by eye (desk-labels.csv: one
# upright copy per frame, two labellers, frames they disagreed on or were unsure of left out).
ROBOFLOW = [
    ("project-2morrow-software-limited", "online-proctoring-system-x27ou", "train"),
    ("detection-gbx6c", "laptop-and-phone-detection", "desk"),
    ("hackhounds", "phone_detection-txozd", "test"),
    ("college-aivcu", "mobile_detection-leiya", "test"),
    ("dwarkadas-j-sanghvi", "phone-usage-detection", "test"),
    ("rose-epnzt", "mobile-usage-detection-so4ig", "test"),
]
# Class names in the Roboflow sets that mean a phone is in the picture, or a person.
PHONE_NAMES = {"cell phone", "phone", "mobile", "person_with_phone", "person_talking_on_phone", "person_using_phone"}
PHONE_BOX_NAMES = {"cell phone", "phone", "mobile"}  # names whose box is the phone itself

COCO_ANN = "http://images.cocodataset.org/annotations/annotations_trainval2017.zip"
COCO_IMG = "http://images.cocodataset.org/{split}/{name}"
COCO_PERSON, COCO_PHONE = 1, 77
# COCO category ids (1-90, ten unused) to the 0-79 class index the model uses.
COCO_INDEX = {cid: i for i, cid in enumerate(c for c in range(1, 91) if c not in {12, 26, 29, 30, 45, 66, 68, 69, 71, 83})}
# Keyed by a mix of model class indices and COCO category ids (a slip): only "keyboard" (76) is a real
# category id. Kept as it is because it picks the 605 photos RESULTS.md was scored on; see COCO_HELD.
COCO_LOOKALIKES = {65: "remote", 64: "mouse", 73: "book", 41: "cup", 76: "keyboard", 39: "bottle", 74: "clock"}
# Hand-sized things people hold in COCO photos. Every fine-tune so far learned "a small thing in a hand
# is a phone"; photos of people holding these, with no phone, are the replay that says otherwise.
# By name, mapped to COCO category ids where it is used. Until 2026-12-22 this was a set of mixed ids, and
# the replay held beds, ovens and skateboards rather than remotes and cups.
COCO_HELD = ("remote", "mouse", "book", "cup", "keyboard", "bottle", "clock", "wine glass", "fork", "knife", "spoon",
             "scissors", "toothbrush", "hair drier", "banana")

OI_CSV = "https://storage.googleapis.com/openimages/v5/{split}-annotations-bbox.csv"
OI_CLASSES = "https://storage.googleapis.com/openimages/v5/class-descriptions-boxable.csv"
OI_IMG = "https://s3.amazonaws.com/open-images-dataset/{split}/{id}.jpg"
OI_PHONE = "Mobile phone"
OI_LOOKALIKES = ["Remote control", "Computer mouse", "Mug", "Coffee cup", "Calculator", "Computer keyboard", "Book"]

CAPS = {"oi_phone": 2000, "oi_lookalike": 1000, "coco_phone": 4803, "coco_lookalike": 3000, "coco_person": 1500,
        "coco_mine": 20000, "coco_hard": 1500, "coco_select": 3000}
TEACHER = "yolo26x.pt"  # labels the phones outside COCO, and every class a source left unboxed
STUDENT = "yolo26s.pt"  # the shipped model, whose false phones are mined as hard negatives
# A teacher phone at SURE or above is a phone; from UNSURE up to SURE, the picture is left out. 0.15 is
# where YOLO26x raises as many false alarms on COCO photos as the app's model does at its 0.15; a cut
# at 0.4 threw away half of the phones the teacher catches and the student misses.
SURE, UNSURE = 0.15, 0.05
# Roboflow exported these 16:9 webcam videos squashed to 640x640; the app sees 16:9 frames, letterboxed.
STRETCHED = {"online-proctoring-system-x27ou", "laptop-and-phone-detection"}


def log(*parts: object) -> None:
    print(*parts, file=sys.stderr, flush=True)


def download(url: str, dest: Path, quiet: bool = False) -> Path:
    if dest.is_file() and dest.stat().st_size > 0:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "supervisor-train/1"})
            with urllib.request.urlopen(req, timeout=120) as resp, part.open("wb") as out:
                shutil.copyfileobj(resp, out, 1 << 20)
            part.replace(dest)
            return dest
        except OSError as exc:
            if attempt == 3:
                raise
            if not quiet:
                log(f"retry {dest.name}: {exc}")
            time.sleep(2 * (attempt + 1))
    return dest


def fetch_many(jobs: list[tuple[str, Path]]) -> None:
    from concurrent.futures import ThreadPoolExecutor

    todo = [(u, d) for u, d in jobs if not (d.is_file() and d.stat().st_size > 0)]
    log(f"  {len(jobs) - len(todo)} cached, {len(todo)} to fetch")
    failed = 0
    with ThreadPoolExecutor(16) as pool:
        for future in [pool.submit(download, u, d, True) for u, d in todo]:
            try:
                future.result()
            except OSError:
                failed += 1
    if failed:
        log(f"  {failed} failed; run fetch again to retry")


# ---------------------------------------------------------------- Roboflow


def roboflow_fetch() -> None:
    key = KEY_FILE.read_text(encoding="utf-8").strip()
    for ws, project, _ in ROBOFLOW:
        out = RAW / "roboflow" / project
        if (out / "data.yaml").is_file():
            continue
        base = f"https://api.roboflow.com/{ws}/{project}"
        with urllib.request.urlopen(f"{base}?api_key={key}", timeout=60) as r:
            info = json.load(r)
        version = max(int(v["id"].rsplit("/", 1)[1]) for v in info["versions"])
        for _ in range(60):  # an export not built yet is generated on request
            with urllib.request.urlopen(f"{base}/{version}/yolov8?api_key={key}", timeout=120) as r:
                export = json.load(r).get("export", {})
            if export.get("link"):
                break
            time.sleep(5)
        log(f"roboflow {project} v{version}")
        archive = download(export["link"], RAW / "roboflow" / f"{project}.zip")
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(out)
        archive.unlink()


def roboflow_names(root: Path) -> list[str]:
    text = (root / "data.yaml").read_text(encoding="utf-8")
    match = re.search(r"names:\s*\[(.*?)\]", text, re.S)
    if match:
        return [n.strip().strip("'\"").lower() for n in match.group(1).split(",")]
    return [m.strip().strip("'\"").lower() for m in re.findall(r"^\s*-\s*(.+)$", text.split("names:")[1], re.M)]


def yolo_box(line: str) -> tuple | None:
    """A YOLO label line as (class, cx, cy, w, h); an outline (x y pairs) becomes its bounding box, as in
    held.rf_items. Until 2026-12-23 outlines were skipped here, phones among them."""
    v = line.split()
    if len(v) == 5:
        return (int(v[0]), *map(float, v[1:]))
    if len(v) >= 7:
        xs, ys = list(map(float, v[1::2])), list(map(float, v[2::2]))
        return int(v[0]), (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, max(xs) - min(xs), max(ys) - min(ys)
    return None


def roboflow_items(project: str) -> list[dict]:
    """Every image of a Roboflow export, keeping the boxes of COCO classes in COCO numbering.
    People are left to the teacher: these sources draw them looser than COCO does."""
    root = RAW / "roboflow" / project
    names = roboflow_names(root)
    index = {n: PHONE if n in PHONE_BOX_NAMES else COCO_NAMES.index(n)
             for n in names if (n in PHONE_BOX_NAMES or n in COCO_NAMES) and n != "person"}
    items = []
    for image in sorted(root.glob("*/images/*")):
        label = image.parent.parent / "labels" / (image.stem + ".txt")
        boxes, phone_seen = [], False
        for line in label.read_text().splitlines() if label.is_file() else []:
            box = yolo_box(line)
            if box is None:
                continue
            name = names[box[0]]
            phone_seen |= name in PHONE_NAMES
            cls = index.get(name)
            if cls is not None:
                boxes.append((cls, *box[1:]))
        # Roboflow appends "_jpg.rf.<hash>"; augmented copies of a frame share what comes before.
        original = re.sub(r"_(jpg|jpeg|png)\.rf\.[0-9a-f]+$", "", image.stem)
        # Frames cut from a video ("final-2_mp4-0123"): neighbours are near copies, so a stretch
        # of 300 frames (roughly one person's sitting) is the unit for de-duplication and the split.
        frame = re.match(r"^(.*)_mp4-(\d+)$", original)
        group = f"{frame.group(1)}:{int(frame.group(2)) // 300}" if frame else original
        items.append({"path": image, "boxes": boxes, "phone": phone_seen, "original": original,
                      "group": f"{project}:{group}", "source": project, "labelled": set(index.values())})
    return items


# ---------------------------------------------------------------- COCO


def coco_json(split: str) -> dict:
    """COCO's boxes without the outlines. The full train file takes about 10 GB once loaded, more
    than this laptop can spare next to the models, so a slim copy is written once, in its own process."""
    slim = RAW / "coco" / "annotations" / f"boxes_{split}.json"
    if not slim.is_file():
        import subprocess

        subprocess.run([sys.executable, __file__, "slim", split], check=True)
    return json.loads(slim.read_text(encoding="utf-8"))


def write_slim(split: str) -> None:
    data = coco_full_json(split)
    keep = ("image_id", "category_id", "bbox", "iscrowd")
    out = {"images": [{k: i[k] for k in ("id", "file_name", "width", "height")} for i in data["images"]],
           "annotations": [{k: a[k] for k in keep} for a in data["annotations"]]}
    (RAW / "coco" / "annotations" / f"boxes_{split}.json").write_text(json.dumps(out), encoding="utf-8")


def coco_full_json(split: str) -> dict:
    target = RAW / "coco" / "annotations" / f"instances_{split}.json"
    if not target.is_file():
        archive = download(COCO_ANN, RAW / "coco" / "annotations_trainval2017.zip")
        with zipfile.ZipFile(archive) as zf:
            for name in ("annotations/instances_train2017.json", "annotations/instances_val2017.json"):
                zf.extract(name, RAW / "coco")
        archive.unlink()
    return json.loads(target.read_text(encoding="utf-8"))


def coco_index(data: dict) -> tuple[dict, dict]:
    images = {img["id"]: img for img in data["images"]}
    anns = defaultdict(list)
    for ann in data["annotations"]:
        anns[ann["image_id"]].append(ann)
    return images, anns


def coco_boxes(img: dict, anns: list[dict]) -> list[tuple]:
    out = []
    for ann in anns:
        cls = COCO_INDEX[ann["category_id"]]
        if ann.get("iscrowd"):
            continue
        x, y, w, h = ann["bbox"]
        out.append((cls, (x + w / 2) / img["width"], (y + h / 2) / img["height"], w / img["width"], h / img["height"]))
    return out


def coco_605(val: dict) -> list[tuple[int, int, str]]:
    """The 605-photo set from RESULTS.md, rebuilt exactly as the old eval builder did (seed 42)."""
    phone_images, person_images, hard = set(), set(), {}
    for ann in val["annotations"]:
        img_id, cat = ann["image_id"], ann["category_id"]
        if cat == COCO_PHONE:
            phone_images.add(img_id)
        if cat == COCO_PERSON:
            person_images.add(img_id)
        if cat in COCO_LOOKALIKES:
            hard.setdefault(img_id, set()).add(COCO_LOOKALIKES[cat])
    hard_only = [i for i, tags in hard.items() if i not in phone_images and tags]
    person_no_phone = [i for i in person_images if i not in phone_images]
    rng = random.Random(42)
    phone_pool = list(phone_images)
    rng.shuffle(phone_pool)
    rng.shuffle(hard_only)
    neg = hard_only[:250]
    rng.shuffle(person_no_phone)
    rows = [(i, 1, "phone") for i in phone_pool] + [(i, 0, "lookalike") for i in neg]
    rows += [(i, 0, "person") for i in person_no_phone[:150] if i not in neg]
    return rows


def coco_fetch() -> None:
    train, val = coco_json("train2017"), coco_json("val2017")
    mine, select = coco_mine_select_ids(train)
    jobs = []
    for split, data, ids in (("train2017", train, coco_replay_ids(train) + mine + select), ("val2017", val, coco_val_ids(val))):
        images = {img["id"]: img for img in data["images"]}
        for i in ids:
            name = images[i]["file_name"]
            jobs.append((COCO_IMG.format(split=split, name=name), RAW / "coco" / split / name))
    log(f"coco: {len(jobs)} images")
    fetch_many(jobs)


def coco_replay_ids(train: dict) -> list[int]:
    """Training replay, fully labelled by COCO: every photo with a phone, photos of people holding
    hand-sized things (remote, cup, fork...) with no phone, and photos of people with no phone."""
    images, anns = coco_index(train)
    mine, select = coco_mine_select_ids(train)
    held_out = set(mine) | set(select)
    held = {cid for cid, i in COCO_INDEX.items() if COCO_NAMES[i] in COCO_HELD}
    phone = sorted(i for i, a in anns.items() if any(x["category_id"] == COCO_PHONE for x in a))
    look = sorted(i for i, a in anns.items() if i not in set(phone) and i not in held_out and any(x["category_id"] == COCO_PERSON for x in a)
                  and any(x["category_id"] in held for x in a))
    person = sorted(i for i, a in anns.items() if i not in set(phone) and i not in held_out and any(x["category_id"] == COCO_PERSON for x in a))
    rng = random.Random(SEED)
    chosen = rng.sample(phone, min(CAPS["coco_phone"], len(phone)))
    chosen += rng.sample(person, CAPS["coco_person"])
    picked = set(chosen)
    return chosen + rng.sample([i for i in look if i not in picked], CAPS["coco_lookalike"])


def coco_mine_select_ids(train: dict) -> tuple[list[int], list[int]]:
    """Photos of people with no phone that training never uses: a pool to mine hard negatives from,
    and a separate held-out set that picks thresholds and runs (never trained on, never tested).
    Drawn once and kept in data/coco-heldout.json, so later changes to the replay cannot move them."""
    frozen = DATA / "coco-heldout.json"
    if frozen.is_file():
        saved = json.loads(frozen.read_text())
        return saved["mine"], saved["select"]
    images, anns = coco_index(train)
    pool = sorted(i for i, a in anns.items() if any(x["category_id"] == COCO_PERSON for x in a)
                  and not any(x["category_id"] == COCO_PHONE for x in a))
    picked = random.Random(SEED + 1).sample(pool, CAPS["coco_mine"] + CAPS["coco_select"])
    frozen.write_text(json.dumps({"mine": picked[:CAPS["coco_mine"]], "select": picked[CAPS["coco_mine"]:]}))
    return picked[:CAPS["coco_mine"]], picked[CAPS["coco_mine"]:]


def coco_val_ids(val: dict) -> list[int]:
    """All val2017 photos with a person or a phone, the 605 set, and 300 with neither."""
    _, anns = coco_index(val)
    keep = {i for i, a in anns.items() if any(x["category_id"] in (COCO_PERSON, COCO_PHONE) for x in a)}
    keep |= {i for i, _, _ in coco_605(val)}
    rest = sorted(img["id"] for img in val["images"] if img["id"] not in keep)
    return sorted(keep) + random.Random(SEED).sample(rest, 300)


# ---------------------------------------------------------------- Open Images


def oi_fetch() -> None:
    names = {}
    for row in csv.reader(io.StringIO(download(OI_CLASSES, RAW / "oi" / "classes.csv").read_text(encoding="utf-8"))):
        names[row[0]] = row[1]
    wanted = {mid for mid, name in names.items() if name in OI_LOOKALIKES + [OI_PHONE]}
    per_image: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for split in ("validation", "test"):
        path = download(OI_CSV.format(split=split), RAW / "oi" / f"{split}-bbox.csv")
        with path.open(encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                if row["LabelName"] in wanted:
                    per_image[(split, row["ImageID"])].append(row)
    phone, look = [], []
    for key, rows in per_image.items():
        labels = {names[r["LabelName"]] for r in rows}
        if any(r["IsDepiction"] == "1" for r in rows):
            continue  # drawings and screens of phones are not what a webcam sees
        (phone if OI_PHONE in labels else look).append(key)
    rng = random.Random(SEED)
    phone, look = sorted(phone), sorted(look)
    chosen = rng.sample(phone, min(CAPS["oi_phone"], len(phone))) + rng.sample(look, min(CAPS["oi_lookalike"], len(look)))
    log(f"open images: {len(phone)} phone photos, {len(look)} look-alike photos available; taking {len(chosen)}")
    keep = {k: per_image[k] for k in chosen}
    (RAW / "oi" / "chosen.json").write_text(json.dumps({f"{s}/{i}": rows for (s, i), rows in keep.items()}))
    fetch_many([(OI_IMG.format(split=s, id=i), RAW / "oi" / s / f"{i}.jpg") for s, i in keep])


OI_LANDLINES = {"/m/07cx4", "/m/0h8lkj8"}  # Telephone, Corded phone: handsets, neither phone nor "no phone"


def oi_items() -> list[dict]:
    """The chosen Open Images photos, less those with a cordless or corded handset (the audit, 2026-12-23)."""
    chosen = json.loads((RAW / "oi" / "chosen.json").read_text())
    ids = {k.split("/")[1] for k in chosen}
    landline = set()
    for split in ("validation", "test"):
        with (RAW / "oi" / f"{split}-bbox.csv").open(encoding="utf-8") as fh:
            landline |= {r["ImageID"] for r in csv.DictReader(fh) if r["LabelName"] in OI_LANDLINES and r["ImageID"] in ids}
    log(f"open images: {len(landline)} photos with a handset left out")
    items = []
    for key, rows in chosen.items():
        split, image_id = key.split("/")
        path = RAW / "oi" / split / f"{image_id}.jpg"
        if not path.is_file() or image_id in landline:
            continue
        boxes = []
        for r in rows:
            if r["LabelName"] == "/m/050k8":  # Mobile phone
                x1, x2, y1, y2 = (float(r[k]) for k in ("XMin", "XMax", "YMin", "YMax"))
                boxes.append((PHONE, (x1 + x2) / 2, (y1 + y2) / 2, x2 - x1, y2 - y1))
        items.append({"path": path, "boxes": boxes, "phone": bool(boxes), "original": image_id,
                      "group": f"oi:{image_id}", "source": "openimages", "labelled": {PHONE}})
    return items


DOUBTED = 0.36


def held_items(pool: str = "heldtrain") -> list[dict]:
    """People holding things that are not phones (pens, remotes, mugs, wallets...), and phones in hands,
    from `held.py` (data/heldtrain/items.json). The run B fine-tune took a pen held at a desk for a phone:
    nothing in training had shown it a pen in a hand as not a phone. A negative's "no phone" comes from its
    source and is kept whatever the teacher says, so phone counts as labelled on it; positives go through
    the teacher like every other picture outside COCO. A negative the teacher scores DOUBTED or more is
    left out: nobody looked at the pool, and of the 49 such pictures about one in eight holds a real
    phone (mirror selfies, a phone in both hands), which repeated as hard negatives teaches missing phones."""
    file = DATA / pool / "items.json"
    if not file.is_file():
        return []
    return [{"path": Path(it["path"]), "boxes": [tuple(b) for b in it["boxes"]], "phone": bool(it["phone"]),
             "original": it["path"], "group": f"held:{it['group']}", "source": f"held-{it['source']}"[:24],
             "labelled": {b[0] for b in it["boxes"]} | (set() if it["phone"] else {PHONE}),
             "regions": [tuple(r) for r in it.get("phone_regions", [])], "squashed": it.get("squashed", False),
             "shape": it.get("shape")}
            for it in json.loads(file.read_text()) if Path(it["path"]).is_file() and (it["phone"] or it["teacher"] < DOUBTED)]


# ---------------------------------------------------------------- build

def box_iou(a: tuple, b: tuple) -> float:
    ax1, ay1, ax2, ay2 = a[0] - a[2] / 2, a[1] - a[3] / 2, a[0] + a[2] / 2, a[1] + a[3] / 2
    bx1, by1, bx2, by2 = b[0] - b[2] / 2, b[1] - b[3] / 2, b[0] + b[2] / 2, b[1] + b[3] / 2
    inter = max(0.0, min(ax2, bx2) - max(ax1, bx1)) * max(0.0, min(ay2, by2) - max(ay1, by1))
    return inter / (a[2] * a[3] + b[2] * b[3] - inter + 1e-9)


def covered(a: tuple, b: tuple) -> float:
    """The share of box a (cx, cy, w, h) inside box b."""
    ix = max(0.0, min(a[0] + a[2] / 2, b[0] + b[2] / 2) - max(a[0] - a[2] / 2, b[0] - b[2] / 2))
    iy = max(0.0, min(a[1] + a[3] / 2, b[1] + b[3] / 2) - max(a[1] - a[3] / 2, b[1] - b[3] / 2))
    return ix * iy / (a[2] * a[3] + 1e-9)


def teacher_boxes(paths: list[Path]) -> dict[str, list]:
    """The teacher's boxes on each picture, every class at confidence 0.05 or more, from a cache in
    data/teacher-cache.json so a rebuild with other cuts or caps costs no teacher time. Fill it ahead
    on the CPU with `dataset.py teacher` while the GPU trains."""
    from ultralytics import YOLO

    cache_file = DATA / "teacher-cache.json"
    cache = json.loads(cache_file.read_text()) if cache_file.is_file() else {}
    todo = [p for p in paths if str(p) not in cache]
    if todo:
        model = YOLO(TEACHER)
        log(f"teacher {TEACHER} on {len(todo)} pictures ({len(paths) - len(todo)} cached)")
        for start in range(0, len(todo), 32):
            batch = todo[start:start + 32]
            for path, res in zip(batch, model.predict([str(p) for p in batch], conf=0.05, imgsz=640, verbose=False,
                                                       device=os.environ.get("TEACHER_DEVICE"))):
                cache[str(path)] = [[c, *b, round(s, 4)] for b, c, s in zip(res.boxes.xywhn.tolist(), res.boxes.cls.int().tolist(), res.boxes.conf.tolist())]
            if start % 640 == 0:
                cache_file.write_text(json.dumps(cache))
        cache_file.write_text(json.dumps(cache))
    return {str(p): cache[str(p)] for p in paths}


def teacher_phones(items: list[dict], sure: float = SURE, human_clear: bool = False, human_phones: bool = False) -> list[dict]:
    """Outside COCO, the phone boxes are the teacher's: every teacher phone at SURE or above. A
    picture is left out when the teacher sees a phone it is unsure of (UNSURE up to SURE), or when a
    phone the source's labellers drew has no sure teacher phone on it. The first attempt kept the
    human boxes once the teacher saw them at 0.1, and the model learned that anything small in a
    hand is a phone: in one proctoring room people hold laptops, tablets and paper up to the camera.
    With human_clear, a desk-webcam frame in which the labellers drew no phone and the teacher is only
    unsure of one is kept as a picture with no phone: those are pens, paper and books held up, the hard
    negatives of the app's own view, which leaving them out had removed from training (2026-12-22).
    With human_phones, a desk-webcam frame keeps the phones its labellers drew even where the teacher
    sees none: of 40 such frames looked at, 33 held a real phone (at the ear, edge-on, held low), the
    hard desk phones the teacher misses. Those frames learn from their labels alone (no distillation).
    A drawn box that holds 70 % or more of a sure teacher phone is the same phone drawn loosely (a hand and
    phone round the tight box): it is not added as a second phone (275 proctoring frames had both, until
    2026-12-23).
    Some sources draw a region with a phone in it (a hand and phone, a head on a call) rather than the
    phone: a sure teacher phone must sit inside each region. A picture its labellers call a phone picture
    is never kept as one without a phone (until 2026-12-23 those with region labels were, and repeated as
    hard negatives)."""
    boxes = teacher_boxes([it["path"] for it in items])
    kept, dropped = [], defaultdict(lambda: [0, 0, 0])
    for it in items:
        if True:
            seen = [(b[1:5], b[5]) for b in boxes[str(it["path"])] if b[0] == PHONE and b[5] >= UNSURE]
            confirmed = [b for b, c in seen if c >= sure]
            unsure = any(c < sure and all(box_iou(b, x) <= 0.3 for x in confirmed) for b, c in seen)
            unmatched = any(all(box_iou(h[1:], x) <= 0.3 for x in confirmed) for h in it["boxes"] if h[0] == PHONE)
            unmatched |= any(not any(abs(x[0] - r[0]) <= r[2] / 2 and abs(x[1] - r[1]) <= r[3] / 2 for x in confirmed)
                             for r in it.get("regions", ()))
            unmatched |= it["phone"] and not confirmed
            if human_clear and unsure and not confirmed and not it["phone"] and it["source"] in STRETCHED:
                unsure = False
            if human_phones and unmatched and it["source"] in STRETCHED:
                drawn = [h[1:] for h in it["boxes"] if h[0] == PHONE and all(box_iou(h[1:], x) <= 0.3 for x in confirmed)
                         and all(covered(x, h[1:]) < 0.7 for x in confirmed)]
                confirmed, unsure, unmatched, it["no_distil"] = confirmed + drawn, False, False, True
            dropped[it["source"]][0] += 1
            dropped[it["source"]][1] += unsure
            dropped[it["source"]][2] += unmatched and not unsure
            if unsure or unmatched:
                continue
            if it["phone"] and not confirmed:
                raise ValueError(f"{it['path']}: labelled as a phone picture but would be kept with no phone box")
            it["boxes"] = [b for b in it["boxes"] if b[0] != PHONE] + [(PHONE, *x) for x in confirmed]
            it["phone"] = bool(confirmed)
            it["labelled"] = it["labelled"] | {PHONE}
            kept.append(it)
    log("teacher phones, pictures left out (teacher unsure / labelled phone not confirmed): "
        + ", ".join(f"{k} {v[1]} / {v[2]} of {v[0]}" for k, v in sorted(dropped.items())))
    return kept


def hard_negatives(items: list[dict]) -> list[dict]:
    """Photos with no phone in which the shipped model sees one (0.1 or more) and the teacher sees
    none at all (0.05): the mistakes to unlearn, such as a remote or a hairbrush in a hand."""
    from ultralytics import YOLO

    def phone_hits(model_file: str, pool: list[dict], conf: float) -> list[dict]:
        model, hits = YOLO(model_file), []
        for start in range(0, len(pool), 32):
            batch = pool[start:start + 32]
            for it, res in zip(batch, model.predict([str(i["path"]) for i in batch], classes=[PHONE],
                                                     conf=conf, imgsz=640, verbose=False)):
                if len(res.boxes):
                    hits.append(it)
        return hits

    student = phone_hits(STUDENT, items, 0.1)
    doubted = {id(it) for it in phone_hits(TEACHER, student, 0.05)}
    hard = [it for it in student if id(it) not in doubted]
    log(f"hard negatives: shipped model sees a phone in {len(student)} of {len(items)}, teacher in none of {len(hard)}")
    return random.Random(SEED).sample(hard, min(CAPS["coco_hard"], len(hard)))


def ahash(path: Path) -> int | None:
    img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if img is None:
        return None
    small = cv2.resize(img, (16, 16), interpolation=cv2.INTER_AREA)
    bits = (small > small.mean()).flatten()
    return int("".join("1" if b else "0" for b in bits), 2)


def dedupe(items: list[dict], max_bits: int = 12) -> list[dict]:
    """One copy per original frame, then drop frames within `max_bits` of 256 of a kept one in the
    same group (neighbouring video frames). Hamming search is per group, so it stays small."""
    by_original = {}
    for it in items:
        by_original.setdefault((it["source"], it["original"]), it)
    kept, seen = [], defaultdict(list)
    for it in by_original.values():
        h = ahash(it["path"])
        if h is None:
            continue
        it["hash"] = h
        if any(bin(h ^ other).count("1") <= max_bits for other in seen[it["group"]]):
            continue
        seen[it["group"]].append(h)
        kept.append(it)
    return kept


def teacher_fill(items: list[dict]) -> None:
    """Boxes a source never drew, from the big model at confidence 0.5: every COCO class the
    source has no boxes for, people included. Left unboxed, a laptop or a remote is taught as
    background, and the model forgets it (the first run lost 4.5 points of person mAP and took
    18 % of COCO's look-alikes for phones)."""
    need = [it for it in items if len(it["labelled"]) < len(COCO_NAMES)]
    if not need:
        return
    boxes = teacher_boxes([it["path"] for it in need])
    for it in need:
        for cls, cx, cy, w, h, conf in boxes[str(it["path"])]:
            if conf >= 0.5 and cls not in it["labelled"]:
                it["boxes"].append((cls, cx, cy, w, h))
                it["phone"] |= cls == PHONE


def unstretch(items: list[dict]) -> list[dict]:
    """Frames of a squashed export, resized back to 16:9 (640x360) once, into data/unstretched. Box
    coordinates are fractions of the frame, so the labels stay right."""
    for it in items:
        if it["source"] in STRETCHED:
            dest = DATA / "unstretched" / it["source"] / it["path"].name
            if not dest.is_file():
                dest.parent.mkdir(parents=True, exist_ok=True)
                cv2.imwrite(str(dest), cv2.resize(cv2.imread(str(it["path"])), (640, 360), interpolation=cv2.INTER_AREA),
                            [cv2.IMWRITE_JPEG_QUALITY, 95])
            it["path"] = dest
    return items


def unsquash(src: Path, shape: list | None, key: str, dest: Path) -> str:
    """A picture exported stretched to a square, written to dest in its upload's shape (width, height) where
    that is known, else with its width stretched at random by 0.75 to 1.33 (seeded by key, so each stored
    copy differs). Box coordinates are fractions of the frame, so the labels stay right. Returns the route."""
    img = cv2.imread(str(src))
    h, w = img.shape[:2]
    if shape:
        s = max(w, h) / max(shape)
        size, route = (round(shape[0] * s), round(shape[1] * s)), f"upload {shape[0]}x{shape[1]}"
    else:
        f = math.exp(random.Random(key).uniform(math.log(0.75), math.log(1.33)))
        size, route = (round(w * f), h), f"random {f:.3f}"
    cv2.imwrite(str(dest), cv2.resize(img, size, interpolation=cv2.INTER_AREA), [cv2.IMWRITE_JPEG_QUALITY, 95])
    return route


def place(item: dict, split: str, root: Path, index: int) -> str:
    """Puts the picture (a hard link, or a reshaped copy for a squashed one) and its labels in root; returns its
    name, and notes its source in item["placed"]."""
    name = ("nodistil-" if item.get("no_distil") else "") + f"{item['source'][:12]}_{index:06d}"
    img_dir, lbl_dir = root / "images" / split, root / "labels" / split
    img_dir.mkdir(parents=True, exist_ok=True)
    lbl_dir.mkdir(parents=True, exist_ok=True)
    dest = img_dir / (name + (".jpg" if item.get("squashed") else item["path"].suffix.lower()))
    item["route"] = "link"
    if item.get("squashed"):
        item["route"] = unsquash(item["path"], item.get("shape"), dest.stem, dest)
    elif not dest.exists():
        try:
            os.link(item["path"], dest)
        except OSError:
            shutil.copy2(item["path"], dest)
    lines = [f"{c} {x:.6f} {y:.6f} {w:.6f} {h:.6f}" for c, x, y, w, h in item["boxes"]]
    (lbl_dir / (name + ".txt")).write_text("\n".join(lines) + ("\n" if lines else ""))
    return dest.name


AUDIT = DATA / "verify" / "audit"  # the lists of the data audit of 2026-12-23 (report.md there)


def file_id(path: str | Path) -> int | None:
    try:
        return os.stat(path).st_ino  # hard links share it: a held6 or held5 file names its original
    except OSError:
        return None


def audit_out(items: list[dict], excluded: list) -> list[dict]:
    """Leaves out what the audit found (lists in data/verify/audit): every picture in training-fixes.csv (wrong
    or ambiguous phone labels: drawn phones, landlines, music players, satnavs, radios...), the Open Images
    pictures oi-drop.csv judges not a phone or unsure, the training side of test-overlap.csv and anything
    within 10 bits of its test pictures, and the COCO near copies of HaGRID (hagrid-near.csv). Each one left out
    goes in excluded as (path, reason)."""
    out = {}
    for r in csv.DictReader((AUDIT / "training-fixes.csv").open(encoding="utf-8")):
        out.setdefault(file_id(r["image"]), "training-fixes")
    for r in csv.DictReader((AUDIT / "oi-drop.csv").open(encoding="utf-8")):
        if r["verdict_A"] in ("yes", "unsure"):
            out.setdefault(file_id(r["image"]), "oi-drop")
    tests = []
    for r in csv.DictReader((AUDIT / "test-overlap.csv").open(encoding="utf-8")):
        out.setdefault(file_id(r["image_a"]), "test-overlap")
        tests.append(ahash(Path(r["image_b"])))
    for r in csv.DictReader((AUDIT / "hagrid-near.csv").open(encoding="utf-8")):
        out.setdefault(int(r["ino"]), "hagrid-near")
    out.pop(None, None)
    kept, counts = [], defaultdict(lambda: defaultdict(int))
    for it in items:
        why = out.get(file_id(it["path"])) or ("test-overlap near" if any(
            t is not None and bin(it["hash"] ^ t).count("1") <= 10 for t in tests) else None)
        if why:
            counts[why][it["source"]] += 1
            excluded.append((str(it["path"]), why))
        else:
            kept.append(it)
    log("audit: left out " + "; ".join(f"{k} {sum(v.values())} ({dict(v)})" for k, v in counts.items()))
    return kept


def held_out() -> tuple[set[int], set[str]]:
    """Validation held out from both models (data/verify/val3-final.csv) and the training frames near it
    (val3-near.csv), by file and, for the held pool, by group: none of them goes in a training split."""
    files, groups = set(), set()
    for f in ("val3-final.csv", "val3-near.csv"):
        for r in csv.DictReader((DATA / "verify" / f).open(encoding="utf-8")):
            files.add(file_id(r["image"]))
            if r["group"].startswith("held:"):
                groups.add(r["group"])
    return files - {None}, groups


def build(name: str = "yolo", sure: float = SURE, human_clear: bool = False, human_phones: bool = False,
          audit: bool = False, pool: str = "heldtrain") -> None:
    """With audit (held7 on): audit_out after de-duplication, and nothing held_out in the training split.
    pool: the held training pool, data/POOL/items.json (held.py build-train POOL)."""
    os.chdir(DATA)  # the teacher's weights download here, not next to the scripts
    rng = random.Random(SEED)
    train_items = []
    for ws, project, role in ROBOFLOW:
        if role == "train":
            train_items += unstretch(roboflow_items(project))
    train_items += oi_items()
    train_items += held_items(pool)

    coco_train = coco_json("train2017")
    images, anns = coco_index(coco_train)

    def coco_item(i: int) -> dict | None:
        img = images[i]
        path = RAW / "coco" / "train2017" / img["file_name"]
        if not path.is_file():
            return None
        boxes = coco_boxes(img, anns[i])
        return {"path": path, "boxes": boxes, "phone": any(b[0] == PHONE for b in boxes), "original": img["file_name"],
                "group": f"coco:{i}", "source": "coco", "labelled": set(range(len(COCO_NAMES)))}

    mine_ids, select_ids = coco_mine_select_ids(coco_train)
    train_items += [it for it in map(coco_item, coco_replay_ids(coco_train)) if it]
    mined = DATA / "hard-negatives.json"  # mining takes half an hour; reused while the pool is unchanged
    pool = [it for it in map(coco_item, mine_ids) if it]
    if mined.is_file() and json.loads(mined.read_text())["pool"] == mine_ids:
        keep = set(json.loads(mined.read_text())["hard"])
        hard = [it for it in pool if it["original"] in keep]
    else:
        hard = hard_negatives(pool)
        mined.write_text(json.dumps({"pool": mine_ids, "hard": [it["original"] for it in hard]}))
    train_items += hard
    select_paths = [RAW / "coco" / "train2017" / images[i]["file_name"] for i in select_ids]
    del coco_train, images, anns, pool  # the teacher needs the room

    before = len(train_items)
    train_items = dedupe(train_items)
    log(f"train pool: {before} files, {len(train_items)} after one copy per frame and near-duplicate removal")
    excluded = []  # (path, reason): what the audit and the hold-out keep out; `fix` never puts these back
    if audit:
        train_items = audit_out(train_items, excluded)

    # Test sets: unrelated sources. Any test image that matches a training image is dropped.
    train_hashes = {it["hash"] for it in train_items}
    tests: dict[str, list[dict]] = {}
    for ws, project, role in ROBOFLOW:
        if role == "test":
            items = dedupe(roboflow_items(project), max_bits=0)
            tests[project] = [it for it in items if all(bin(it["hash"] ^ h).count("1") > 6 for h in train_hashes)]
            log(f"test {project}: {len(tests[project])} images, {sum(i['phone'] for i in tests[project])} with a phone")

    held_clear = [it for it in train_items if it["source"].startswith("held") and not it["phone"]]
    outside = [it for it in train_items if it["source"] != "coco" and not (it["source"].startswith("held") and not it["phone"])]
    train_items = [it for it in train_items if it["source"] == "coco"] + held_clear + teacher_phones(outside, sure, human_clear, human_phones)
    teacher_fill(train_items)

    # Split by group (a video, or one photo): 90 % train, 10 % val.
    # Validation needs desk-webcam phones to pick checkpoints by: every fifth stretch of the proctoring
    # video (whole stretches, spread over the recording). Everything else: a random tenth of the groups.
    desk = sorted({it["group"] for it in train_items if it["source"] in STRETCHED})
    other = sorted({it["group"] for it in train_items if it["source"] not in STRETCHED})
    rng.shuffle(other)
    val_groups = set(desk[2::5]) | set(other[: max(1, len(other) // 10)])
    yolo = DATA / name
    if yolo.exists():
        shutil.rmtree(yolo)
    counts = defaultdict(lambda: defaultdict(int))
    (out_files, out_groups), sources = held_out() if audit else (set(), set()), []
    for n, it in enumerate(train_items):
        split = "val" if it["group"] in val_groups else "train"
        if split == "train" and (file_id(it["path"]) in out_files or it["group"] in out_groups):
            counts["held out of training"][it["source"]] += 1
            excluded.append((str(it["path"]), "held out (val3)"))
            continue
        sources.append((split, place(it, split, yolo, n), str(it["path"]), it["route"]))
        counts[split][it["source"]] += 1
        counts[split]["phone images"] += it["phone"]
    with (yolo / "sources.csv").open("w", newline="", encoding="utf-8") as fh:  # what each file was made from
        csv.writer(fh).writerows([("split", "image", "source", "route"), *sources])
    if audit:
        for f in ("val3-final.csv", "val3-near.csv"):  # held-out pictures the build never saw: not to be put back either
            excluded += [(r["image"], "held out (val3)") for r in csv.DictReader((DATA / "verify" / f).open(encoding="utf-8"))]
    with (yolo / "excluded.csv").open("w", newline="", encoding="utf-8") as fh:
        csv.writer(fh).writerows([("source", "reason"), *excluded])
    names = "\n".join(f"  {i}: {n}" for i, n in enumerate(COCO_NAMES))
    (yolo / "data.yaml").write_text(f"path: {yolo.as_posix()}\ntrain: images/train\nval: images/val\nnames:\n{names}\n")
    if name != "yolo":  # another training set beside the current one; the tests stay as they are
        (DATA / f"summary-{name}.json").write_text(json.dumps({s: dict(c) for s, c in counts.items()}, indent=1))
        return

    # Image-level test sets: a folder of images and a CSV of phone yes/no.
    test_root = DATA / "test"
    if test_root.exists():
        shutil.rmtree(test_root)
    for project, items in tests.items():
        write_image_set(test_root / project, [(it["path"], int(it["phone"]), "") for it in items])
    desk_root = RAW / "roboflow" / "laptop-and-phone-detection"
    desk_files = {p.stem: p for p in desk_root.glob("*/images/*")}
    desk_rows = list(csv.DictReader((HERE / "desk-labels.csv").open()))
    desk_items = unstretch([{"path": desk_files[r["file"]], "source": "laptop-and-phone-detection"} for r in desk_rows])
    write_image_set(test_root / "desk", [(it["path"], int(r["phone"]), "") for it, r in zip(desk_items, desk_rows)])
    val = coco_json("val2017")
    vimages, vanns = coco_index(val)
    if (DATA / "select").exists():
        shutil.rmtree(DATA / "select")
    write_image_set(DATA / "select" / "coco", [(path, 0, "") for path in select_paths])
    write_image_set(test_root / "coco605", [(RAW / "coco" / "val2017" / vimages[i]["file_name"], phone, kind)
                                            for i, phone, kind in coco_605(val)])

    # COCO val boxes for the forgetting check (person and phone mAP).
    cocoval = DATA / "cocoval"
    if cocoval.exists():
        shutil.rmtree(cocoval)
    for n, i in enumerate(coco_val_ids(val)):
        img = vimages[i]
        path = RAW / "coco" / "val2017" / img["file_name"]
        if path.is_file():
            place({"path": path, "boxes": coco_boxes(img, vanns[i]), "source": "cocoval"}, "val", cocoval, n)
    (cocoval / "data.yaml").write_text(f"path: {cocoval.as_posix()}\ntrain: images/val\nval: images/val\nnames:\n{names}\n")

    summary = {split: dict(c) for split, c in counts.items()}
    summary["test"] = {p: {"images": len(v), "with phone": sum(i["phone"] for i in v)} for p, v in tests.items()}
    (DATA / "summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))


def made_from(root: Path) -> dict[str, tuple[Path, str]]:
    """Each placed file's name -> (the file it was made from, route), from data/NAME/sources.csv."""
    file = root / "sources.csv"
    rows = csv.DictReader(file.read_text(encoding="utf-8").splitlines()) if file.is_file() else []
    return {r["image"]: (Path(r["source"]), r["route"]) for r in rows}


def repeat_held(name: str, model: Path, every: int = 2, hard: int = 5, hard_score: float = 0.1) -> None:
    """Repeats in data/NAME's training split: each held picture with no phone `every` times, and `hard`
    times where `model` (through the worker's detector) sees a phone at `hard_score` or more. Most held
    negatives are easy (a pen on a desk, a hand gesture); one round over the set barely moved the run B
    model on the pens it takes for phones, so the ones it gets wrong are shown more often. A squashed picture
    whose shape is not known gets a new random width in every copy (unsquash)."""
    sys.path.insert(0, str(HERE.parent))
    from detectors import UltralyticsYoloDetector

    detector = UltralyticsYoloDetector(model, phone_score=hard_score, person_score=0.99, threads=4, device="cpu")
    img_dir, lbl_dir = DATA / name / "images" / "train", DATA / name / "labels" / "train"
    made = made_from(DATA / name)
    counts = defaultdict(int)
    for img in sorted(img_dir.glob("held-*")):
        label = lbl_dir / (img.stem + ".txt")
        if "_r" in img.stem or any(line.startswith(f"{PHONE} ") for line in label.read_text().splitlines()):
            continue
        is_hard = any(b.class_id == PHONE for b in detector.detect(cv2.imread(str(img))))
        counts["hard" if is_hard else "easy"] += 1
        source, route = made.get(img.name, (None, "link"))
        for r in range(1, hard if is_hard else every):
            copy = img_dir / f"{img.stem}_r{r}{img.suffix}"
            if route.startswith("random"):
                unsquash(source, None, copy.stem, copy)
            elif not copy.exists():
                os.link(img, copy)
            shutil.copy2(label, lbl_dir / f"{img.stem}_r{r}.txt")
    log(f"{name}: held negatives repeated, {counts['hard']} hard x{hard}, {counts['easy']} easy x{every}")


def apply_fixes(name: str, fixes: Path, pool: str = "heldtrain") -> None:
    """Box fixes from an eye check (data/verify/labelfix.csv: image,x1,y1,x2,y2,action,new_label,reason, the box
    in pixels on any hard link of the picture) applied to data/NAME before `repeat`. relabel 1 makes the box a
    phone, on a picture taught from its labels alone ("nodistil-": the teacher missed that phone), and puts
    back a held-pool picture (data/POOL) the build left out, with its old labels, into the split the fixed file
    was in (a squashed one reshaped as its pool item says; never one in data/NAME/excluded.csv);
    relabel 0 and drop take the phone box there away; nophone (the whole picture looked at) takes every phone
    box away and keeps the picture. A fix that takes a picture's last phone (the rest of it was not looked at),
    or a drop or relabel 0 that is not on a labelled phone (something unclear on a picture taught as having
    no phone), takes the picture out, unless a relabel 1 on the same picture makes it a phone picture: that
    wins (until 2026-12-23 six such pictures were lost)."""
    root = DATA / name
    placed = {p.name: p for p in (root / "images").glob("*/*")}
    here = {file_id(p): p for p in placed.values()}
    here |= {file_id(src): placed[n] for n, (src, route) in made_from(root).items() if route != "link" and n in placed}
    pool_file = DATA / pool / "items.json"
    pool_items = {file_id(it["path"]): it for it in json.loads(pool_file.read_text())} if pool_file.is_file() else {}
    ex_file = root / "excluded.csv"
    excluded = {file_id(r["source"]) for r in csv.DictReader(ex_file.read_text(encoding="utf-8").splitlines())} if ex_file.is_file() else set()
    rows = defaultdict(list)
    for r in csv.DictReader(fixes.read_text(encoding="utf-8").splitlines()):
        rows[Path(r["image"])].append(r)
    counts = defaultdict(int)
    for src, fx in rows.items():
        img = here.get(file_id(src))
        phone_fix = any(r["action"] == "relabel" and r["new_label"] == "1" for r in fx)
        if img is None and (not phone_fix or file_id(src) in excluded or file_id(src) not in pool_items):
            counts["picture not in the set"] += len(fx)
            continue
        lbl_src = src.parents[2] / "labels" / src.parent.name / (src.stem + ".txt")
        if img is None:  # left out by the build: back in, from the fixed set's own labels
            split = src.parent.name if src.parent.name in ("train", "val") else "train"
            img = root / "images" / split / f"fixed-{src.stem}.jpg"
            it = pool_items[file_id(src)]
            if it.get("squashed"):
                unsquash(src, it.get("shape"), img.stem, img)
            else:
                img = img.with_suffix(src.suffix)
                os.link(src, img)
            shutil.copy2(lbl_src, root / "labels" / split / (img.stem + ".txt"))
            counts["picture put back"] += 1
        label = root / "labels" / img.parent.name / (img.stem + ".txt")
        h, w = cv2.imread(str(src)).shape[:2]  # the fix's pixels are the fixed file's
        boxes = [(int(v[0]), *map(float, v[1:])) for v in (line.split() for line in label.read_text().splitlines())]
        had_phone, out = any(b[0] == PHONE for b in boxes), False
        for r in fx:
            if r["action"] == "nophone":
                boxes = [b for b in boxes if b[0] != PHONE]
                counts["phones taken away (nophone)"] += 1
                continue
            x1, y1, x2, y2 = (float(r[k]) for k in ("x1", "y1", "x2", "y2"))
            box = ((x1 + x2) / 2 / w, (y1 + y2) / 2 / h, (x2 - x1) / w, (y2 - y1) / h)
            on = [b for b in boxes if b[0] == PHONE and box_iou(b[1:], box) > 0.5]
            if r["action"] == "relabel" and r["new_label"] == "1":
                if not on:
                    boxes.append((PHONE, *box))
                counts["made a phone" if not on else "already a phone"] += 1
            elif on:
                boxes = [b for b in boxes if b not in on]
                counts[f"phone box taken away ({r['action']})"] += 1
                out |= not any(b[0] == PHONE for b in boxes)
            else:
                out = True
                counts[f"{r['action']} not on a labelled phone"] += 1
        if out and not phone_fix:
            img.unlink()
            label.unlink()
            counts["picture taken out"] += 1
            continue
        label.write_text("".join(f"{c} {x:.6f} {y:.6f} {bw:.6f} {bh:.6f}\n" for c, x, y, bw, bh in boxes))
        if not had_phone and any(b[0] == PHONE for b in boxes) and not img.name.startswith("nodistil-"):
            img.rename(img.with_name("nodistil-" + img.name))
            label.rename(label.with_name("nodistil-" + label.name))
    log(f"{name}: fixes from {fixes.name}: {dict(counts)}")


def write_image_set(root: Path, rows: list[tuple[Path, int, str]]) -> None:
    (root / "images").mkdir(parents=True, exist_ok=True)
    with (root / "labels.csv").open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["image", "phone", "kind"])
        for n, (path, phone, kind) in enumerate(rows):
            if not path.is_file():
                continue
            dest = root / "images" / f"{n:05d}{path.suffix.lower()}"
            try:
                os.link(path, dest)
            except OSError:
                shutil.copy2(path, dest)
            writer.writerow([dest.name, phone, kind])


COCO_NAMES = [
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat", "traffic light",
    "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat", "dog", "horse", "sheep", "cow",
    "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella", "handbag", "tie", "suitcase", "frisbee",
    "skis", "snowboard", "sports ball", "kite", "baseball bat", "baseball glove", "skateboard", "surfboard",
    "tennis racket", "bottle", "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple",
    "sandwich", "orange", "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch",
    "potted plant", "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote", "keyboard",
    "cell phone", "microwave", "oven", "toaster", "sink", "refrigerator", "book", "clock", "vase",
    "scissors", "teddy bear", "hair drier", "toothbrush",
]


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "slim":
        write_slim(sys.argv[2])
        return 0
    if len(sys.argv) == 2 and sys.argv[1] == "teacher":
        os.chdir(DATA)
        items = [it for ws, project, role in ROBOFLOW if role == "train" for it in unstretch(roboflow_items(project))] + oi_items()
        teacher_boxes([it["path"] for it in dedupe(items)])
        return 0
    if len(sys.argv) in (4, 5) and sys.argv[1] == "fix":
        apply_fixes(sys.argv[2], Path(sys.argv[3]), *(a[5:] for a in sys.argv[4:5] if a.startswith("pool=")))
        return 0
    if len(sys.argv) == 4 and sys.argv[1] == "repeat":
        repeat_held(sys.argv[2], Path(sys.argv[3]))
        return 0
    if len(sys.argv) in range(3, 9) and sys.argv[1] == "build":
        pool = next((a[5:] for a in sys.argv[4:] if a.startswith("pool=")), "heldtrain")
        build(sys.argv[2], *map(float, sys.argv[3:4]), human_clear="clear" in sys.argv[4:], human_phones="phones" in sys.argv[4:],
              audit="audit" in sys.argv[4:], pool=pool)
        return 0
    if len(sys.argv) != 2 or sys.argv[1] not in ("fetch", "build"):
        print(__doc__)
        return 2
    if sys.argv[1] == "fetch":
        roboflow_fetch()
        coco_fetch()
        oi_fetch()
    else:
        build()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
