#!/usr/bin/env python3
"""Pictures of a person holding something, to measure (and teach) "a thing in a hand is not a phone".

  python held.py fetch      Roboflow sets of held pens, phones, earbuds... into data/raw/held-rf
  python held.py candidates gathers both sets' pictures, fetches Open Images photos, runs the teacher
  python held.py sheets     contact sheets of the test candidates for the eye check (held-cache/review.json)
  python held.py build      the held test set (data/held) and the training pool (data/heldtrain/items.json)
  python held.py shapes     the upload shapes of the squashed Roboflow sets (held-cache/rf-shapes.json)
  python held.py train-candidates POOL; python held.py build-train POOL
                            another training pool, in data/POOL (held7: heldtrain7), from the current rules

Sources and licences go in data/held/SOURCES.md. Nothing here may be in the training data: COCO
pictures come from val2017 (test) only, Open Images ones are checked against data/raw/oi/chosen.json,
and every picture is checked by ahash against data/yolo/images.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # run with -I: only this folder's code
from dataset import KEY_FILE, RAW, download, log

HELD_RF = RAW / "held-rf"

# Roboflow (workspace, project, licence). All open licences, checked through the API on 2026-12-22.
ROBOFLOW = [
    ("selfemployed-3ck72", "general-webcam-dataset", "CC BY 4.0"),
    ("66011545-646", "5class-detection-ver2", "CC BY 4.0"),
    ("hofeework", "pen-detect-kc9uh", "CC BY 4.0"),
    ("lazenca", "holding-hand-only-4riph", "CC BY 4.0"),
    ("hold-item", "hold-oghj8", "CC BY 4.0"),
    ("wangs-work", "hand-phone-detection-b6yl7", "CC BY 4.0"),
    ("maxlee18-98-gmail-com", "holdingphone", "CC BY 4.0"),
    ("handdd", "hand_holds", "CC BY 4.0"),
    ("fyp-vnagc", "pen-pencil-marker", "CC BY 4.0"),
    ("aqeel-nbnlt", "cheat_detection", "CC BY 4.0"),
    ("ser13volk", "detect-object-in-hand", "CC BY 4.0"),
    ("project-iorgd", "study-detection", "CC BY 4.0"),
    ("dsprojects-1ey6h", "hand-object-detection", "CC BY 4.0"),
    ("anirudh-workspace", "phoneinhand", "CC BY 4.0"),
    ("headperson-ur4ur", "hagrid_hand_person_head", "CC BY 4.0"),
    ("vault-p0sju", "hagrid-shrax", "CC BY 4.0"),
    ("behavior-cheating", "exam_cheating-keaor", "CC BY 4.0"),
]


def fetch(only: list[str]) -> None:
    """Like dataset.roboflow_fetch: the latest version's yolov8 export, one folder per project."""
    key = KEY_FILE.read_text(encoding="utf-8").strip()
    for ws, project, _ in ROBOFLOW:
        out = HELD_RF / project
        if (only and project not in only) or (out / "data.yaml").is_file():
            continue
        base = f"https://api.roboflow.com/{ws}/{project}"
        try:
            with urllib.request.urlopen(f"{base}?api_key={key}", timeout=60) as r:
                info = json.load(r)
            version = max(int(v["id"].rsplit("/", 1)[1]) for v in info["versions"])
            for _ in range(60):  # an export not built yet is generated on request
                with urllib.request.urlopen(f"{base}/{version}/yolov8?api_key={key}", timeout=120) as r:
                    export = json.load(r).get("export", {})
                if export.get("link"):
                    break
                time.sleep(5)
            archive = download(export["link"], HELD_RF / f"{project}.zip")
        except (OSError, ValueError, KeyError) as exc:  # the key must not reach the log
            log(f"roboflow {project}: failed ({type(exc).__name__})")
            continue
        with zipfile.ZipFile(archive) as zf:  # some file names pass Windows' 260-character limit
            for member in zf.infolist():
                if member.is_dir():
                    continue
                parts = Path(member.filename).parts
                if ".." in parts or Path(member.filename).is_absolute():
                    continue
                stem, suffix = Path(parts[-1]).stem, Path(parts[-1]).suffix
                if len(stem) > 80:  # image and label share the stem, so both shorten alike
                    stem = stem[:60] + "_" + hashlib.md5(stem.encode()).hexdigest()[:10]
                dest = out.joinpath(*parts[:-1], stem + suffix)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(zf.read(member))
        archive.unlink()
        log(f"roboflow {project} v{version}")


