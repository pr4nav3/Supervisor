#!/usr/bin/env python3
"""Everyday desk things as "not a phone", for the phone verifier's training pools. Run in .venv-train.

  python verifier_extra.py real-pick     chooses Open Images train and COCO train2017 pictures of look-alikes
                                          with no phone in them (data/verify/everyday-pick.json)
  python verifier_extra.py real-fetch    downloads them into data/raw/everyday (resumable)
  python verifier_extra.py real-index    drops pictures the teacher sees a phone in, runs the shipped detector,
                                          writes data/verify/train-everyday.csv and sheets of its surest boxes
  python verifier_extra.py syn-make      inpaints the phone in training pictures of a phone in a hand into
                                          another thing (earbuds case, wallet...), into data/verify/synthetic
  python verifier_extra.py syn-sheets    contact sheets of the inpainted pictures, for the eye check
  python verifier_extra.py objects-pick  Roboflow object sets (data/raw/objects-rf, candidates.csv) as the data
                                          audit allows (data/verify/audit): earbuds cases, wallets, power banks,
                                          remotes; whole objects held out (data/verify/objects-pick.csv)
  python verifier_extra.py objects-index ONNX [TAG]  the picked pictures through a detector (the worker's decode;
                                          re-run it for each new detector): data/verify/train-objects[-TAG].csv
                                          and val-objects[-TAG].csv (the held-out objects)
  python verifier_extra.py syn-index     the kept ones (data/verify/synthetic/review.txt: the eye check) through
                                          the detector, into data/verify/train-synthetic.csv

Index format and crop: see the verifier conventions (one row per box, boxes in original pixels).
Only training splits: Open Images train, COCO train2017, data/held5 train. No picture already used by
dataset.py or held.py (data/raw/oi/chosen.json, data/raw/held-oi*, data/heldtrain, every COCO train
picture already on disk) and none within 6 bits of ahash of a test picture.
Licences: Open Images annotations CC BY 4.0, images CC BY 2.0; COCO CC BY 4.0 (images under their
Flickr licences). Inpainting model: see INPAINT below.
"""

from __future__ import annotations

import csv
import json
import random
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # run with -I: only this folder's code
from dataset import COCO_IMG, DATA, OI_IMG, PHONE, RAW, ahash, coco_json, fetch_many, log

VERIFY = DATA / "verify"
EVERYDAY = RAW / "everyday"
DETECTOR = Path(__file__).resolve().parent.parent / "models" / "yolo26s.onnx"
CAND_SCORE, CAND_TOP, APP_SCORE = 0.02, 3, 0.24
PER_KIND = 150
MIN_SIDE, MAX_SIDE = 0.04, 0.6  # the object's long side, as a share of the picture's long side
# Open Images train boxes are not exhaustive, and the eye check of the detector's surest boxes found phones
# nobody labelled (at an ear, on a desk, a lock screen). A picture goes if the teacher sees a phone at
# TEACHER_DOUBT or more anywhere but on a labelled look-alike (a tablet or calculator it takes for a phone is
# the point of the set), or one at TEACHER_DROP or more anywhere. data/verify/everyday-drop.txt: groups
# dropped by eye.
TEACHER_DOUBT, TEACHER_DROP = 0.25, 0.7
COLUMNS = ["image", "x1", "y1", "x2", "y2", "label", "source", "group", "kind", "det", "origin"]

# Open Images class -> kind. No wallet, power bank or earbuds case exists among its boxable classes.
OI_KINDS = {"Remote control": "remote", "Calculator": "calculator", "Digital clock": "clock", "Alarm clock": "clock",
            "Watch": "watch", "Computer mouse": "mouse", "Book": "book", "Mug": "mug", "Coffee cup": "mug",
            "Glasses": "glasses", "Sunglasses": "glasses", "Pencil case": "pencil case", "Cosmetics": "cosmetics",
            "Lipstick": "cosmetics", "Face powder": "cosmetics", "Perfume": "cosmetics", "Tablet computer": "tablet",
            "Camera": "camera", "Flashlight": "flashlight", "Headphones": "headphones", "Box": "box",
            "Envelope": "envelope", "Coin": "coin", "Toothbrush": "toothbrush", "Scissors": "scissors",
            "Stapler": "stapler", "Adhesive tape": "tape", "Eraser": "eraser", "Ruler": "ruler",
            "Microphone": "microphone"}
OI_PHONES = {"Mobile phone", "Telephone", "Corded phone", "Ipod"}
OI_PEOPLE = {"Person", "Man", "Woman", "Boy", "Girl", "Human face"}
# COCO category id -> kind; 77 (cell phone) rules a picture out.
COCO_KINDS = {75: "remote", 74: "mouse", 84: "book", 47: "mug", 85: "clock", 87: "scissors", 90: "toothbrush"}
COCO_PHONE, COCO_PERSON = 77, 1


def write_index(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, COLUMNS)
        w.writeheader()
        w.writerows(rows)


def test_hashes() -> list[int]:
    """ahash of every test picture (held, desk and the phone tests, proctoring validation, everyday, fresh), cached."""
    cache = VERIFY / "test-hashes.json"
    if not cache.is_file():
        roots = [DATA / "held", DATA / "test", DATA / "sets" / "proctval", DATA / "everyday", DATA / "fresh"]
        paths = [p for r in roots for p in r.rglob("*") if p.suffix.lower() in (".jpg", ".jpeg", ".png")]
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps([h for h in map(ahash, paths) if h is not None]))
    return json.loads(cache.read_text())


# ---------------------------------------------------------------- real pictures


def used_oi() -> set[str]:
    used = {k.split("/")[1] for k in json.loads((RAW / "oi" / "chosen.json").read_text())}
    for d in ("held-oi", "held-oitrain"):
        used |= {p.stem for p in (RAW / d).rglob("*.jpg")}
    items = DATA / "heldtrain" / "items.json"
    if items.is_file():
        used |= {Path(it["path"]).stem for it in json.loads(items.read_text()) if it["source"].startswith("openimages")}
    return used


def oi_pick() -> list[dict]:
    """Open Images train pictures with a look-alike box (not a group, not a depiction) of the right size and
    no phone, telephone or iPod box anywhere. The CSV (1.2 GB) is streamed."""
    names = {r[0]: r[1] for r in csv.reader((RAW / "oi" / "classes.csv").open(encoding="utf-8"))}
    look = {m for m, n in names.items() if n in OI_KINDS}
    phone = {m for m, n in names.items() if n in OI_PHONES}
    people = {m for m, n in names.items() if n in OI_PEOPLE}
    hand = next(m for m, n in names.items() if n == "Human hand")
    boxes, bad, person, hands = defaultdict(list), set(), set(), defaultdict(list)
    with (RAW / "oitrain" / "train-bbox.csv").open(encoding="utf-8") as fh:
        next(fh)
        for line in fh:
            v = line.rstrip("\n").split(",")
            label = v[2]
            if label in phone:
                bad.add(v[0])
            elif label in look:
                if v[11] == "1":
                    bad.add(v[0])
                else:
                    boxes[v[0]].append((names[label], *map(float, (v[4], v[6], v[5], v[7])), v[10] == "1"))
            elif label in people:
                person.add(v[0])
            elif label == hand:
                hands[v[0]].append(tuple(map(float, (v[4], v[6], v[5], v[7]))))
    used = used_oi()
    out = []
    for iid, bb in boxes.items():
        if iid in bad or iid in used:
            continue
        for name, x1, y1, x2, y2, group in bb:  # sizes as a share of the side; checked again in pixels later
            if group or not MIN_SIDE <= max(x2 - x1, y2 - y1) <= MAX_SIDE:
                continue
            held = any(min(x2, h[2]) > max(x1, h[0]) and min(y2, h[3]) > max(y1, h[1]) for h in hands.get(iid, ()))
            out.append({"id": iid, "kind": OI_KINDS[name], "class": name, "box": [x1, y1, x2, y2],
                        "rank": 2 if held else int(iid in person),
                        "others": [[OI_KINDS[n], a, b, c, d] for n, a, b, c, d, g in bb],
                        "source": "oitrain", "url": OI_IMG.format(split="train", id=iid),
                        "path": str(EVERYDAY / "oi" / f"{iid}.jpg")})
    log(f"open images train: {len(out)} usable boxes in {len({o['id'] for o in out})} pictures")
    return out


def coco_pick() -> list[dict]:
    train = coco_json("train2017")
    images = {i["id"]: i for i in train["images"]}
    anns = defaultdict(list)
    for a in train["annotations"]:
        anns[a["image_id"]].append(a)
    held_out = json.loads((DATA / "coco-heldout.json").read_text())
    used = set(held_out["mine"]) | set(held_out["select"])
    on_disk = {p.name for p in (RAW / "coco" / "train2017").iterdir()}
    out = []
    for iid, aa in anns.items():
        img = images[iid]
        if iid in used or img["file_name"] in on_disk or any(a["category_id"] == COCO_PHONE for a in aa):
            continue
        W, H = img["width"], img["height"]
        others = [[COCO_KINDS[a["category_id"]], a["bbox"][0] / W, a["bbox"][1] / H, (a["bbox"][0] + a["bbox"][2]) / W,
                   (a["bbox"][1] + a["bbox"][3]) / H] for a in aa if a["category_id"] in COCO_KINDS]
        person = any(a["category_id"] == COCO_PERSON for a in aa)
        for a in aa:
            if a["category_id"] not in COCO_KINDS or a.get("iscrowd"):
                continue
            x, y, w, h = a["bbox"]
            if not MIN_SIDE <= max(w, h) / max(W, H) <= MAX_SIDE:
                continue
            out.append({"id": str(iid), "kind": COCO_KINDS[a["category_id"]], "class": a["category_id"],
                        "box": [x / W, y / H, (x + w) / W, (y + h) / H], "rank": int(person), "others": others,
                        "source": "coco-train", "url": COCO_IMG.format(split="train2017", name=img["file_name"]),
                        "path": str(EVERYDAY / "coco" / img["file_name"])})
    log(f"coco train2017: {len(out)} usable boxes in {len({o['id'] for o in out})} pictures")
    return out