# ---------------------------------------------------------------- candidates

import csv
import random
import re
from collections import defaultdict

from dataset import COCO_INDEX, DATA, OI_IMG, PHONE, ahash, fetch_many

HELD = DATA / "held"
CACHE = DATA / "held-cache"  # teacher scores, review sheets, eye-check verdicts
# Source labels that mean a phone is in the picture (dropping it from the negatives).
PHONE_LABELS = {"phone", "cell phone", "mobile phone", "holding phone", "use_phone", "phone_in_hand", "call"}
# Source label -> kind, for the things people hold.
KINDS = {"pen": "pen", "pencil": "pencil", "marker": "marker", "wallet": "wallet", "keys": "keys",
         "earbud": "earbuds", "earbud case": "earbuds", "earphone": "earbuds", "mouse": "other:mouse",
         "id card": "other:ID card", "holding bottle": "other:bottle", "smoking": "other:cigarette",
         "cheat_paper": "other:paper"}
# Phone labels whose box is not the phone but a region with one in it, so they give no phone box: looked
# at on 2026-12-23, "holding phone" (hold-oghj8) and "use_phone" (exam_cheating) outline the hand and the
# phone, "phone_in_hand" (phoneinhand) the head on a call. The teacher's phone must sit inside each one.
PHONE_REGIONS = {"holding phone", "use_phone", "phone_in_hand"}
# Source label -> COCO class (0-79), for the boxes the training pool keeps.
COCO_OF = {"phone": PHONE, "cell phone": PHONE, "mobile phone": PHONE, "book": 73,
           "laptop": 63, "mouse": 64, "remote control": 65, "mug": 41, "coffee cup": 41, "toothbrush": 79,
           "scissors": 76, "bottle": 39}