def real_pick() -> None:
    """Up to PER_KIND pictures a kind, one box each, a picture in one kind only, rarest kinds first.
    Pictures with the thing in a hand come first, then with a person in them, then the rest; where
    both sources have a kind, they share it."""
    rng = random.Random(7)
    boxes = oi_pick() + coco_pick()
    rng.shuffle(boxes)
    by_kind = defaultdict(list)
    for b in boxes:
        by_kind[b["kind"]].append(b)
    taken, chosen = set(), []
    for kind in sorted(by_kind, key=lambda k: len({b["id"] for b in by_kind[k]})):
        pool = sorted(by_kind[kind], key=lambda b: -b["rank"])
        srcs = {b["source"] for b in pool}
        got = []
        for src in sorted(srcs):
            share = PER_KIND // len(srcs) if len(srcs) > 1 else PER_KIND
            for b in pool:
                if len([g for g in got if g["source"] == src]) >= share:
                    break
                if b["source"] == src and (src, b["id"]) not in taken:
                    taken.add((src, b["id"]))
                    got.append(b)
        for b in pool:  # one source short: the other fills up
            if len(got) >= PER_KIND:
                break
            if (b["source"], b["id"]) not in taken:
                taken.add((b["source"], b["id"]))
                got.append(b)
        chosen += got
        log(f"  {kind}: {len(got)} of {len({b['id'] for b in pool})} pictures, "
            f"{sum(b['rank'] == 2 for b in got)} in a hand, {sum(b['rank'] >= 1 for b in got)} with a person")
    VERIFY.mkdir(parents=True, exist_ok=True)
    (VERIFY / "everyday-pick.json").write_text(json.dumps(chosen))
    log(f"{len(chosen)} pictures chosen")


def real_fetch() -> None:
    chosen = json.loads((VERIFY / "everyday-pick.json").read_text())
    fetch_many([(c["url"], Path(c["path"])) for c in chosen])


def teacher_phones(paths: list[str], cache_file: Path) -> dict[str, list[list[float]]]:
    """YOLO26x's phone boxes on each picture (conf 0.05), as [x1, y1, x2, y2, score] in fractions of the
    picture, cached by path."""
    cache = json.loads(cache_file.read_text()) if cache_file.is_file() else {}
    todo = [p for p in paths if p not in cache]
    if todo:
        import torch
        from ultralytics import YOLO

        torch.set_num_threads(4)
        model = YOLO(str(DATA / "yolo26x.pt"))
        for start in range(0, len(todo), 8):
            for path, r in zip(todo[start:start + 8], model.predict(todo[start:start + 8], imgsz=640, conf=0.05,
                                                                     classes=[PHONE], half=True, verbose=False)):
                cache[path] = [[round(v, 4) for v in b] + [round(c, 3)] for b, c in zip(r.boxes.xyxyn.tolist(), r.boxes.conf.tolist())]
        cache_file.write_text(json.dumps(cache))
    return {p: cache[p] for p in paths}


def teacher_max(paths: list[str], cache_file: Path) -> dict[str, float]:
    return {p: max((b[4] for b in bb), default=0.0) for p, bb in teacher_phones(paths, cache_file).items()}


def detector():
    sys.path.insert(0, str(DETECTOR.parent.parent))
    from detectors import CELL_PHONE_CLASS, UltralyticsYoloDetector

    det = UltralyticsYoloDetector(DETECTOR, phone_score=CAND_SCORE, person_score=1.1, threads=4, device="cpu")

    def candidates(img) -> list[tuple[float, float, float, float, float]]:
        boxes = sorted((b for b in det.detect(img) if b.class_id == CELL_PHONE_CLASS), key=lambda b: -b.score)
        return [(b.x, b.y, b.x + b.w, b.y + b.h, b.score) for b in boxes[:CAND_TOP]]

    return candidates


def iou(a, b) -> float:
    w, h = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    i = max(w, 0) * max(h, 0)
    return i / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - i + 1e-9)


def kind_of(box, others: list[tuple[str, list[float]]]) -> str:
    """The kind of the labelled thing a detector box sits on: best IoU, else the one holding its centre."""
    best = max(((iou(box, o), k) for k, o in others), default=(0, ""))
    if best[0] > 0.2:
        return best[1]
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    inside = [(abs((o[2] - o[0]) * (o[3] - o[1])), k) for k, o in others if o[0] <= cx <= o[2] and o[1] <= cy <= o[3]]
    return min(inside)[1] if inside else "other"


def real_index() -> None:
    import cv2

    chosen = [c for c in json.loads((VERIFY / "everyday-pick.json").read_text()) if Path(c["path"]).is_file()]
    avoid = test_hashes()
    kept = []
    for c in chosen:
        h = ahash(Path(c["path"]))
        if h is not None and all(bin(h ^ o).count("1") > 6 for o in avoid):
            kept.append(c)
    log(f"{len(chosen)} pictures on disk, {len(chosen) - len(kept)} unreadable or near a test picture")
    teacher = teacher_phones([c["path"] for c in kept], VERIFY / "everyday-teacher.json")
    drop_file = VERIFY / "everyday-drop.txt"
    by_eye = {l.split("#")[0].strip() for l in drop_file.read_text().splitlines()} if drop_file.is_file() else set()

    def doubted(c: dict) -> str:
        if f"{'oi' if c['source'] == 'oitrain' else 'coco'}:{c['id']}" in by_eye:
            return "by eye"
        for b in teacher[c["path"]]:
            if b[4] >= TEACHER_DROP or (b[4] >= TEACHER_DOUBT and not any(iou(b, o[1:]) > 0.4 for o in c["others"])):
                return "teacher"
        return ""

    why = {c["path"]: doubted(c) for c in kept}
    log("pictures left out, teacher / by eye: " + ", ".join(
        f"{k} {sum(why[c['path']] == 'teacher' for c in kept if c['kind'] == k)} / {sum(why[c['path']] == 'by eye' for c in kept if c['kind'] == k)}"
        for k in sorted({c["kind"] for c in kept})))
    kept = [c for c in kept if not why[c["path"]]]
    cand = detector()
    rows, stats, sure = [], defaultdict(Counter), []
    for c in kept:
        img = cv2.imread(c["path"])
        H, W = img.shape[:2]
        x1, y1, x2, y2 = c["box"][0] * W, c["box"][1] * H, c["box"][2] * W, c["box"][3] * H
        if max(x2 - x1, y2 - y1) < MIN_SIDE * max(W, H):
            continue
        group = f"{'oi' if c['source'] == 'oitrain' else 'coco'}:{c['id']}"
        base = {"image": str(Path(c["path"]).resolve()), "label": 0, "source": c["source"], "group": group}
        rows.append(base | {"x1": round(x1, 1), "y1": round(y1, 1), "x2": round(x2, 1), "y2": round(y2, 1),
                            "kind": c["kind"], "det": "", "origin": "gt"})
        others = [(k, [a * W, b * H, cc * W, d * H]) for k, a, b, cc, d in c["others"]]
        st = stats[c["kind"]]
        st["pictures"] += 1
        for bx in cand(img):
            k = kind_of(bx, others)
            rows.append(base | {"x1": round(bx[0], 1), "y1": round(bx[1], 1), "x2": round(bx[2], 1), "y2": round(bx[3], 1),
                                "kind": k, "det": round(bx[4], 4), "origin": "detector"})
            st["candidates"] += 1
            st["on the thing"] += k == c["kind"]
            st["app"] += bx[4] >= APP_SCORE
            if bx[4] >= APP_SCORE:
                sure.append((c["path"], bx, k))
    write_index(VERIFY / "train-everyday.csv", rows)
    lines = ["kind | pictures | detector candidates | on the thing | >= 0.24", "---|---|---|---|---"]
    for k in sorted(stats):
        s = stats[k]
        lines.append(f"{k} | {s['pictures']} | {s['candidates']} | {s['on the thing']} | {s['app']}")
    tot = sum(stats.values(), Counter())
    lines.append(f"all | {tot['pictures']} | {tot['candidates']} | {tot['on the thing']} | {tot['app']}")
    (VERIFY / "train-everyday-stats.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    crop_sheets([(p, b[:4], f"{k[:10]} {b[4]:.2f}") for p, b, k in sorted(sure, key=lambda s: -s[1][4])],
                VERIFY / "sheets", "everyday-sure")


def crop(img, b, f=1.8, S=224):
    """The verifier's crop (conventions: cands.py crop())."""
    import cv2
    import numpy as np

    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    s = max(b[2] - b[0], b[3] - b[1], 24) * f
    M = np.float32([[S / s, 0, S / 2 - cx * S / s], [0, S / s, S / 2 - cy * S / s]])
    return cv2.warpAffine(img, M, (S, S), flags=cv2.INTER_AREA if s > S else cv2.INTER_CUBIC, borderValue=(114, 114, 114))