def rf_items(project: str) -> list[dict]:
    """One copy of each original frame of a Roboflow export, with its boxes as (name, cx, cy, w, h);
    four-point outlines become their bounding box."""
    root = HELD_RF / project
    text = (root / "data.yaml").read_text(encoding="utf-8")
    names = [n.strip().strip("'\"").lower() for n in re.search(r"names:\s*\[(.*?)\]", text, re.S).group(1).split(",")]
    seen, items = set(), []
    for image in sorted(root.glob("*/images/*")):
        original = re.sub(r"_(jpg|jpeg|png|webp)\.rf\.[0-9a-f]+$", "", image.stem, flags=re.I)
        original = re.sub(r"_(jpg|jpeg|png|webp)_[0-9a-f]{10}$", "", original, flags=re.I)  # shortened names
        label = image.parent.parent / "labels" / (image.stem + ".txt")
        if original in seen or not label.is_file():  # a copy without labels must not hide one with them
            continue
        seen.add(original)
        boxes = []
        for line in label.read_text().splitlines() if label.is_file() else []:
            v = line.split()
            if len(v) == 5:
                boxes.append((names[int(v[0])], *map(float, v[1:])))
            elif len(v) >= 7:  # outline: x y pairs
                xs, ys = list(map(float, v[1::2])), list(map(float, v[2::2]))
                boxes.append((names[int(v[0])], (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, max(xs) - min(xs), max(ys) - min(ys)))
        frame = re.match(r"^(.*)_mp4-(\d+)$", original)
        group = f"{frame.group(1)}:{int(frame.group(2)) // 300}" if frame else original
        items.append({"path": str(image), "boxes": boxes, "labels": {b[0] for b in boxes}, "origin": f"{project}/{original}",
                      "group": f"{project}:{group}", "source": project})
    return items


def overlaps(a: tuple, b: tuple, pad: float = 0.0) -> bool:
    """Two (name, cx, cy, w, h) boxes touch, each grown by `pad` of its size."""
    return (abs(a[1] - b[1]) <= (a[3] + b[3]) * (0.5 + pad)) and (abs(a[2] - b[2]) <= (a[4] + b[4]) * (0.5 + pad))


def held_in_hand(item: dict, names: set[str], hand: str = "hand") -> list[str]:
    hands = [b for b in item["boxes"] if b[0] == hand]
    return [b[0] for b in item["boxes"] if b[0] in names and any(overlaps(b, h, 0.1) for h in hands)]


def label_item(item: dict, kind: str | None) -> dict | None:
    if item["labels"] & PHONE_LABELS:
        item.update(phone=1, kind="phone")
    elif kind:
        item.update(phone=0, kind=kind)
    else:
        return None
    return item


def roboflow_candidates(project: str) -> list[dict]:
    """Each Roboflow set's pictures of a held thing, kind from its labels."""
    out = []
    for it in rf_items(project):
        labels, kind = it["labels"], None
        if project == "general-webcam-dataset":  # a thing counts as held where its box meets a hand's
            held = held_in_hand(it, {"id card", "earphone", "phone"})
            if "phone" in labels and "phone" not in held:
                continue  # a phone lying about: neither a held phone nor a clean negative
            held = [h for h in held if h != "phone"]  # a held phone is labelled by label_item
            kind = KINDS[held[0]] if held else ("hand" if labels == {"hand"} or labels == {"hand", "person"} else None)
        elif project == "study-detection":  # one class a picture, no hands drawn: held is not known
            kind = "pen" if "pen" in labels else None
            it["held_checked"] = False
        elif project.startswith("hagrid"):
            gesture = labels - {"head", "person", "nogesture"}
            if not gesture or "call" in gesture or "1 - call" in gesture:
                continue  # the call sign is a phone-shaped hand: left out of both
            kind = "hand"
        elif project in ("hold-oghj8",):
            if "phone" in labels and "holding phone" not in labels:
                continue
            kind = next((KINDS[n] for n in ("holding bottle", "smoking") if n in labels), None)
        elif project == "exam_cheating-keaor":
            kind = "other:paper" if "cheat_paper" in labels else None
            it["held_checked"] = False
        else:  # 5class, cheat_detection, pen-detect, pen-pencil-marker, phoneinhand: held is checked by eye
            kind = next((KINDS[n] for n in sorted(labels) if n in KINDS), None)
        if label_item(it, kind):
            out.append(it)
    return out


def coco_candidates() -> list[dict]:
    """COCO val2017 photos where a hand-sized object sits at a person's wrist (COCO's own keypoints)."""
    kp = json.loads((RAW / "cocokp" / "annotations" / "person_keypoints_val2017.json").read_text())
    box = json.loads((RAW / "coco" / "annotations" / "boxes_val2017.json").read_text())
    images = {i["id"]: i for i in box["images"]}
    anns, wrists = defaultdict(list), defaultdict(list)
    for a in box["annotations"]:
        anns[a["image_id"]].append(a)
    for a in kp["annotations"]:
        k = a["keypoints"]
        wrists[a["image_id"]] += [(k[3 * j], k[3 * j + 1]) for j in (9, 10) if k[3 * j + 2] > 0]  # left, right wrist
    kinds = {75: "remote", 90: "toothbrush", 87: "scissors", 47: "mug", 77: "phone", 44: "other:bottle",
             46: "other:wine glass", 84: "other:book", 74: "other:mouse", 89: "other:hair drier", 48: "other:fork",
             49: "other:knife", 50: "other:spoon", 52: "other:banana", 53: "other:apple", 54: "other:sandwich",
             60: "other:donut", 85: "other:clock"}
    out = []
    for iid, aa in anns.items():
        img = images[iid]
        phone = any(a["category_id"] == 77 for a in aa)
        held = []
        for a in aa:
            x, y, w, h = a["bbox"]
            if a["category_id"] not in kinds or a.get("iscrowd") or w * h > 0.15 * img["width"] * img["height"]:
                continue
            m = (0.5 if a["category_id"] == 77 else 0.25) * max(w, h) + 4
            if any(x - m <= wx <= x + w + m and y - m <= wy <= y + h + m for wx, wy in wrists[iid]):
                held.append(kinds[a["category_id"]])
        if not held or (phone and "phone" not in held):
            continue
        kind = "phone" if phone else sorted(held, key=lambda k: (k.startswith("other"), k))[0]
        boxes = [(COCO_INDEX[a["category_id"]], (a["bbox"][0] + a["bbox"][2] / 2) / img["width"],
                  (a["bbox"][1] + a["bbox"][3] / 2) / img["height"], a["bbox"][2] / img["width"],
                  a["bbox"][3] / img["height"]) for a in aa if not a.get("iscrowd")]
        out.append({"path": str(RAW / "coco" / "val2017" / img["file_name"]), "phone": int(phone), "kind": kind,
                    "origin": f"coco val2017 {img['file_name']}", "group": f"coco:{iid}", "source": "coco-val2017",
                    "coco_boxes": boxes})
    return out


OI_HELD = {"Pen": "pen", "Remote control": "remote", "Mug": "mug", "Coffee cup": "mug", "Glasses": "glasses",
           "Sunglasses": "glasses", "Toothbrush": "toothbrush", "Scissors": "scissors", "Lipstick": "other:lipstick",
           "Headphones": "other:headphones", "Microphone": "other:microphone", "Mobile phone": "phone"}
OI_PHONES = {"Mobile phone", "Telephone", "Corded phone"}
# Neither a phone nor a clean "no phone": cordless and corded handsets (the audit of 2026-12-23).
OI_LANDLINES = {"Telephone", "Corded phone"}


def oi_candidates(csv_path: Path, split: str, dest: Path) -> list[dict]:
    """Open Images photos where a held-object box overlaps a "Human hand" box. The CSV is streamed: the
    train one is over a gigabyte."""
    names = {r[0]: r[1] for r in csv.reader((RAW / "oi" / "classes.csv").open(encoding="utf-8"))}
    want = set(OI_HELD) | OI_PHONES | {"Human hand"}
    chosen = {k.split("/")[1] for k in json.loads((RAW / "oi" / "chosen.json").read_text())}
    per = defaultdict(list)
    with csv_path.open(encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            n = names.get(r["LabelName"])
            if n in want:
                per[r["ImageID"]].append((n, (float(r["XMin"]) + float(r["XMax"])) / 2, (float(r["YMin"]) + float(r["YMax"])) / 2,
                                          float(r["XMax"]) - float(r["XMin"]), float(r["YMax"]) - float(r["YMin"]), r["IsDepiction"]))
    out = []
    for iid, rows in per.items():
        if iid in chosen or any(r[5] == "1" for r in rows):
            continue
        item = {"boxes": [r[:5] for r in rows]}
        held = held_in_hand(item, set(OI_HELD), "Human hand")
        labels = {r[0] for r in rows}
        if not held or (labels & OI_PHONES and "Mobile phone" not in held) or labels & OI_LANDLINES:
            continue
        phone = bool(labels & OI_PHONES)
        kind = "phone" if phone else OI_HELD[sorted(held, key=lambda n: OI_HELD[n].startswith("other"))[0]]
        out.append({"path": str(dest / f"{iid}.jpg"), "phone": int(phone), "kind": kind, "url": OI_IMG.format(split=split, id=iid),
                    "origin": f"open images {split} {iid}", "group": f"oi:{iid}", "source": f"openimages-{split}",
                    "coco_boxes": [(COCO_OF[r[0].lower()], *r[1:5]) for r in rows if r[0].lower() in COCO_OF]})
    return out


# ---------------------------------------------------------------- the two sets

TEST_RF = ["general-webcam-dataset", "cheat_detection", "5class-detection-ver2", "pen-detect-kc9uh", "pen-pencil-marker",
           "hagrid_hand_person_head"]
# No HaGRID from held7 on (2026-12-23).
TRAIN_RF = ["study-detection", "hold-oghj8", "phoneinhand", "exam_cheating-keaor"]
# Exported stretched to a square ("Resize ... (Stretch)" in README.roboflow.txt); held7 gives them back a shape.
SQUASHED = {"study-detection", "hold-oghj8", "exam_cheating-keaor"}
# Most a source gives the test set per kind, so one source does not swamp it and every picture can be looked at.
TEST_CAP = {("general-webcam-dataset", "phone"): 260, ("general-webcam-dataset", "hand"): 40,
            ("hagrid_hand_person_head", "hand"): 60, ("pen-detect-kc9uh", "pen"): 160}
OTHER_CAP = 25  # "other" kinds from COCO and Open Images in the test set


def thin(items: list[dict], max_bits: int) -> list[dict]:
    """Drop pictures within `max_bits` of 256 of a kept one in the same group (neighbouring video frames)."""
    kept, seen = [], defaultdict(list)
    for it in items:
        h = it["hash"]
        if any(bin(h ^ o).count("1") <= max_bits for o in seen[it["group"]]):
            continue
        seen[it["group"]].append(h)
        kept.append(it)
    return kept


def training_hashes() -> list[int]:
    cache = CACHE / "yolo-hashes.json"
    if not cache.is_file():
        paths = sorted(p for p in (DATA / "yolo" / "images").rglob("*") if p.is_file())
        cache.write_text(json.dumps([h for h in map(ahash, paths) if h is not None]))
    return json.loads(cache.read_text())


def near(h: int, pool: list[int], bits: int = 6) -> bool:
    return any(bin(h ^ o).count("1") <= bits for o in pool)


def hashed(items: list[dict], avoid: list[int]) -> list[dict]:
    """Hash every picture; drop unreadable ones, near-copies within a group, and near-copies of `avoid`."""
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(8) as pool:
        hashes = list(pool.map(lambda it: ahash(Path(it["path"])), items))
    for it, h in zip(items, hashes):
        it["hash"] = h
    items = thin([it for it in items if it["hash"] is not None], 12)
    return [it for it in items if not near(it["hash"], avoid)]


def teacher_phones(items: list[dict]) -> None:
    """YOLO26x's highest phone score on each picture (conf 0.05), cached by path."""
    from ultralytics import YOLO

    cache_file = CACHE / "teacher.json"
    cache = json.loads(cache_file.read_text()) if cache_file.is_file() else {}
    todo = [it["path"] for it in items if it["path"] not in cache]
    if todo:
        import torch

        model, cuda = YOLO(str(DATA / "yolo26x.pt")), torch.cuda.is_available()  # half only on a GPU
        for start in range(0, len(todo), 8):
            for path, r in zip(todo[start:start + 8], model.predict(todo[start:start + 8], imgsz=640, conf=0.05,
                                                                     classes=[PHONE], half=cuda, device=None if cuda else "cpu", verbose=False)):
                cache[path] = round(float(r.boxes.conf.max()), 3) if len(r.boxes) else 0.0
        cache_file.write_text(json.dumps(cache))
    for it in items:
        it["teacher"] = cache[it["path"]]


def test_candidates() -> None:
    """The test set's candidates: fetch the Open Images photos, score them with the teacher."""
    CACHE.mkdir(parents=True, exist_ok=True)
    rng = random.Random(42)
    test = [it for p in TEST_RF for it in roboflow_candidates(p)] + coco_candidates()
    oi_test = []
    for split in ("validation", "test"):
        oi_test += oi_candidates(RAW / "oi" / f"{split}-bbox.csv", split, RAW / "held-oi" / split)
    test += oi_test
    fetch_many([(it["url"], Path(it["path"])) for it in oi_test])
    rng.shuffle(test)
    capped, count = [], defaultdict(int)
    for it in test:
        key = (it["source"], it["kind"]) if (it["source"], it["kind"]) in TEST_CAP else ("*", it["kind"])
        count[key] += 1
        if count[key] <= TEST_CAP.get(key, OTHER_CAP if it["kind"].startswith("other") else 10**6):
            capped.append(it)
    test = hashed([it for it in capped if Path(it["path"]).is_file()], training_hashes())
    teacher_phones(test)
    for n, it in enumerate(test):
        it["id"] = n
    (CACHE / "test-cands.json").write_text(json.dumps(test, default=list))
    log(f"test candidates: {len(test)}")


# Most the training pool takes of one source and kind: the gesture and microphone photos would swamp it.
TRAIN_CAP = {("hagrid-shrax", "hand"): 500, ("openimages-train", "other:microphone"): 200}


def cands_file(pool: str) -> Path:
    return CACHE / ("train-cands.json" if pool == "heldtrain" else f"train-cands-{pool}.json")


def train_candidates(pool: str = "heldtrain") -> None:
    """The training pool's candidates: none within 6 bits of a test-set candidate or of any picture in
    data/test (the phone test sets, which some merged Roboflow sets may contain)."""
    rng = random.Random(42)
    train = [it for p in TRAIN_RF for it in roboflow_candidates(p)]
    oi_train = oi_candidates(RAW / "oitrain" / "train-bbox.csv", "train", RAW / "held-oitrain")
    fetch_many([(it["url"], Path(it["path"])) for it in oi_train])
    train += [it for it in oi_train if Path(it["path"]).is_file()]
    rng.shuffle(train)
    capped, count = [], defaultdict(int)
    for it in train:
        key = (it["source"], it["kind"])
        count[key] += 1
        if count[key] <= TRAIN_CAP.get(key, 10**6):
            capped.append(it)
    train = capped
    avoid = [it["hash"] for it in json.loads((CACHE / "test-cands.json").read_text())]
    avoid += [h for h in map(ahash, (p for p in (DATA / "test").rglob("*") if p.suffix.lower() in (".jpg", ".jpeg", ".png")))
              if h is not None]
    train = hashed(train, avoid)
    cands_file(pool).write_text(json.dumps(train, default=list))
    log(f"training candidates: {len(train)}")


def sheets() -> None:
    """Contact sheets of the test candidates, 30 a sheet, grouped by kind, numbered by candidate id, for
    the eye check; the verdicts go in held-cache/review.json."""
    import cv2
    import numpy as np

    test = json.loads((CACHE / "test-cands.json").read_text())
    test.sort(key=lambda it: (it["kind"], it["source"], it["id"]))
    out = CACHE / "sheets"
    out.mkdir(exist_ok=True)
    T = 300
    for n in range(0, len(test), 30):
        tiles = []
        for it in test[n:n + 30]:
            tile = np.zeros((T, T, 3), np.uint8)
            img = cv2.imread(it["path"])
            if img is not None:
                h, w = img.shape[:2]
                s = T / max(h, w)
                img = cv2.resize(img, (max(1, int(w * s)), max(1, int(h * s))))
                tile[:img.shape[0], :img.shape[1]] = img
            text = f"{it['id']} {it['kind'][:12]} t{it['teacher']:.2f}"
            cv2.putText(tile, text, (3, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 3)
            cv2.putText(tile, text, (3, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)
            tiles.append(tile)
        while len(tiles) % 6:
            tiles.append(np.zeros((T, T, 3), np.uint8))
        grid = np.vstack([np.hstack(tiles[i:i + 6]) for i in range(0, len(tiles), 6)])
        cv2.imwrite(str(out / f"{n // 30:02d}-{test[n]['kind'].replace(':', '_')}.jpg"), grid, [cv2.IMWRITE_JPEG_QUALITY, 85])
    log(f"{len(test)} candidates on {(len(test) + 29) // 30} sheets in {out}")


LICENCE = {"coco-val2017": "CC BY 4.0 (COCO annotations; images under their Flickr licences)",
           "openimages-validation": "CC BY 4.0 annotations, CC BY 2.0 images",
           "openimages-test": "CC BY 4.0 annotations, CC BY 2.0 images",
           "openimages-train": "CC BY 4.0 annotations, CC BY 2.0 images"} | {p: lic for _, p, lic in ROBOFLOW}
URL = {"coco-val2017": "https://cocodataset.org", "openimages-validation": "https://storage.googleapis.com/openimages/web/index.html",
       "openimages-test": "https://storage.googleapis.com/openimages/web/index.html",
       "openimages-train": "https://storage.googleapis.com/openimages/web/index.html"} | {
       p: f"https://universe.roboflow.com/{ws}/{p}" for ws, p, _ in ROBOFLOW}


def build_test() -> None:
    """The held test set from the candidates and the eye check (held-cache/review.json):
    "drop": ids looked at and left out (not held, not the kind, a phone after all, a duplicate...),
    "kind": ids whose kind was corrected, "not_phone": negatives the teacher scored over 0.5 that were
    looked at and hold no phone. A negative the teacher scores over 0.5 is kept only if listed there."""
    import shutil

    test = json.loads((CACHE / "test-cands.json").read_text())
    review = json.loads((CACHE / "review.json").read_text())
    drop, kinds, not_phone = set(review["drop"]), {int(k): v for k, v in review["kind"].items()}, set(review["not_phone"])
    rows = []
    for it in sorted(test, key=lambda it: it["id"]):
        if it["id"] in drop:
            continue
        kind = kinds.get(it["id"], it["kind"])
        phone = int(kind == "phone")
        if not phone and it["teacher"] > 0.5 and it["id"] not in not_phone:
            continue
        rows.append((it, phone, kind))
    if HELD.exists():
        shutil.rmtree(HELD)
    (HELD / "images").mkdir(parents=True)
    with (HELD / "labels.csv").open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["image", "phone", "kind", "source", "licence", "origin"])
        for n, (it, phone, kind) in enumerate(rows):
            name = f"{n:05d}{Path(it['path']).suffix.lower()}"
            shutil.copy2(it["path"], HELD / "images" / name)
            other = f" ({kind.split(':', 1)[1]})" if kind.startswith("other:") else ""
            writer.writerow([name, phone, kind.split(":")[0], it["source"], LICENCE[it["source"]], it["origin"] + other])
    write_sources(HELD, [(it["source"], kind.split(":")[0]) for it, _, kind in rows])
    log(f"held test: {len(rows)} pictures, {sum(r[1] for r in rows)} with a phone")


def write_sources(root: Path, rows: list[tuple[str, str]]) -> None:
    counts = defaultdict(lambda: defaultdict(int))
    for source, kind in rows:
        counts[source][kind] += 1
    lines = ["# Sources", "", "| Source | URL | Licence | Pictures | By kind |", "|---|---|---|---|---|"]
    for source in sorted(counts):
        by_kind = ", ".join(f"{k} {n}" for k, n in sorted(counts[source].items()))
        lines.append(f"| {source} | {URL[source]} | {LICENCE[source]} | {sum(counts[source].values())} | {by_kind} |")
    (root / "SOURCES.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def fetch_shapes() -> None:
    """Each SQUASHED project's pictures as uploaded (name, width, height), from Roboflow's image search, into
    held-cache/rf-shapes.json: the exports were stretched to squares, the uploads were not."""
    key = KEY_FILE.read_text(encoding="utf-8").strip()
    out = {}
    for ws, project, _ in ROBOFLOW:
        if project not in SQUASHED:
            continue
        rows, total = [], 1
        while len(rows) < total:
            body = json.dumps({"offset": len(rows), "limit": 250, "fields": ["name", "width", "height"]}).encode()
            req = urllib.request.Request(f"https://api.roboflow.com/{ws}/{project}/search?api_key={key}", data=body,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=120) as r:
                res = json.load(r)
            rows += res["results"]
            total = res["total"] if res["results"] else len(rows)
        out[project] = [{k: r[k] for k in ("name", "width", "height")} for r in rows]
        log(f"{project}: {len(rows)} uploads")
    (CACHE / "rf-shapes.json").write_text(json.dumps(out))


def norm_name(name: str) -> str:
    """A picture's name as Roboflow's export spells it: anything but letters and digits becomes one dash."""
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]", "-", name.lower())).strip("-")


def shape_of(project: str, original: str, uploads: dict) -> list[int] | None:
    """The upload's width and height for an exported picture, or None where it is not known or the upload is
    itself square (most of those were squares before Roboflow: their shape is lost)."""
    name = norm_name(original)
    found = uploads[project].get(name)
    if found is None and re.search(r"-[0-9a-f]{10}$", name) and len(name) > 60:  # a name held.fetch cut short
        found = {s for k, v in uploads[project].items() if k.startswith(name[:50]) for s in v}
    shapes = {s for s in found or () if s[0] != s[1]}
    return list(next(iter(shapes))) if len(shapes) == 1 else None


def build_train(pool: str = "heldtrain") -> None:
    """The training pool as a list: every candidate not near a test picture, with the source's boxes of
    COCO classes (people are left to the teacher, as in dataset.py). Any pool but "heldtrain" (held2 to held6)
    gives each SQUASHED picture its upload's shape where known (held-cache/rf-shapes.json, `held.py shapes`)."""
    train = json.loads(cands_file(pool).read_text())
    if pool != "heldtrain":
        uploads = {}
        for project, rows in json.loads((CACHE / "rf-shapes.json").read_text()).items():
            uploads[project] = defaultdict(set)
            for r in rows:
                uploads[project][norm_name(Path(r["name"]).stem)].add((r["width"], r["height"]))
    negatives = [it for it in train if not it["phone"]]
    teacher_phones(negatives)  # a picture with no phone label may still show one: drop those the teacher sees
    dropped = [it for it in negatives if it["teacher"] > 0.5]
    log(f"dropped {len(dropped)} pictures with no phone label that the teacher scores above 0.5")
    train = [it for it in train if it["phone"] or it["teacher"] <= 0.5]
    items = []
    for it in train:
        boxes = [[COCO_OF[b[0]], *b[1:5]] for b in it.get("boxes", []) if b[0] in COCO_OF]
        boxes += [list(b) for b in it.get("coco_boxes", [])]
        regions = [list(b[1:5]) for b in it.get("boxes", []) if b[0] in PHONE_REGIONS]
        if it["phone"] and not regions and not any(b[0] == PHONE for b in boxes):  # it would be taught as no phone
            raise ValueError(f"{it['origin']}: a phone picture with no phone box, labels {sorted({b[0] for b in it.get('boxes', [])})}")
        items.append({"path": str(Path(it["path"]).resolve()), "phone": it["phone"], "kind": it["kind"].split(":")[0],
                      "source": it["source"], "licence": LICENCE[it["source"]], "group": it["group"],
                      "origin": it["origin"], "held_checked": it.get("held_checked", True), "teacher": it.get("teacher"),
                      "boxes": boxes, "phone_regions": regions})
        if pool != "heldtrain" and it["source"] in SQUASHED:
            items[-1]["squashed"], items[-1]["shape"] = True, shape_of(it["source"], it["origin"].split("/", 1)[1], uploads)
    out = DATA / pool
    out.mkdir(parents=True, exist_ok=True)
    (out / "items.json").write_text(json.dumps(items, indent=0))
    write_sources(out, [(it["source"], it["kind"]) for it in items])
    log(f"held training pool: {len(items)} pictures, {sum(it['phone'] for it in items)} with a phone")


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "fetch":
        fetch(sys.argv[2:])
    elif cmd == "candidates":
        test_candidates()
        train_candidates()
    elif cmd == "train-candidates":
        train_candidates(*sys.argv[2:3])
    elif cmd == "shapes":
        fetch_shapes()
    elif cmd == "sheets":
        sheets()
    elif cmd == "build":
        build_test()
        build_train()
    elif cmd == "build-test":
        build_test()
    elif cmd == "build-train":
        build_train(*sys.argv[2:3])
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