def crop_sheets(items: list[tuple[str, list, str]], out: Path, name: str, per: int = 48) -> None:
    import cv2
    import numpy as np

    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob(f"{name}-*.jpg"):
        old.unlink()
    for n in range(0, len(items), per):
        tiles = []
        for i, (path, b, text) in enumerate(items[n:n + per]):
            t = crop(cv2.imread(path), b, S=200)
            cv2.putText(t, f"{n + i} {text}", (3, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (0, 0, 0), 3)
            cv2.putText(t, f"{n + i} {text}", (3, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (0, 255, 255), 1)
            tiles.append(t)
        while len(tiles) % 8:
            tiles.append(np.zeros_like(tiles[0]))
        grid = np.vstack([np.hstack(tiles[i:i + 8]) for i in range(0, len(tiles), 8)])
        cv2.imwrite(str(out / f"{name}-{n // per:02d}.jpg"), grid, [cv2.IMWRITE_JPEG_QUALITY, 85])
    log(f"{len(items)} crops on {(len(items) + per - 1) // per} sheets in {out}")


# ---------------------------------------------------------------- synthetic pictures

# Stable Diffusion 1.5 inpainting, fp16 weights only (about 2.1 GB, under 3 GB of GPU memory with the parts
# not in use kept on the CPU). Licence: CreativeML OpenRAIL-M. The model page's maintained copy: RunwayML's
# original repository was taken down in 2024 and Hugging Face points to this one.
INPAINT = "stable-diffusion-v1-5/stable-diffusion-inpainting"
SYN = VERIFY / "synthetic"
SYN_KINDS = {
    "earbuds case": "a small white wireless earbuds charging case held in the hand",
    "wallet": "a brown leather wallet held in the hand",
    "power bank": "a small black portable power bank battery held in the hand",
    "calculator": "a small pocket calculator with buttons held in the hand",
    "remote": "a black TV remote control with buttons held in the hand",
}
NEGATIVE = "phone, smartphone, mobile phone, cell phone, screen, display, touchscreen, cartoon, drawing, text, deformed"
SYN_PER_SOURCE = 150  # pictures from each of the two pools below


def phone_sources() -> list[dict]:
    """Training pictures of a phone in a hand. The proctoring desk frames in data/held5's training split
    (the closest to a webcam frame; group from the original frame name, found by hard link) and the held
    training pool's phones (data/heldtrain, group as there). Phone boxes: held5's labels (the teacher's) and
    the held pool's own."""
    import os
    import re

    rng = random.Random(11)
    out = []
    raw = {os.stat(p).st_ino: p for p in (DATA / "unstretched" / "online-proctoring-system-x27ou").iterdir()}
    proct = []
    for img in sorted((DATA / "held5" / "images" / "train").glob("*online-proct_*")):
        if "_r" in img.stem:
            continue
        lab = DATA / "held5" / "labels" / "train" / (img.stem + ".txt")
        boxes = [list(map(float, l.split()[1:])) for l in lab.read_text().splitlines() if l.startswith(f"{PHONE} ")]
        orig = raw.get(os.stat(img).st_ino)
        if len(boxes) != 1 or orig is None:
            continue
        name = re.sub(r"_(jpg|jpeg|png)\.rf\.[0-9a-f]+$", "", orig.stem)
        frame = re.match(r"^(.*)_mp4-(\d+)$", name)
        group = f"{frame.group(1)}:{int(frame.group(2)) // 300}" if frame else name
        proct.append({"path": str(img.resolve()), "box": boxes[0], "group": f"online-proctoring-system-x27ou:{group}"})
    held = [{"path": it["path"], "box": [b[1:] for b in it["boxes"] if b[0] == PHONE][0], "group": f"held:{it['group']}"}
            for it in json.loads((DATA / "heldtrain" / "items.json").read_text())
            if it["phone"] and sum(b[0] == PHONE for b in it["boxes"]) == 1]
    for pool, per_group in ((proct, 6), (held, 2)):
        pool = [p for p in pool if 0.06 <= max(p["box"][2], p["box"][3]) <= 0.5]  # room to paint, not the whole frame
        rng.shuffle(pool)
        seen = Counter()
        for p in pool:  # spread over groups: a few pictures of one stretch of video (300 frames) at most
            if seen[p["group"]] < per_group and sum(seen.values()) < SYN_PER_SOURCE:
                seen[p["group"]] += 1
                out.append(p)
    rng.shuffle(out)
    log(f"phone sources: {len(proct)} proctoring frames, {len(held)} held pool pictures; {len(out)} taken")
    return out


def syn_make(limit: int = 0) -> None:
    """Each source picture's phone, painted over as another thing. A square around the phone (three times
    its long side) goes through the model at 512 px; the mask is the phone box grown by 15 % of its size; only
    the masked part, feathered, goes back into the original, so the rest of the picture is untouched."""
    import cv2
    import numpy as np
    import torch
    from diffusers import StableDiffusionInpaintPipeline
    from PIL import Image

    torch.set_num_threads(4)
    pipe = StableDiffusionInpaintPipeline.from_pretrained(INPAINT, torch_dtype=torch.float16, variant="fp16",
                                                          safety_checker=None, requires_safety_checker=False)
    pipe.set_progress_bar_config(disable=True)
    with torch.no_grad():  # the prompts are encoded once, then the text encoder leaves the GPU
        pipe.text_encoder.to("cuda")
        embeds = {k: pipe.encode_prompt(f"photo, {p}, webcam picture", "cuda", 1, True, NEGATIVE) for k, p in SYN_KINDS.items()}
    pipe.text_encoder = None
    torch.cuda.empty_cache()
    pipe.to("cuda")
    SYN.mkdir(parents=True, exist_ok=True)
    sources = phone_sources()[:limit or None]
    t0 = time.time()
    kinds = list(SYN_KINDS)
    made = []
    gen = torch.Generator("cpu").manual_seed(5)
    for n, s in enumerate(sources):
        kind = kinds[n % len(kinds)]
        dest = SYN / f"{n:04d}.jpg"
        img = cv2.imread(s["path"])
        H, W = img.shape[:2]
        cx, cy, bw, bh = s["box"][0] * W, s["box"][1] * H, s["box"][2] * W, s["box"][3] * H
        g = 0.15
        m = [max(0, cx - bw * (0.5 + g) - 2), max(0, cy - bh * (0.5 + g) - 2),
             min(W, cx + bw * (0.5 + g) + 2), min(H, cy + bh * (0.5 + g) + 2)]
        side = min(max(3 * max(bw, bh), 160), max(W, H))
        x0 = int(min(max(cx - side / 2, 0), max(W - side, 0)))
        y0 = int(min(max(cy - side / 2, 0), max(H - side, 0)))
        sw, sh = int(min(side, W - x0)), int(min(side, H - y0))
        mask = np.zeros((H, W), np.uint8)
        mask[int(m[1]):int(np.ceil(m[3])), int(m[0]):int(np.ceil(m[2]))] = 255
        if not dest.is_file():
            region = img[y0:y0 + sh, x0:x0 + sw]
            S = 512
            r = cv2.resize(region, (S, S), interpolation=cv2.INTER_CUBIC if max(sw, sh) < S else cv2.INTER_AREA)
            mr = cv2.resize(mask[y0:y0 + sh, x0:x0 + sw], (S, S), interpolation=cv2.INTER_NEAREST)
            res = pipe(prompt_embeds=embeds[kind][0], negative_prompt_embeds=embeds[kind][1], image=Image.fromarray(r[:, :, ::-1]), mask_image=Image.fromarray(mr), height=S, width=S,
                       num_inference_steps=30, guidance_scale=7.5, generator=gen).images[0]
            back = cv2.resize(np.array(res)[:, :, ::-1], (sw, sh), interpolation=cv2.INTER_AREA)
            soft = cv2.GaussianBlur(cv2.dilate(mask, np.ones((5, 5), np.uint8)), (7, 7), 0)[y0:y0 + sh, x0:x0 + sw, None] / 255.0
            out = img.copy()
            out[y0:y0 + sh, x0:x0 + sw] = (soft * back + (1 - soft) * region).astype(np.uint8)
            cv2.imwrite(str(dest), out, [cv2.IMWRITE_JPEG_QUALITY, 95])
        made.append({"image": str(dest.resolve()), "source": s["path"], "group": s["group"], "kind": kind,
                     "box": [round(v, 1) for v in m], "region": [x0, y0, sw, sh]})
        if n % 25 == 0:
            log(f"  {n + 1} of {len(sources)}, {time.time() - t0:.0f} s, GPU peak {torch.cuda.max_memory_allocated() / 2**30:.2f} GB")
    (SYN / "made.json").write_text(json.dumps(made, indent=0))
    log(f"{len(made)} pictures in {SYN}")


def syn_sheets() -> None:
    """Before and after, side by side: the region around the painted box in the source and in the result.
    The teacher's phone score on the result goes on the tile; a picture with a teacher phone at TEACHER_DOUBT or more
    anywhere is dropped anyway (the source had one phone, the painted one)."""
    import cv2
    import numpy as np

    made = json.loads((SYN / "made.json").read_text())
    teacher = teacher_max([m["image"] for m in made], SYN / "teacher.json")
    out = VERIFY / "sheets"
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("synthetic-*.jpg"):
        old.unlink()
    per = 24
    for n in range(0, len(made), per):
        tiles = []
        for i, m in enumerate(made[n:n + per]):
            b = m["box"]
            pair = []
            for path in (m["source"], m["image"]):
                pair.append(crop(cv2.imread(path), b, f=2.2, S=200))
            t = np.hstack(pair)
            text = f"{n + i} {m['kind'][:10]} t{teacher[m['image']]:.2f}"
            cv2.putText(t, text, (3, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 0), 3)
            cv2.putText(t, text, (3, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 255), 1)
            tiles.append(cv2.copyMakeBorder(t, 2, 2, 2, 2, cv2.BORDER_CONSTANT, value=(255, 255, 255)))
        while len(tiles) % 4:
            tiles.append(np.zeros_like(tiles[0]))
        grid = np.vstack([np.hstack(tiles[i:i + 4]) for i in range(0, len(tiles), 4)])
        cv2.imwrite(str(out / f"synthetic-{n // per:02d}.jpg"), grid, [cv2.IMWRITE_JPEG_QUALITY, 85])
    log(f"{len(made)} pictures on {(len(made) + per - 1) // per} sheets; teacher >= {TEACHER_DOUBT} on "
        f"{sum(teacher[m['image']] >= TEACHER_DOUBT for m in made)}")


def syn_index() -> None:
    import cv2

    made = json.loads((SYN / "made.json").read_text())
    teacher = teacher_max([m["image"] for m in made], SYN / "teacher.json")
    # The eye check, one picture a line: "ID drop # reason", or "ID KIND" where the painted thing came out as
    # something else (an empty hand: "hand").
    drop_file = SYN / "review.txt"
    drop, kinds = set(), {}
    for line in drop_file.read_text().splitlines() if drop_file.is_file() else []:
        v = line.split("#")[0].split(None, 1)
        if len(v) == 2 and v[1].strip() == "drop":
            drop.add(int(v[0]))
        elif len(v) == 2:
            kinds[int(v[0])] = v[1].strip()
    cand = detector()
    rows, stats = [], defaultdict(Counter)
    for n, m in enumerate(made):
        m["kind"] = kinds.get(n, m["kind"])
        st = stats[m["kind"]]
        st["made"] += 1
        if n in drop or teacher[m["image"]] >= TEACHER_DOUBT:
            continue
        st["kept"] += 1
        base = {"image": m["image"], "label": 0, "source": "synthetic", "group": f"syn-{m['group']}", "origin": "synthetic"}
        x1, y1, x2, y2 = m["box"]
        rows.append(base | {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "kind": m["kind"], "det": ""})
        for bx in cand(cv2.imread(m["image"])):
            on = iou(bx, m["box"]) > 0.2 or (x1 <= (bx[0] + bx[2]) / 2 <= x2 and y1 <= (bx[1] + bx[3]) / 2 <= y2)
            rows.append(base | {"x1": round(bx[0], 1), "y1": round(bx[1], 1), "x2": round(bx[2], 1), "y2": round(bx[3], 1),
                                "kind": m["kind"] if on else "other", "det": round(bx[4], 4)})
            st["candidates"] += 1
            st["on the thing"] += on
            st["app"] += on and bx[4] >= APP_SCORE
    write_index(VERIFY / "train-synthetic.csv", rows)
    lines = ["kind | made | kept | detector candidates | on the thing | on the thing >= 0.24", "---|---|---|---|---|---"]
    for k in sorted(stats):
        s = stats[k]
        lines.append(f"{k} | {s['made']} | {s['kept']} | {s['candidates']} | {s['on the thing']} | {s['app']}")
    (VERIFY / "train-synthetic-stats.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


# ---------------------------------------------------------------- Roboflow object sets

OBJECTS = RAW / "objects-rf"
AUDIT = VERIFY / "audit"  # the 2026-12-23 data audit's lists (report.md there)
# Per the audit (objects-verdict.csv): every source but wallet-iiyy3 films ONE object, so a source is one group,
# capped at OBJECT_CAP pictures spread over its frames; whole objects are held out for validation.
OBJECTS_VAL = {"airpods-practice", "custom_objet_detector_yolo11", "power-bank"}  # earbuds case; remote, wallet and
#   earbuds case on one desk (all its pictures, for the remotes); power bank
OBJECTS_TRAIN = {"my-first-project-6izwm", "magangyolo", "punyaanggun", "wallet-iiyy3"}
# Left out: earphone-detection-watyx (renders), toby-hvtsk (warped greyscale), earpiece (adverts), indoors_3,
# custom-object and raspberryandpowerbank (no list of their usable frames), powerbanks, airpods_dataset.
OBJECT_CAP, WALLET_VAL = 15, 0.2
KINDS = {"earbuds case?": "earbuds case"}  # checked by eye in the audit


def objects_pick() -> None:
    """The object pictures to use, from candidates.csv and the audit's lists, one copy per original picture
    (Roboflow exports several augmented copies), none within 6 bits of ahash of a test picture or listed in the
    audit's test-overlap.csv: data/verify/objects-pick.csv with a part (train or val) per picture.
    Pictures with a box the audit found wrong are dropped, so are airpods-practice boxes under 0.06 of the
    picture, punyaanggun crops that can reach a phone in the lap, and every wallet but the 200 held in a hand
    or lying on a table (audit/wallet-held.csv); a fifth of those wallets are held out. Licences:
    SOURCES.md in data/raw/objects-rf (all CC BY 4.0)."""
    import re

    bad = {r["image"] for r in csv.DictReader((AUDIT / "objects-findings-B.csv").open(encoding="utf-8"))
           if r["set"] == "objects-rf" and (r["sure"] == "yes" or r["source"] == "punyaanggun")}
    wallets = {r["image"]: r["where"] for r in csv.DictReader((AUDIT / "wallet-held.csv").open(encoding="utf-8"))
               if r["where"] in ("hand", "table")}
    overlap = {r[k] for r in csv.DictReader((AUDIT / "test-overlap.csv").open(encoding="utf-8")) for k in ("image_a", "image_b")}
    boxes = defaultdict(list)
    for r in csv.DictReader((OBJECTS / "candidates.csv").open(encoding="utf-8")):
        if r["source"] not in OBJECTS_VAL | OBJECTS_TRAIN or r["image"] in bad or r["image"] in overlap:
            continue
        if r["source"] == "wallet-iiyy3" and r["image"] not in wallets:
            continue
        if r["source"] == "airpods-practice" and max(float(r["w"]), float(r["h"])) < 0.06:
            continue
        boxes[r["image"]].append({**r, "kind": KINDS.get(r["kind"], r["kind"])})
    originals = {}
    for image, rs in sorted(boxes.items()):
        original = re.sub(r"\.rf\.[0-9a-f]+$", "", Path(image).stem)
        originals.setdefault((rs[0]["source"], original), image)
    tests = test_hashes()
    by_source = defaultdict(list)
    for (source, original), image in originals.items():
        h = ahash(Path(image))
        if h is not None and all(bin(h ^ t).count("1") > 6 for t in tests):
            by_source[source].append((re.sub(r"^[0-9a-f]{8}-", "", original), original, image))
    picked = []
    for source, items in sorted(by_source.items()):
        items.sort()
        if source == "wallet-iiyy3":
            rng = random.Random("wallets")
            for where in ("hand", "table"):
                ws = [it for it in items if wallets[it[2]] == where]
                rng.shuffle(ws)
                cut = round(len(ws) * WALLET_VAL)
                picked += [(source, f"{source}:{o}", im, "val" if i < cut else "train") for i, (_, o, im) in enumerate(ws)]
            continue
        if source != "custom_objet_detector_yolo11" and len(items) > OBJECT_CAP:  # spread over the frames
            items = [items[round(i * (len(items) - 1) / (OBJECT_CAP - 1))] for i in range(OBJECT_CAP)]
        picked += [(source, source, im, "val" if source in OBJECTS_VAL else "train") for _, _, im in items]
    with (VERIFY / "objects-pick.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["image", "source", "group", "part", "kind", "cx", "cy", "w", "h"])
        for source, group, image, part in picked:
            for r in boxes[image]:
                w.writerow([image, source, group, part, r["kind"], r["cx"], r["cy"], r["w"], r["h"]])
    c = Counter((part, source, k) for source, _, image, part in picked for k in {r["kind"] for r in boxes[image]})
    print(f"{len(picked)} pictures; " + ", ".join(f"{p} {s}/{k} {n}" for (p, s, k), n in sorted(c.items())))


def objects_index(onnx: str, tag: str = "") -> None:
    """Rows of every picked picture: each labelled object (origin gt, label 0), and the detector's candidates
    (phone 0.02, top 3, the worker's decode on the CPU, 3 threads) with the kind of the object they sit on."""
    import cv2

    sys.path.insert(0, str(DETECTOR.parent.parent))
    from detectors import CELL_PHONE_CLASS, UltralyticsYoloDetector

    det = UltralyticsYoloDetector(Path(onnx), phone_score=CAND_SCORE, person_score=1.1, threads=3, device="cpu")
    by = defaultdict(list)
    for r in csv.DictReader((VERIFY / "objects-pick.csv").open(encoding="utf-8")):
        by[r["image"]].append(r)
    out = {"train": [], "val": []}
    for n, (image, rs) in enumerate(by.items()):
        if n % 200 == 0:
            log(f"  objects {n}/{len(by)}")
        img = cv2.imread(image)  # one picture at a time: nothing kept in memory
        h, w = img.shape[:2]
        part = rs[0]["part"]
        base = {"image": image, "label": 0, "source": rs[0]["source"], "group": rs[0]["group"]}
        objs = []
        for r in rs:
            cx, cy, bw, bh = (float(r[k]) for k in ("cx", "cy", "w", "h"))
            b = [(cx - bw / 2) * w, (cy - bh / 2) * h, (cx + bw / 2) * w, (cy + bh / 2) * h]
            objs.append((r["kind"], b))
            out[part].append({**base, "x1": f"{b[0]:.1f}", "y1": f"{b[1]:.1f}", "x2": f"{b[2]:.1f}", "y2": f"{b[3]:.1f}",
                              "kind": r["kind"], "det": "", "origin": "gt"})
        found = sorted((b for b in det.detect(img) if b.class_id == CELL_PHONE_CLASS), key=lambda b: -b.score)[:CAND_TOP]
        for b in found:
            box = [b.x, b.y, b.x + b.w, b.y + b.h]
            out[part].append({**base, "x1": f"{box[0]:.1f}", "y1": f"{box[1]:.1f}", "x2": f"{box[2]:.1f}", "y2": f"{box[3]:.1f}",
                              "kind": kind_of(box, objs), "det": f"{b.score:.4f}", "origin": "detector"})
    suffix = f"-{tag}" if tag else ""
    for part, rows in out.items():
        write_index(VERIFY / f"{part}-objects{suffix}.csv", rows)
        c = Counter((r["origin"], r["kind"]) for r in rows)
        print(f"{part}-objects{suffix}.csv: {len(rows)} rows on {len({r['image'] for r in rows})} pictures; " +
              ", ".join(f"{o} {k} {v}" for (o, k), v in sorted(c.items())))


def main() -> int:
    cmds = {"real-pick": real_pick, "real-fetch": real_fetch, "real-index": real_index, "syn-make": syn_make,
            "syn-sheets": syn_sheets, "syn-index": syn_index, "objects-pick": objects_pick, "objects-index": objects_index}
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd not in cmds:
        print(__doc__)
        return 1
    cmds[cmd](*(int(a) if a.isdigit() else a for a in sys.argv[2:]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
