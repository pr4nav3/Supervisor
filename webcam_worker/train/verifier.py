#!/usr/bin/env python3
"""The second-stage phone verifier: train, choose, export and judge it. Run in .venv-train.

  python verifier.py baseline           the detector alone at 0.24 on the validation split and every test set
  python verifier.py feats              frozen DINOv2 features of every training and validation row, for each
                                        crop scale and size (data/verify/feats)
  python verifier.py probe [OPTS]       logistic heads on the frozen features, picked on validation; OPTS:
                                        everyday=0 synthetic=1 (pools left out or put in)
  python verifier.py pictures DATASET OUT  the training picture list (data/verify/OUT) from a detector dataset as trained
  python verifier.py train-rows ONNX PICTURES OUT   a detector's training rows on that list
  python verifier.py tune NAME train=ROWS det=NAME [OPTS]   fine-tunes the last BLOCKS of DINOv2 and a head (runs/verifier/NAME);
                                        OPTS: size= scale= blocks= epochs= lr= everyday= synthetic= seed= drop_kinds= held= train= workers=
  python verifier.py export NAME        runs/verifier/phone_verifier-fp32.onnx and -int8.onnx from a tuned run;
                                        checks them against torch and the crop against the conventions' crop
                                        on 50 real crops, and picks each one's fusion on validation
  python verifier.py ship NAME fp32|int8  copies the chosen file to phone_verifier.onnx, writes config.json
  python verifier.py sizes              untrained verifiers at every size, for timing (runs/verifier/bench)
  python verifier.py bench FILE...      (.venv-webcam) ms for 1, 2, 3 crops at 2 threads, interleaved with the
                                        shipped detector, and on DirectML
  python verifier.py frequency FLOOR    how many candidates desk and proctoring frames carry at the floor
  python verifier.py quiet             a second operating point on validation: the detector's phones caught,
                                        fewest false alarms (config-recall.json)
  python verifier.py clean             validation groups neither detector trained on (held2 / held6 train)
  python verifier.py four-cands NAME ONNX   a detector's candidates on clean validation and the proctoring frames
  python verifier.py four DET[+VERIFIER.onnx]...    set-ups side by side on clean validation + proctoring frames
  python verifier.py seeds NAME [OPTS]  the tune recipe with seeds 0, 1, 2, then rule 3 on each (the spread)
  python verifier.py rule3 [RUN...]    rule 3 on val3 (proctoring and the rest), top 2 candidates, against held-B at
                                       0.24; no run: the baseline only
  python verifier.py final NAME [CONFIG]         the pick on every test set against the detector alone, once; writes
                                        data/results/held-verifierNAME.json for `evaluate.py replay`

Training pools (data/verify): train-held5.csv with labelfix.csv applied (and every negative from a picture
its source calls a phone picture dropped), train-everyday.csv, train-synthetic.csv. Validation: 20 % of
the training groups of every source (a fixed shuffle), plus the proctoring validation frames
(test-proctval.csv). The synthetic pictures made from a validation group are left out. Every choice
(variant, crop, fusion, floor, threshold) is made on validation; test sets are scored only by `final`.

A picture's score is its best candidate's: the detector's phone boxes at 0.02 or more, the top 3. With the
verifier, a candidate under the floor F is out, and one above it scores
    fused = sigmoid((logit(det) + w * verifier_logit) / (1 + w)).
The threshold T is the lowest fused score at which the proctoring frames raise no more than 16 of 646 false
alarms and the validation pictures with no phone no more than the detector alone at 0.24 raises on them.
The crop is verifier_data.crop (the one definition; the app's must match).
"""

from __future__ import annotations

import csv
import json
import math
import random
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from verifier_data import box_of, crop, log, read  # noqa: E402

DATA = HERE / "data"
VERIFY = DATA / "verify"
FEATS = VERIFY / "feats"
RUNS = HERE / "runs" / "verifier"
VAL3 = "val3-v2.csv"  # the held-out validation pool (val3-final less the 63 sharing a session with training)
AUDIT_V2 = DATA / "verify" / "audit" / "v2"  # the audit's second list (drop.csv), copied
AUDIT7 = DATA / "verify" / "audit" / "held7"  # the audit's drop.csv and eye.csv for held7, copied
DET_THRESHOLD = 0.24
PROCT_FA = 16
SCALES, SIZES = (1.5, 1.8, 2.4), (112, 168, 224)
VAL_SHARE = 0.2
MEAN, STD = (0.485, 0.456, 0.406), (0.229, 0.224, 0.225)


# ---------------------------------------------------------------- data


def key(r: dict) -> tuple:
    return (r["image"],) + tuple(round(float(r[k]), 1) for k in ("x1", "y1", "x2", "y2"))


def held5(train: str = "train-held5.csv") -> list[dict]:
    """train-held5 with labelfix.csv applied, and negatives on pictures their source calls a phone picture
    (the dataset.py bug: kind "phone", label 0) dropped unless labelfix makes them phones."""
    fixes = {key(f): f for f in read(VERIFY / "labelfix.csv")}
    out, seen = [], Counter()
    for r in read(VERIFY / train):
        f = fixes.get(key(r))
        if f and f["action"] == "drop":
            seen["labelfix drop"] += 1
            continue
        if f and f["action"] == "relabel":
            seen[f"labelfix relabel to {f['new_label']}"] += 1
            r = {**r, "label": f["new_label"], "kind": "phone" if f["new_label"] == "1" else r["kind"]}
        elif r["label"] == "0" and r["kind"] == "phone":
            seen["negative on a source phone picture"] += 1
            continue
        out.append(r)
    log(f"held5: {len(out)} rows; {dict(seen)}")
    return out


def pools(train: str = "train-held5.csv") -> dict[str, list[dict]]:
    return {"held5": held5(train), "everyday": read(VERIFY / "train-everyday.csv"),
            "synthetic": read(VERIFY / "train-synthetic.csv")}


def val_groups(p: dict[str, list[dict]]) -> set[str]:
    """20 % of every source's groups (held5 and everyday), by a fixed shuffle."""
    by_source = defaultdict(set)
    for name in ("held5", "everyday"):
        for r in p[name]:
            by_source[r["source"]].add(r["group"])
    out = set()
    for source, groups in sorted(by_source.items()):
        groups = sorted(groups)
        random.Random(f"val:{source}").shuffle(groups)
        out.update(groups[:max(1, round(len(groups) * VAL_SHARE))])
    return out


def rows_and_parts(train: str = "train-held5.csv") -> tuple[list[dict], np.ndarray, np.ndarray]:
    """Every training-pool row, then the proctoring validation candidates; the pool name of each (held5,
    everyday, synthetic, proctval) and its part (train, val)."""
    p = pools(train)
    val = val_groups(p)
    rows, pool, part = [], [], []
    for name, rs in p.items():
        for r in rs:
            g = r["group"][4:] if name == "synthetic" and r["group"].startswith("syn-") else r["group"]
            if name == "synthetic" and g in val:
                continue  # made from a validation picture
            rows.append(r)
            pool.append(name)
            part.append("val" if g in val else "train")
    for r in read(VERIFY / "test-proctval.csv"):
        if r["det"]:
            rows.append(r)
            pool.append("proctval")
            part.append("val")
    return rows, np.array(pool), np.array(part)


def list_rows_and_parts(train: str, det_name: str) -> tuple[list[dict], np.ndarray, np.ndarray]:
    """Training rows (a train-rows file; pool per row), then val3's rows and the proctoring validation rows
    (both from detector det_name) for validation. Stops if a training picture is a validation or test picture,
    or a mirror image of one."""
    train_rows = read(VERIFY / train)
    same = same_pictures(sorted({r["image"] for r in train_rows}))
    if same:
        for p, (q, d) in list(same.items())[:20]:
            log(f"  {p} is {q} ({d} bits)")
        raise SystemExit(f"{train}: {len(same)} pictures are validation or test pictures (or mirror images of them)")
    rows, pool, part = list(train_rows), [r["pool"] for r in train_rows], ["train"] * len(train_rows)
    members = {r["image"] for r in read(VERIFY / VAL3)}
    for name, pl in ((f"val3-{det_name}.csv", "val3"), (f"four-{det_name}-proctval.csv", "proctval")):
        for r in read(VERIFY / name):
            if r["det"] and (pl != "val3" or r["image"] in members):
                rows.append(r)
                pool.append(pl)
                part.append("val")
    return rows, np.array(pool), np.array(part)


def pictures(rows: list[dict], idx) -> list[tuple[int, str, list[int]]]:
    """Validation pictures from candidate rows (detector boxes only): (label, kind, row indexes). A picture
    is a phone picture when any of its rows is; its kind is its loudest candidate's."""
    by = defaultdict(list)
    for i in idx:
        if rows[i]["det"]:
            by[rows[i]["image"]].append(i)
    out = []
    for members in by.values():
        label = max(int(rows[i]["label"]) for i in members)
        kind = rows[max(members, key=lambda i: float(rows[i]["det"]))]["kind"]
        out.append((label, kind, members))
    return out


def test_pictures(name: str) -> tuple[list[dict], list[tuple[int, str, list[int]]]]:
    """A test set's rows and its pictures in file order (desk is a video: order matters); a picture with no
    candidate has no row indexes. everyday leaves out data/everyday/fixes.csv."""
    rows = read(VERIFY / f"test-{name}.csv")
    drop = {f["image"] for f in read(DATA / "everyday" / "fixes.csv")} if name == "everyday" else set()
    order, by = [], {}
    for i, r in enumerate(rows):
        if Path(r["image"]).name in drop:
            continue
        if r["image"] not in by:
            order.append(r["image"])
            by[r["image"]] = (int(r["label"]), r["kind"], [])
        if r["det"]:
            by[r["image"]][2].append(i)
    return rows, [by[im] for im in order]


# ---------------------------------------------------------------- scoring


def logit(p):
    p = np.clip(np.asarray(p, np.float64), 1e-6, 1 - 1e-6)
    return np.log(p / (1 - p))


def fused(det, ver, w: float, floor: float):
    """Each candidate's fused score; 0 under the floor. ver None: the detector alone."""
    det = np.asarray(det, np.float64)
    if ver is None:
        return det
    s = 1 / (1 + np.exp(-(logit(det) + w * np.asarray(ver, np.float64)) / (1 + w)))
    return np.where(det >= floor, s, 0.0)


def picture_scores(pics, row_scores) -> np.ndarray:
    return np.array([max((row_scores[i] for i in m), default=0.0) for _, _, m in pics])


THRESHOLDS = np.round(np.arange(0.01, 0.995, 0.005), 3)


def threshold(val_neg: np.ndarray, proct_neg: np.ndarray, val_budget: int) -> float:
    """The lowest threshold (0.005 steps) meeting both false alarm budgets."""
    for t in THRESHOLDS:
        if (proct_neg >= t).sum() <= PROCT_FA and (val_neg >= t).sum() <= val_budget:
            return float(t)
    return 1.0


class Val:
    """The validation pictures (held5 and everyday validation groups, proctoring frames), for picking."""

    def __init__(self, rows, pool, part):
        self.rows = rows
        self.det = np.array([float(r["det"]) if r["det"] else 0.0 for r in rows])
        vi = np.where((part == "val") & (pool != "proctval"))[0]
        self.pics = pictures(rows, vi)
        self.proct = pictures(rows, np.where(pool == "proctval")[0])
        self.label = np.array([l for l, _, _ in self.pics])
        self.plabel = np.array([l for l, _, _ in self.proct])
        base = picture_scores(self.pics, self.det)
        self.budget = int(((base >= DET_THRESHOLD) & (self.label == 0)).sum())
        self.base = self.counts(base, picture_scores(self.proct, self.det), DET_THRESHOLD)

    def counts(self, s: np.ndarray, ps: np.ndarray, t: float) -> dict:
        return {"t": t, "val_phones": int(((s >= t) & (self.label == 1)).sum()), "val_fa": int(((s >= t) & (self.label == 0)).sum()),
                "proct_phones": int(((ps >= t) & (self.plabel == 1)).sum()), "proct_fa": int(((ps >= t) & (self.plabel == 0)).sum())}

    def operate(self, ver, w: float, floor: float) -> dict:
        rs = fused(self.det, ver, w, floor)
        s, ps = picture_scores(self.pics, rs), picture_scores(self.proct, rs)
        t = threshold(s[self.label == 0], ps[self.plabel == 0], self.budget)
        return {**self.counts(s, ps, t), "w": w, "floor": floor}

    def best(self, ver, weights=(0.5, 1, 2, 3, 5), floors=(0.02, 0.04, 0.06, 0.08, 0.1, 0.15)) -> dict:
        """The fusion that catches the most phones (validation + proctoring) at its threshold."""
        return max((self.operate(ver, w, f) for w in weights for f in floors),
                   key=lambda c: (c["val_phones"] + c["proct_phones"], -c["val_fa"] - c["proct_fa"], -c["t"]))

    def quiet(self, ver, weights=(0.5, 1, 2, 4), floors=(0.02, 0.05)) -> dict:
        """The second operating point: for each fusion the highest threshold still catching the detector's
        validation and proctoring phones (at 0.24); the fusion with the fewest false alarms there."""
        best = None
        for w in weights:
            for floor in floors:
                rs = fused(self.det, ver, w, floor)
                s, ps = picture_scores(self.pics, rs), picture_scores(self.proct, rs)
                ok = [t for t in THRESHOLDS if self.counts(s, ps, t)["val_phones"] >= self.base["val_phones"]
                      and self.counts(s, ps, t)["proct_phones"] >= self.base["proct_phones"]]
                c = {**self.counts(s, ps, float(max(ok, default=0.01))), "w": w, "floor": floor}
                if best is None or (c["val_fa"] + c["proct_fa"], -c["t"]) < (best["val_fa"] + best["proct_fa"], -best["t"]):
                    best = c
        return best

    def by_source(self, ver, op: dict) -> dict:
        """Validation phone pictures caught, by source: (pictures, detector@0.24, verifier)."""
        rs = fused(self.det, ver, op["w"], op["floor"])
        s, b = picture_scores(self.pics, rs), picture_scores(self.pics, self.det)
        out = defaultdict(lambda: [0, 0, 0])
        for (label, _, m), x, y in zip(self.pics, s, b):
            if label:
                src = self.rows[m[0]]["source"]
                out[src][0] += 1
                out[src][1] += int(y >= DET_THRESHOLD)
                out[src][2] += int(x >= op["t"])
        return dict(out)

    def kinds(self, ver, op: dict) -> dict:
        """Validation pictures with no phone taken for one, by kind, at an operating point (and the detector
        alone at 0.24)."""
        rs = fused(self.det, ver, op["w"], op["floor"])
        s, b = picture_scores(self.pics, rs), picture_scores(self.pics, self.det)
        out = defaultdict(lambda: [0, 0, 0])
        for (label, kind, _), x, y in zip(self.pics, s, b):
            if not label:
                out[kind][0] += 1
                out[kind][1] += int(y >= DET_THRESHOLD)
                out[kind][2] += int(x >= op["t"])
        return dict(out)

    def line(self, c: dict) -> str:
        nv, nf = int(self.label.sum()), int((self.label == 0).sum())
        npv, npf = 121, 646  # every proctoring frame; those with no candidate never fire
        return (f"val phones {c['val_phones']}/{nv}, val FA {c['val_fa']}/{nf}, proctval phones {c['proct_phones']}/{npv}, "
                f"proctval FA {c['proct_fa']}/{npf} at T {c['t']}" + (f" (w {c['w']}, floor {c['floor']})" if "w" in c else ""))


def baseline() -> None:
    rows, pool, part = rows_and_parts()
    print("rows:", Counter(zip(pool, part)))
    v = Val(rows, pool, part)
    print(f"validation pictures {len(v.pics)} ({int(v.label.sum())} phone), proctoring {len(v.proct)}; "
          f"val false alarm budget {v.budget}")
    print("detector alone at 0.24:", v.line(v.base))
    for name in ("desk", "proctval", "held", "everyday", "fresh"):
        _, pics = test_pictures(name)
        rs = read(VERIFY / f"test-{name}.csv")
        det = np.array([float(r["det"]) if r["det"] else 0.0 for r in rs])
        s = picture_scores(pics, det)
        lab = np.array([l for l, _, _ in pics])
        print(f"{name}: phones {int(((s >= 0.24) & (lab == 1)).sum())}/{int(lab.sum())}, "
              f"false alarms {int(((s >= 0.24) & (lab == 0)).sum())}/{int((lab == 0).sum())}")


# ---------------------------------------------------------------- augmentation


def jitter(box, rng: random.Random) -> tuple:
    """The detector's box wobbles: shift up to 10 % of its side, grow or shrink up to 15 %."""
    x1, y1, x2, y2 = box
    w, h = x2 - x1, y2 - y1
    s = max(w, h, 8)
    cx, cy = (x1 + x2) / 2 + rng.uniform(-0.1, 0.1) * s, (y1 + y2) / 2 + rng.uniform(-0.1, 0.1) * s
    w, h = w * math.exp(rng.uniform(-0.15, 0.15)), h * math.exp(rng.uniform(-0.15, 0.15))
    return cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2


def webcam(c: np.ndarray, rng: random.Random) -> np.ndarray:
    """Webcam conditions on a crop: low resolution, low light and gamma, blur, sensor noise, JPEG 30-70."""
    size = c.shape[0]
    if rng.random() < 0.5:
        c = c[:, ::-1]
    if rng.random() < 0.3:
        s = int(size * rng.uniform(0.25, 0.7))
        c = cv2.resize(cv2.resize(c, (s, s), interpolation=cv2.INTER_AREA), (size, size), interpolation=cv2.INTER_LINEAR)
    if rng.random() < 0.4:
        g, b = math.exp(rng.uniform(-0.4, 0.7)), rng.uniform(0.35, 1.1)
        c = np.clip(255 * (c / 255.0) ** g * b, 0, 255).astype(np.uint8)
    if rng.random() < 0.3:
        c = cv2.GaussianBlur(c, (0, 0), rng.uniform(0.5, 1.8))
    if rng.random() < 0.3:
        c = np.clip(c + np.random.default_rng(rng.randrange(1 << 30)).normal(0, rng.uniform(2, 10), c.shape), 0, 255).astype(np.uint8)
    if rng.random() < 0.5:
        ok, enc = cv2.imencode(".jpg", np.ascontiguousarray(c), [cv2.IMWRITE_JPEG_QUALITY, rng.randint(30, 70)])
        c = cv2.imdecode(enc, cv2.IMREAD_COLOR)
    return np.ascontiguousarray(c)


def augmented(img, box, scale, size, rng) -> np.ndarray:
    return webcam(crop(img, jitter(box, rng), scale, size), rng)


# ---------------------------------------------------------------- frozen features


class PictureCrops:
    """torch Dataset: one picture's rows, each as clean crops at every (scale, size), plus one augmented crop
    each for training rows. Crops are BGR uint8."""

    def __init__(self, rows, part, configs, seed=0):
        by = defaultdict(list)
        for i, r in enumerate(rows):
            by[r["image"]].append(i)
        self.items = list(by.items())
        self.rows, self.part, self.configs, self.seed = rows, part, configs, seed

    def __len__(self):
        return len(self.items)

    def __getitem__(self, n):
        image, members = self.items[n]
        img = cv2.imread(image)
        rng = random.Random(f"{self.seed}:{n}")
        out = []
        for i in members:
            box = box_of(self.rows[i])
            clean = [crop(img, box, s, z) for s, z in self.configs]
            aug = [augmented(img, box, s, z, rng) for s, z in self.configs] if self.part[i] == "train" else None
            out.append((i, clean, aug))
        return out


def flatten(batch: list[list]) -> list:
    return [x for pic in batch for x in pic]


def dinov2(device="cuda"):
    import torch

    hub = Path(torch.hub.get_dir()) / "facebookresearch_dinov2_main"
    return torch.hub.load(str(hub), "dinov2_vits14", source="local").to(device)


def embed(net, crops: list[np.ndarray]):
    """CLS token and mean patch token (768) of BGR uint8 crops of one size, fp16 on the GPU."""
    import torch

    x = torch.from_numpy(np.stack(crops)[..., ::-1].copy()).cuda().permute(0, 3, 1, 2).half() / 255
    mean = torch.tensor(MEAN, device="cuda").view(1, 3, 1, 1).half()
    std = torch.tensor(STD, device="cuda").view(1, 3, 1, 1).half()
    with torch.no_grad():
        f = net.forward_features((x - mean) / std)
    return torch.cat([f["x_norm_clstoken"], f["x_norm_patchtokens"].mean(1)], 1).float().cpu().numpy()


def feats() -> None:
    import torch

    torch.set_num_threads(2)
    rows, pool, part = rows_and_parts()
    configs = [(s, z) for s in SCALES for z in SIZES]
    FEATS.mkdir(parents=True, exist_ok=True)
    net = dinov2().eval().half()
    n = len(rows)
    clean = {c: np.zeros((n, 768), np.float16) for c in configs}
    aug = {c: np.full((n, 768), np.nan, np.float16) for c in configs}
    loader = torch.utils.data.DataLoader(PictureCrops(rows, part, configs), batch_size=16, num_workers=3,
                                         collate_fn=flatten)
    start, buf = time.time(), []

    def flush():
        idx = [i for i, _, _ in buf]
        for k, c in enumerate(configs):
            clean[c][idx] = embed(net, [cl[k] for _, cl, _ in buf])
            ai = [(i, a[k]) for i, _, a in buf if a is not None]
            if ai:
                aug[c][[i for i, _ in ai]] = embed(net, [a for _, a in ai])
        buf.clear()

    for b, batch in enumerate(loader):
        buf.extend(batch)
        if len(buf) >= 256:
            flush()
        if b % 100 == 0:
            log(f"  {b * 16}/{len(loader.dataset)} pictures, {time.time() - start:.0f} s")
    if buf:
        flush()
    for c in configs:
        np.savez(FEATS / f"s{c[0]}-{c[1]}.npz", clean=clean[c], aug=aug[c], n=n)
    log(f"features of {n} rows in {time.time() - start:.0f} s")


def logistic_fit(x, y, wd):
    """Class-balanced L2 logistic regression by LBFGS on the GPU; (w, b)."""
    import torch

    x, y = torch.tensor(x, device="cuda"), torch.tensor(y, device="cuda").float()
    w = torch.zeros(x.shape[1] + 1, device="cuda", requires_grad=True)
    pw = (y == 0).sum() / (y == 1).sum()
    opt = torch.optim.LBFGS([w], max_iter=300, line_search_fn="strong_wolfe")

    def loss():
        opt.zero_grad()
        v = torch.nn.functional.binary_cross_entropy_with_logits(x @ w[:-1] + w[-1], y, pos_weight=pw) + wd * (w[:-1] ** 2).sum()
        v.backward()
        return v

    opt.step(loss)
    w = w.detach().cpu().numpy()
    return w[:-1], float(w[-1])


def opts(args: list[str]) -> dict:
    return {k: v for k, v in (a.split("=", 1) for a in args)}


def probe(args: list[str]) -> None:
    o = opts(args)
    use = {"held5"} | ({"everyday"} if o.get("everyday", "1") == "1" else set()) | ({"synthetic"} if o.get("synthetic", "0") == "1" else set())
    rows, pool, part = rows_and_parts()
    v = Val(rows, pool, part)
    y = np.array([int(r["label"]) for r in rows])
    tr = (part == "train") & np.isin(pool, list(use))
    print(f"pools {sorted(use)}: {tr.sum()} training rows ({y[tr].sum()} phone); detector alone: {v.line(v.base)}")
    results = []
    for s in SCALES:
        for z in SIZES:
            f = np.load(FEATS / f"s{s}-{z}.npz")
            for feat, dims in (("cls", slice(0, 384)), ("cls+mean", slice(0, 768))):
                xc, xa = f["clean"][:, dims].astype(np.float32), f["aug"][:, dims].astype(np.float32)
                xtr = np.concatenate([xc[tr], xa[tr]])
                ytr = np.concatenate([y[tr], y[tr]])
                mu, sd = xtr.mean(0), xtr.std(0) + 1e-6
                for wd in (1e-3, 1e-2):
                    w, b = logistic_fit((xtr - mu) / sd, ytr, wd)
                    ver = ((xc - mu) / sd) @ w + b
                    c = v.best(ver)
                    results.append((s, z, feat, wd, c))
                    print(f"  s{s} {z} {feat} wd{wd}: {v.line(c)}", flush=True)
                    if o.get("kinds") == "1":
                        print("    kinds (pictures, detector@0.24, fused):", {k: tuple(x) for k, x in sorted(v.kinds(ver, c).items(), key=lambda kv: -kv[1][0])})
    best = max(results, key=lambda r: r[4]["val_phones"] + r[4]["proct_phones"])
    print("best:", best[:4], v.line(best[4]))


# ---------------------------------------------------------------- fine-tuning


def verifier_module(size: int, blocks: int):
    """DINOv2 ViT-S/14 with its position embedding fixed at SIZE, the last BLOCKS blocks trainable, and a
    linear head on the CLS and mean patch tokens. Input: RGB float 0..255 [N, 3, S, S]; output: logit [N]."""
    import torch

    class Verifier(torch.nn.Module):
        def __init__(self):
            super().__init__()
            net = dinov2("cpu")
            with torch.no_grad():
                n = (size // 14) ** 2
                pe = net.interpolate_pos_encoding(torch.zeros(1, n + 1, net.embed_dim), size, size)
            net.pos_embed = torch.nn.Parameter(pe.clone())
            self.net, self.blocks = net, blocks
            self.head = torch.nn.Linear(2 * net.embed_dim, 1)
            self.register_buffer("mean", torch.tensor(MEAN).view(1, 3, 1, 1) * 255)
            self.register_buffer("std", torch.tensor(STD).view(1, 3, 1, 1) * 255)
            for name, p in net.named_parameters():
                p.requires_grad = name.startswith("norm.") or any(name.startswith(f"blocks.{i}.") for i in range(len(net.blocks) - blocks, len(net.blocks)))

        def forward(self, crop):
            net, k = self.net, len(self.net.blocks) - self.blocks
            with torch.set_grad_enabled(torch.is_grad_enabled() and k == 0):
                t = net.prepare_tokens_with_masks((crop - self.mean) / self.std)
                for b in net.blocks[:k]:
                    t = b(t)
            for b in net.blocks[k:]:
                t = b(t)
            t = net.norm(t)
            return self.head(torch.cat([t[:, 0], t[:, 1:].mean(1)], 1)).squeeze(1)

    return Verifier()


class RowCrops:
    """torch Dataset of rows: an augmented crop (train) or the clean one (val), RGB uint8 HWC, and the label."""

    def __init__(self, rows, idx, scale, size, train, epoch=0, weights=None, seed=0):
        self.rows, self.idx, self.scale, self.size, self.train, self.epoch = rows, list(idx), scale, size, train, epoch
        self.weights, self.seed = weights, seed

    def __len__(self):
        return len(self.idx)

    def __getitem__(self, n):
        r = self.rows[self.idx[n]]
        img = cv2.imread(r["image"])
        if self.train:
            c = augmented(img, box_of(r), self.scale, self.size, random.Random(f"{self.seed}:{self.epoch}:{n}"))
        else:
            c = crop(img, box_of(r), self.scale, self.size)
        w = 1.0 if self.weights is None else float(self.weights[self.idx[n]])
        return np.ascontiguousarray(c[:, :, ::-1]), int(r["label"]), w


def to_tensor(batch):
    import torch

    x = torch.from_numpy(np.stack([b[0] for b in batch])).permute(0, 3, 1, 2).float()
    return x, torch.tensor([b[1] for b in batch], dtype=torch.float32), torch.tensor([b[2] for b in batch], dtype=torch.float32)


def run_logits(model, rows, idx, scale, size, batch=128):
    import torch

    out = np.zeros(len(rows), np.float32)
    loader = torch.utils.data.DataLoader(RowCrops(rows, idx, scale, size, False), batch_size=batch, num_workers=3,
                                         collate_fn=to_tensor)
    pos = 0
    idx = list(idx)
    model.eval()
    with torch.no_grad(), torch.autocast("cuda", dtype=torch.float16):
        for x, *_ in loader:
            out[idx[pos:pos + len(x)]] = model(x.cuda()).float().cpu().numpy()
            pos += len(x)
    return out


def tune(name: str, args: list[str]) -> None:
    import torch

    torch.set_num_threads(2)
    o = opts(args)
    seed = int(o.get("seed", 0))
    torch.manual_seed(seed)
    size, scale, blocks = int(o.get("size", 168)), float(o.get("scale", 1.8)), int(o.get("blocks", 4))
    epochs, lr, batch = int(o.get("epochs", 6)), float(o.get("lr", 2e-5)), int(o.get("batch", 64))
    if "train" not in o or "det" not in o:
        raise SystemExit("tune needs train=ROWS.csv (from train-rows) and det=NAME (val3-NAME.csv and four-NAME-proctval.csv)")
    use = set(o.get("pools", "held7,objects,everyday").split(","))
    out = RUNS / name
    out.mkdir(parents=True, exist_ok=True)
    rows, pool, part = list_rows_and_parts(o["train"], o["det"])
    v = Val(rows, pool, part)
    drop = set(o["drop_kinds"].split(",")) if o.get("drop_kinds") else set()
    kind = np.array([r["kind"] for r in rows])
    tr = np.where((part == "train") & np.isin(pool, list(use)) & ~((pool == "everyday") & np.isin(kind, list(drop))))[0]
    vi = np.where(part == "val")[0]
    y = np.array([int(r["label"]) for r in rows])
    # held context: everyday rows on pictures listed in held-context.txt, and every synthetic row, weigh HELD.
    weights = np.ones(len(rows), np.float32)
    if float(o.get("held", 1)) != 1:
        held_images = set((VERIFY / "held-context.txt").read_text(encoding="utf-8").split("\n"))
        flag = np.array([(p == "everyday" and r["image"] in held_images) or p == "synthetic" for r, p in zip(rows, pool)])
        weights[flag] = float(o["held"])
    model = verifier_module(size, blocks).cuda()
    backbone = [p for n, p in model.net.named_parameters() if p.requires_grad]
    opt = torch.optim.AdamW([{"params": backbone, "lr": lr}, {"params": model.head.parameters(), "lr": lr * 50}], weight_decay=0.05)
    steps = epochs * (len(tr) // batch)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=[lr, lr * 50], total_steps=steps, pct_start=0.1)
    scaler = torch.amp.GradScaler()
    pw = torch.tensor(float((y[tr] == 0).sum() / (y[tr] == 1).sum()), device="cuda")
    log_file = (out / "log.txt").open("a", encoding="utf-8")

    def say(text):
        print(text, flush=True)
        log_file.write(text + "\n")
        log_file.flush()

    say(f"{time.strftime('%H:%M')} {name}: size {size} scale {scale} blocks {blocks} epochs {epochs} lr {lr} pools {sorted(use)} "
        f"seed {seed} drop_kinds {sorted(drop)} held weight {o.get('held', 1)} ({int((weights[tr] != 1).sum())} rows); "
        f"{len(tr)} training rows ({y[tr].sum()} phone); detector alone: {v.line(v.base)}")
    best, step, bad = None, 0, 0
    for epoch in range(epochs):
        model.train()
        loader = torch.utils.data.DataLoader(RowCrops(rows, tr, scale, size, True, epoch, weights, seed), batch_size=batch,
                                             num_workers=int(o.get("workers", 3)),
                                             shuffle=True, drop_last=True, collate_fn=to_tensor, persistent_workers=False,
                                             generator=torch.Generator().manual_seed(seed * 100 + epoch))
        start, total = time.time(), 0.0
        for n, (x, t, wt) in enumerate(loader):
            with torch.autocast("cuda", dtype=torch.float16):
                loss = torch.nn.functional.binary_cross_entropy_with_logits(model(x.cuda()).float(), t.cuda(), weight=wt.cuda(), pos_weight=pw)
            opt.zero_grad(set_to_none=True)
            scaler.scale(loss).backward()
            scaler.step(opt)
            scaler.update()
            if step < steps - 1:
                sched.step()
            step += 1
            total += loss.item()
            if n % 100 == 0:
                log(f"  epoch {epoch} batch {n}/{len(loader)} loss {total / (n + 1):.4f} {time.time() - start:.0f} s")
        ver = run_logits(model, rows, vi, scale, size)
        c = v.best(ver)
        say(f"epoch {epoch}: loss {total / len(loader):.4f}, {time.time() - start:.0f} s; {v.line(c)}")
        score = c["val_phones"] + c["proct_phones"]
        if best is None or score > best:
            best, bad = score, 0
            torch.save({"state": {k: p for k, p in model.state_dict().items()}, "size": size, "scale": scale, "blocks": blocks,
                        "epoch": epoch, "op": c, "pools": sorted(use)}, out / "best.pt")
            np.save(out / "val-logits.npy", ver)
        else:
            bad += 1
            if bad >= 2:
                say("early stop")
                break
    ck = torch.load(out / "best.pt", weights_only=False)
    ver = np.load(out / "val-logits.npy")
    say(f"best epoch {ck['epoch']}: {v.line(ck['op'])}")
    say("kinds (pictures, detector@0.24, verifier): " + str({k: tuple(x) for k, x in sorted(v.kinds(ver, ck["op"]).items(), key=lambda kv: -kv[1][0])}))


# ---------------------------------------------------------------- export


def onnx_export(model, size: int, path: Path) -> None:
    import torch

    model = model.float().cpu().eval()
    torch.onnx.export(model, torch.full((2, 3, size, size), 114.0), str(path), input_names=["crop"], output_names=["logit"],
                      dynamic_axes={"crop": {0: "N"}, "logit": {0: "N"}}, opset_version=17, dynamo=False)


def int8(src: Path, dst: Path) -> None:
    from onnxruntime.quantization import QuantType, quantize_dynamic

    quantize_dynamic(str(src), str(dst), weight_type=QuantType.QInt8, op_types_to_quantize=["MatMul", "Gemm"])


def session(path: Path, threads: int = 4):
    import onnxruntime

    so = onnxruntime.SessionOptions()
    so.intra_op_num_threads, so.inter_op_num_threads = threads, 1
    so.execution_mode = onnxruntime.ExecutionMode.ORT_SEQUENTIAL
    return onnxruntime.InferenceSession(str(path), so, providers=["CPUExecutionProvider"])


def onnx_logits(sess, rows, idx, scale, size, batch=32) -> np.ndarray:
    """Verifier logits of rows through an ONNX file, crops made one picture at a time."""
    out = np.zeros(len(rows), np.float32)
    by = defaultdict(list)
    for i in idx:
        by[rows[i]["image"]].append(i)
    buf, bi = [], []

    def flush():
        out[bi] = sess.run(["logit"], {"crop": np.stack(buf).astype(np.float32)})[0]
        buf.clear()
        bi.clear()

    for image, members in by.items():
        img = cv2.imread(image)
        for i in members:
            buf.append(crop(img, box_of(rows[i]), scale, size)[:, :, ::-1].transpose(2, 0, 1))
            bi.append(i)
        if len(buf) >= batch:
            flush()
    if buf:
        flush()
    return out


def conventions_crop():
    """crop() as the shared conventions file defines it (cands.py), read from its source."""
    import ast

    src = Path(r"C:\Users\karth\AppData\Local\Temp\claude\s\011489501387\scratchpad\verify\cands.py").read_text()
    fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "crop")
    space = {"np": np, "cv2": cv2}
    exec(compile(ast.Module([fn], []), "cands.py", "exec"), space)
    return space["crop"]


def export(name: str) -> None:
    import torch

    torch.set_num_threads(4)
    ck = torch.load(RUNS / name / "best.pt", weights_only=False)
    size, scale = ck["size"], ck["scale"]
    model = verifier_module(size, ck["blocks"])
    model.load_state_dict(ck["state"])
    model.eval()
    fp32, q8 = RUNS / "phone_verifier-fp32.onnx", RUNS / "phone_verifier-int8.onnx"
    onnx_export(model, size, fp32)
    int8(fp32, q8)
    rows, pool, part = rows_and_parts()
    v = Val(rows, pool, part)
    vi = np.where(part == "val")[0]
    # 50 real validation crops: torch against ONNX, and the conventions' crop against training's.
    pick = [int(i) for i in vi[np.linspace(0, len(vi) - 1, 50).astype(int)]]
    ref = conventions_crop()
    same, crops = 0, []
    for i in pick:
        img, box = cv2.imread(rows[i]["image"]), box_of(rows[i])
        a, b = crop(img, box, scale, size), ref(img, box, scale, size)
        same += int(a.shape == b.shape and np.array_equal(a, b))
        crops.append(a[:, :, ::-1].transpose(2, 0, 1).astype(np.float32))
    x = np.stack(crops)
    with torch.no_grad():
        t = model(torch.from_numpy(x)).numpy()
    report = [f"crops identical to the conventions' crop(): {same}/50"]
    for path in (fp32, q8):
        o = session(path).run(["logit"], {"crop": x})[0]
        report.append(f"{path.name}: {path.stat().st_size / 1e6:.1f} MB, max |logit - torch| on 50 crops {np.abs(o - t).max():.5f}")
    ops = {}
    for label, path in (("fp32", fp32), ("int8", q8)):
        ver = onnx_logits(session(path), rows, vi, scale, size)
        ops[label] = v.best(ver)
        report.append(f"{label} on validation: {v.line(ops[label])}")
        np.save(RUNS / f"val-logits-{label}.npy", ver)
    (RUNS / "export.txt").write_text("\n".join(report) + "\n", encoding="utf-8")
    json.dump({"name": name, "size": size, "scale": scale, "ops": ops}, (RUNS / "export.json").open("w"), indent=1)
    print("\n".join(report))


def ship(name: str, which: str) -> None:
    """Copies the chosen file (fp32 or int8) to phone_verifier.onnx and writes config.json."""
    import shutil

    e = json.loads((RUNS / "export.json").read_text())
    op = e["ops"][which]
    shutil.copyfile(RUNS / f"phone_verifier-{which}.onnx", RUNS / "phone_verifier.onnx")
    config = {"size": e["size"], "scale": e["scale"], "weight": op["w"], "floor": op["floor"], "threshold": op["t"],
              "phone_class_threshold_note": (
                  "Candidates are the detector's phone boxes at 0.02 or more, the top 3 a frame. A candidate whose "
                  f"detector score is under floor ({op['floor']}) is out without running the verifier. Otherwise "
                  "fused = sigmoid((logit(det) + weight * verifier_logit) / (1 + weight)); the frame has a phone when "
                  f"its best fused score is >= threshold ({op['t']}). This replaces the detector-alone phone threshold "
                  f"0.24 for phones; person boxes are unchanged. Crop: square around the box centre, side "
                  f"max(w, h, 24) * scale, cv2.warpAffine to size x size, border (114,114,114), RGB, 0..255."),
              "model": f"{which} ({name})"}
    (RUNS / "config.json").write_text(json.dumps(config, indent=1), encoding="utf-8")
    print(json.dumps(config, indent=1))


def sizes() -> None:
    """Untrained verifiers at every size, fp32 and int8, for timing (runs/verifier/bench)."""
    (RUNS / "bench").mkdir(parents=True, exist_ok=True)
    for z in SIZES:
        path = RUNS / "bench" / f"vits14-{z}-fp32.onnx"
        onnx_export(verifier_module(z, 0), z, path)
        int8(path, RUNS / "bench" / f"vits14-{z}-int8.onnx")


def bench(paths: list[str]) -> None:
    """Run in .venv-webcam (the app's onnxruntime). Each file at 2 CPU threads with 1, 2 and 3 crops, timed
    interleaved with the shipped detector on a desk frame in the same process, so a loaded machine shows as a
    ratio; then each file on DirectML with 1, 2 and 3 crops."""
    import onnxruntime

    sys.path.insert(0, str(HERE.parent))
    from detectors import UltralyticsYoloDetector

    det = UltralyticsYoloDetector(HERE.parent / "models" / "yolo26s.onnx", phone_score=0.02, person_score=0.35, threads=2, device="cpu")
    frame = cv2.imread(str(DATA / "test" / "desk" / "images" / "00100.jpg"))
    print(f"onnxruntime {onnxruntime.__version__}; medians of 30 rounds after 3, each round: detector, then 1, 2, 3 crops")
    rng = np.random.default_rng(0)
    for path in paths:
        sess = session(Path(path), 2)
        z = sess.get_inputs()[0].shape[2]
        xs = {n: rng.uniform(0, 255, (n, 3, z, z)).astype(np.float32) for n in (1, 2, 3)}
        t = defaultdict(list)
        for r in range(33):
            s0 = time.perf_counter()
            det.detect(frame)
            d = (time.perf_counter() - s0) * 1000
            for n, x in xs.items():
                s0 = time.perf_counter()
                sess.run(["logit"], {"crop": x})
                if r >= 3:
                    t[n].append((time.perf_counter() - s0) * 1000)
            if r >= 3:
                t["det"].append(d)
        md = np.median(t["det"])
        cells = [f"{n} crop{'s' if n > 1 else ''} {np.median(t[n]):.1f} ms ({np.median(t[n]) / md:.3f} x detector, "
                 f"{130 * np.median(t[n]) / md:.0f} ms at a 130 ms detector)" for n in (1, 2, 3)]
        print(f"{Path(path).name} ({Path(path).stat().st_size / 1e6:.1f} MB), detector {md:.0f} ms: " + "; ".join(cells), flush=True)
        if "DmlExecutionProvider" in onnxruntime.get_available_providers():
            so = onnxruntime.SessionOptions()
            so.enable_mem_pattern = False
            so.execution_mode = onnxruntime.ExecutionMode.ORT_SEQUENTIAL
            try:
                g = onnxruntime.InferenceSession(str(path), so, providers=["DmlExecutionProvider", "CPUExecutionProvider"])
                cells = []
                for n, x in xs.items():
                    for _ in range(3):
                        g.run(["logit"], {"crop": x})
                    tt = []
                    for _ in range(20):
                        s0 = time.perf_counter()
                        g.run(["logit"], {"crop": x})
                        tt.append((time.perf_counter() - s0) * 1000)
                    cells.append(f"{n}: {np.median(tt):.1f} ms")
                print(f"  DirectML: " + ", ".join(cells), flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"  DirectML failed: {e}", flush=True)


def path_cost(paths: list[str]) -> None:
    """The whole verifier path as the worker runs it, in .venv-webcam at 2 threads: crops of the detector's
    boxes, a float32 RGB batch, the ONNX call and the fusion; for 1 and 3 candidates, interleaved with the
    shipped detector on the same frame (a 640x480 proctoring training frame with 3 candidates)."""
    import onnxruntime

    sys.path.insert(0, str(HERE.parent))
    from detectors import UltralyticsYoloDetector

    device = "gpu" if "gpu" in paths else "cpu"  # gpu: DirectML for both, as the worker runs them
    paths = [p for p in paths if p != "gpu"]
    config = json.loads((RUNS / "config.json").read_text())
    det = UltralyticsYoloDetector(HERE.parent / "models" / "yolo26s.onnx", phone_score=0.02, person_score=0.35, threads=2, device=device)
    counts = Counter(r["image"] for r in read(VERIFY / "train-held5.csv") if r["source"] == "proctoring" and r["det"])
    frame = cv2.imread(next(im for im, c in sorted(counts.items()) if c == 3))
    boxes = sorted((b for b in det.detect(frame) if b.class_id == 67), key=lambda b: -b.score)[:3]
    print(f"onnxruntime {onnxruntime.__version__} on {det.provider}, frame {frame.shape[1]}x{frame.shape[0]}, {len(boxes)} candidates; "
          "medians of 50 rounds after 5")
    for path in paths:
        if device == "gpu":
            sess = onnxruntime.InferenceSession(path, providers=["DmlExecutionProvider", "CPUExecutionProvider"])
        else:
            sess = session(Path(path), 2)
        size = sess.get_inputs()[0].shape[2]
        w, floor, t = config["weight"], config["floor"], config["threshold"]

        def verify(bs, one_at_a_time=False):
            x = np.stack([crop(frame, (b.x, b.y, b.x + b.w, b.y + b.h), config["scale"], size)[:, :, ::-1].transpose(2, 0, 1)
                          for b in bs]).astype(np.float32)
            if one_at_a_time:
                v = np.concatenate([sess.run(["logit"], {"crop": c[None]})[0] for c in x])
            else:
                v = sess.run(["logit"], {"crop": x})[0]
            d = np.clip(np.array([b.score for b in bs]), 1e-6, 1 - 1e-6)
            p = 1 / (1 + np.exp(-(np.log(d / (1 - d)) + w * v) / (1 + w)))
            return bool((p[d >= floor] >= t).any())

        times = defaultdict(list)
        for r in range(55):
            s0 = time.perf_counter()
            det.detect(frame)
            d = (time.perf_counter() - s0) * 1000
            for n in (1, 3, "3 one at a time"):
                s0 = time.perf_counter()
                verify(boxes[:3] if n != 1 else boxes[:1], n == "3 one at a time")
                if r >= 5:
                    times[n].append((time.perf_counter() - s0) * 1000)
            if r >= 5:
                times["det"].append(d)
        md = np.median(times["det"])
        print(f"{Path(path).name} ({Path(path).stat().st_size / 1e6:.1f} MB): detector {md:.0f} ms; "
              + "; ".join(f"{n} candidate{'s' if n != 1 else ''}: {np.median(times[n]):.1f} ms ({np.median(times[n]) / md:.3f} x detector)"
                          for n in (1, 3, "3 one at a time")),
              flush=True)


def frequency(floor: float) -> None:
    """How many candidates frames carry at or above the floor (desk and proctoring frames)."""
    for name in ("desk", "proctval"):
        rows, pics = test_pictures(name)
        c = Counter(sum(1 for i in m if float(rows[i]["det"]) >= floor) for _, _, m in pics)
        print(f"{name}: {len(pics)} frames; candidates at >= {floor}: " + ", ".join(f"{k}: {c[k]}" for k in sorted(c)))


# ---------------------------------------------------------------- final


def mcnemar(a: np.ndarray, b: np.ndarray) -> tuple[int, int, float]:
    """Exact two-sided McNemar: (only a, only b, p)."""
    x, y = int((a & ~b).sum()), int((b & ~a).sum())
    n = x + y
    p = min(1.0, 2 * sum(math.comb(n, i) for i in range(min(x, y) + 1)) / 2 ** n) if n else 1.0
    return x, y, p


def final(name: str, config_file: str = "config.json") -> None:
    config = json.loads((RUNS / config_file).read_text())
    sess = session(RUNS / "phone_verifier.onnx")
    w, floor, t, scale, size = config["weight"], config["floor"], config["threshold"], config["scale"], config["size"]
    results = {"name": f"verifier{name}", "onnx": str(RUNS / "phone_verifier.onnx"), "config": config, "scores": {}}
    lines = ["| Set | pictures | detector alone at 0.24 | with the verifier | only verifier / only detector, p |", "|---|---|---|---|---|"]
    kinds_out = []
    for set_name in ("desk", "held", "everyday", "fresh", "proctval"):
        rows, pics = test_pictures(set_name)
        idx = [i for _, _, m in pics for i in m]
        ver = onnx_logits(sess, rows, idx, scale, size)
        det = np.array([float(r["det"]) if r["det"] else 0.0 for r in rows])
        sv, sd = picture_scores(pics, fused(det, ver, w, floor)), picture_scores(pics, det)
        lab = np.array([l for l, _, _ in pics], bool)
        kind = np.array([k for _, k, _ in pics])
        hv, hd = sv >= t, sd >= DET_THRESHOLD
        results["scores"][set_name] = [[int(l), round(float(x), 4), str(k)] for l, x, k in zip(lab, sv, kind)]
        if set_name == "everyday":
            tab = kind == "Tablet computer"
            groups = [("no phone, tablets aside", ~lab & ~tab), ("tablets (not gating)", ~lab & tab)]
        else:
            groups = [("phones", lab), ("no phone (false alarms)", ~lab)]
        for label, m in groups:
            x, y, p = mcnemar(hv & m, hd & m)
            lines.append(f"| {set_name} {label} | {int(m.sum())} | {int((hd & m).sum())} | {int((hv & m).sum())} | {x} / {y}, p={p:.2g} |")
        if set_name in ("held", "fresh", "everyday"):
            for k in sorted(set(kind[~lab]), key=lambda k: -(kind[~lab] == k).sum()):
                m = ~lab & (kind == k)
                kinds_out.append(f"{set_name} {k}: {int(m.sum())} pictures, detector {int((hd & m).sum())}, verifier {int((hv & m).sum())}")
    RESULTS = DATA / "results"
    (RESULTS / f"held-verifier{name}.json").write_text(json.dumps(results))
    (RUNS / f"final-{name}.md").write_text("\n".join(lines + [""] + kinds_out) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print("\n".join(kinds_out))
    print(f"wrote {RESULTS / f'held-verifier{name}.json'}; replay with: evaluate.py replay verifier{name}@{t} heldB-epoch0@0.24 shipped@0.36")


def train_inodes(name: str) -> set[int]:
    """File ids of every picture in a detector dataset's training split (hard links share them)."""
    import os

    return {os.stat(f).st_ino for f in (DATA / name / "images" / "train").iterdir()}


def clean() -> None:
    """Which validation groups and pictures held-B (held2) and heldH (held6) trained on; writes the pictures
    in neither to data/verify/clean-val.txt, and checks the proctoring frames."""
    import os

    rows, pool, part = rows_and_parts()
    sets = {n: train_inodes(n) for n in ("held2", "held6")}
    pics = defaultdict(lambda: [None, 0, set()])  # image -> [group, phone, where]
    for r, p, pt in zip(rows, pool, part):
        if pt != "val" or p == "proctval":
            continue
        e = pics[r["image"]]
        e[0], e[1] = r["group"], max(e[1], int(r["label"]))
        ino = os.stat(r["image"]).st_ino
        e[2] = {n for n, s in sets.items() if ino in s}
    def where(w):
        return "both" if len(w) == 2 else next(iter(w)) if w else "neither"
    groups = defaultdict(set)
    for im, (g, _, w) in pics.items():
        groups[g] |= w
    print("validation groups:", dict(Counter(where(w) for w in groups.values())))
    print("validation pictures:", dict(Counter(where(w) for _, _, w in pics.values())))
    print("validation phone pictures:", dict(Counter(where(w) for _, ph, w in pics.values() if ph)))
    keep = sorted(im for im, (g, _, _) in pics.items() if not groups[g])
    (VERIFY / "clean-val.txt").write_text("\n".join(keep), encoding="utf-8")
    (VERIFY / "clean-groups.txt").write_text("\n".join(sorted(g for g, w in groups.items() if not w)), encoding="utf-8")
    first = {}
    for r, p, pt in zip(rows, pool, part):
        if pt == "val" and p != "proctval" and r["image"] in set(keep):
            first.setdefault(r["image"], r["source"])
    print(f"clean validation: {len(keep)} pictures in groups neither trained on, {sum(pics[i][1] for i in keep)} with a phone; "
          f"by source: {dict(Counter(first.values()))}")
    proct = {os.stat(r["image"]).st_ino for r in read(VERIFY / "test-proctval.csv")}
    print("proctoring validation frames in held2 / held6 train:", len(proct & sets["held2"]), "/", len(proct & sets["held6"]),
          f"of {len(proct)}")


# ---------------------------------------------------------------- four-way comparison (detector x verifier)


def clean_pictures() -> list[dict]:
    """Every picture of the clean validation groups (neither detector trained on them): held5 training pictures
    (repeats aside) traced to their group, and the everyday pictures; with a picture label and kind."""
    import os

    import verifier_data as vd

    groups = set((VERIFY / "clean-groups.txt").read_text(encoding="utf-8").split("\n"))
    known = vd.origins()
    fix_phone = {f["image"] for f in read(VERIFY / "labelfix.csv") if f["action"] == "relabel" and f["new_label"] == "1"}
    rows, pool, _ = rows_and_parts()
    kind_of = {}
    for r in sorted((r for r, p in zip(rows, pool) if p != "proctval" and r["det"]), key=lambda r: float(r["det"])):
        kind_of[r["image"]] = r["kind"]  # the loudest candidate's kind wins
    out = []
    for f in sorted((DATA / "held5" / "images" / "train").iterdir()):
        if re.search(r"_r\d+$", f.stem):
            continue
        info = known.get(os.stat(f).st_ino)
        if not info or info["group"] not in groups:
            continue
        lbl = DATA / "held5" / "labels" / "train" / (f.stem + ".txt")
        phone = info["kind"] == "phone" or str(f) in fix_phone or any(
            line.split()[0] == "67" for line in (lbl.read_text().splitlines() if lbl.is_file() else []) if line)
        out.append({"image": str(f), "label": int(phone), "source": info["source"], "group": info["group"],
                    "kind": "phone" if phone else kind_of.get(str(f), info["kind"] or "background")})
    seen = set()
    for r in read(VERIFY / "train-everyday.csv"):
        if r["group"] in groups and r["image"] not in seen:
            seen.add(r["image"])
            out.append({"image": r["image"], "label": 0, "source": r["source"], "group": r["group"],
                        "kind": kind_of.get(r["image"], r["kind"])})
    return out


def worker_detector(onnx: Path, device: str = "cpu"):
    sys.path.insert(0, str(HERE.parent))
    from detectors import UltralyticsYoloDetector

    return UltralyticsYoloDetector(onnx, phone_score=0.02, person_score=1.01, threads=4, device=device)


def index_pictures(det, items: list[dict], path: Path) -> None:
    """Candidate rows (the worker's decode, phone score 0.02, top 3), a blank row for a picture with none."""
    import verifier_data as vd

    out = []
    for n, it in enumerate(items):
        if n % 500 == 0:
            log(f"  {path.name} {n}/{len(items)}")
        found = vd.candidates(det, cv2.imread(it["image"]))
        for x1, y1, x2, y2, sc in found:
            out.append({**it, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "det": sc, "origin": "detector"})
        if not found:
            out.append({**it, "x1": "", "y1": "", "x2": "", "y2": "", "det": "", "origin": "detector"})
    vd.write(path, out)


def four_cands(name: str, onnx: str) -> None:
    """A detector's candidates on clean validation and the proctoring frames: data/verify/four-NAME-*.csv."""
    det = worker_detector(Path(onnx))
    index_pictures(det, clean_pictures(), VERIFY / f"four-{name}-clean.csv")
    proct = {}
    for r in read(VERIFY / "test-proctval.csv"):
        proct.setdefault(r["image"], {k: r[k] for k in ("image", "label", "source", "group", "kind")})
    index_pictures(det, list(proct.values()), VERIFY / f"four-{name}-proctval.csv")


# ---------------------------------------------------------------- the training picture list

TEST_ROOTS = ("held", "test", "sets/proctval", "everyday", "fresh")
SAME = 3  # ahash bits (of 256) within which two pictures count as the same picture


def ahash2(path: str) -> tuple[int, int] | None:
    """ahash of the picture and of its mirror image (16x16 mean threshold)."""
    img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if img is None:
        return None
    small = cv2.resize(img, (16, 16), interpolation=cv2.INTER_AREA)
    bits = lambda a: int("".join("1" if b else "0" for b in (a > a.mean()).flatten()), 2)
    return bits(small), bits(small[:, ::-1])


def hashes(paths: list[str]) -> dict[str, tuple[int, int]]:
    """ahash2 of each path, cached by path, size and time (data/verify/hash-cache.json)."""
    import os

    cache_file = VERIFY / "hash-cache.json"
    cache = json.loads(cache_file.read_text()) if cache_file.is_file() else {}
    out, new = {}, 0
    for p in paths:
        st = os.stat(p)
        key = f"{p}|{st.st_size}|{int(st.st_mtime)}"
        if key not in cache:
            h = ahash2(p)
            cache[key] = [str(h[0]), str(h[1])] if h else None
            new += 1
        if cache[key]:
            out[p] = (int(cache[key][0]), int(cache[key][1]))
    if new:
        cache_file.write_text(json.dumps(cache))
    return out


def held_out_pictures() -> list[str]:
    """Every validation (val3) and test picture: none of them, nor a copy or mirror image, may be trained on."""
    tests = [str(p) for r in TEST_ROOTS for p in (DATA / r).rglob("*") if p.suffix.lower() in (".jpg", ".jpeg", ".png")]
    return [r["image"] for r in read(VERIFY / VAL3)] + tests


def same_pictures(paths: list[str]) -> dict[str, tuple[str, int]]:
    """Paths whose picture, or its mirror image, is within SAME bits of a validation or test picture."""
    words = lambda h: [(h >> (64 * k)) & (2**64 - 1) for k in range(3, -1, -1)]
    held = hashes(held_out_pictures())
    keys = list(held)
    H = np.array([words(held[k][0]) for k in keys], dtype=np.uint64)
    out = {}
    for p, (h, m) in hashes(paths).items():
        for v in (h, m):
            d = np.bitwise_count(H ^ np.array(words(v), dtype=np.uint64)).sum(1)
            j = int(d.argmin())
            if d[j] <= SAME and (p not in out or d[j] < out[p][1]):
                out[p] = (keys[j], int(d[j]))
    return out


def session_key(group: str) -> str | None:
    """The capture session or photo a group comes from, so two exports or crops of one session match:
    the dataset prefix and "-N-" copies ignored, a Windows camera name to the minute (WIN_YYYYMMDD_HH_MM),
    the hold-oghj8 phone uploads (UUIDs with -826x-11ed-) as one session. None where the group itself is the
    unit (proctoring stretches, COCO pictures) or the name says nothing (images12, numbers)."""
    g = re.sub(r"^syn-", "", group)
    if "proctoring" in g or g.startswith("coco:"):
        return None
    g = g.split(":")[-1]
    m = re.match(r"WIN_\d{8}_\d\d_\d\d", g)
    if m:
        return m[0]
    if re.search(r"-826[0-9a-f]-11ed-", g):
        return "UUID826"
    g = re.sub(r"-\d+-", "-", g)
    g = re.sub(r"(-copy)?(-\d+)?-?(_jpe?g|_png)*$", "", g, flags=re.I)
    if len(g) <= 5 or re.fullmatch(r"[\d_-]+", g) or re.fullmatch(r"(images?|img|image_?\d*|monami|maxresdefault|download|unnamed|default)[\d_-]*", g, flags=re.I):
        return None
    return g[:44]


def picture_list(dataset: str, out: str) -> None:
    """The second look's training pictures: the detector dataset's train split as trained (DATASET/sources.csv
    gives each picture's original, also for the pictures the build put back or renamed "nodistil-"; heldtrain7
    gives source and group), the object pictures (objects-pick.csv, train part) and the everyday look-alikes.
    Left out of every pool: val3 (VAL3) by group and by capture session (session_key), the audit's held7
    drop.csv and eye.csv pictures, its v2 drop.csv pictures outside held7 (the held7 ones shared a session
    with val3 pictures since removed from it), and any picture that is a validation or test picture or a
    mirror image of one. No synthetic pictures. Writes data/verify/OUT (image, pool, source, group, label,
    kind, origin) and OUT's .excluded.csv."""
    import os

    import verifier_data as vd

    root = DATA / dataset
    held_items = {it["path"]: it for it in json.loads((DATA / "heldtrain7" / "items.json").read_text())}
    item_by_ino = {os.stat(p).st_ino: p for p in held_items}
    sources = {r["image"]: (r["source"], r["route"]) for r in csv.DictReader((root / "sources.csv").open(encoding="utf-8"))
               if r["split"] == "train"}
    origin_of, rows, unknown = {}, [], []
    for img in sorted((root / "images" / "train").iterdir()):
        if re.search(r"_r\d+$", img.stem):
            continue  # a repeat copy of a held no-phone picture
        name = img.name
        if name not in sources and name.startswith("nodistil-") and name[9:] in sources:
            sources[name] = (sources[name[9:]][0], "renamed nodistil")
        if name not in sources and re.match(r"(nodistil-)?fixed-", name):
            stem = re.sub(r"^(nodistil-)?fixed-", "", img.stem)
            held5 = [f for f in (DATA / "held5" / "images").glob(f"*/{stem}.*")]
            if held5 and os.stat(held5[0]).st_ino in item_by_ino:
                sources[name] = (item_by_ino[os.stat(held5[0]).st_ino], "put back")
        if name not in sources:
            unknown.append(name)
            continue
        o, route = sources[name]
        origin_of[str(img)] = o
        if o in held_items:
            it = held_items[o]
            source, group, kind = f"held-{it['source']}", f"held:{it['group']}", it["kind"]
        elif "\\unstretched\\" in o:
            source, group, kind = "proctoring", vd.stretch_group(vd.PROCT, Path(o).name), ""
        elif "\\raw\\coco\\" in o:
            source, group, kind = "coco", f"coco:{int(Path(o).stem)}", ""
        elif "\\raw\\oi\\" in o:
            source, group, kind = "openimages", f"oi:{Path(o).stem}", ""
        else:
            raise SystemExit(f"unknown original {o}")
        lbl = root / "labels" / "train" / (img.stem + ".txt")
        phone = any(l.split()[0] == str(vd.PHONE) for l in (lbl.read_text().splitlines() if lbl.is_file() else []) if l.strip())
        rows.append({"image": str(img), "pool": dataset, "source": source, "group": group, "label": int(phone),
                     "kind": "phone" if phone else kind, "origin": o, "route": route,
                     "doubt": not phone and o in held_items and (held_items[o]["phone"] or held_items[o]["kind"] == "phone")})
    if unknown:
        raise SystemExit(f"{len(unknown)} pictures with no original: {unknown[:5]}")
    seen = set()
    for r in read(VERIFY / "objects-pick.csv"):
        if r["part"] == "train" and r["image"] not in seen:
            seen.add(r["image"])
            rows.append({"image": r["image"], "pool": "objects", "source": r["source"], "group": r["group"], "label": 0,
                         "kind": r["kind"], "origin": r["image"], "route": ""})
    by = {}
    for r in read(VERIFY / "train-everyday.csv"):
        e = by.setdefault(r["image"], {"image": r["image"], "pool": "everyday", "source": r["source"], "group": r["group"],
                                       "label": 0, "kind": r["kind"], "origin": r["image"], "route": ""})
        e["label"] = max(e["label"], int(r["label"]))
    rows += by.values()

    # what is left out, and why
    val3 = read(VERIFY / VAL3)
    val3_groups = {r["group"] for r in val3}
    val3_sessions = {k: r["image"] for r in val3 for k in [session_key(r["group"])] if k}
    val3_ino = {os.stat(r["image"]).st_ino for r in val3}
    gone = {}
    for r in csv.DictReader((AUDIT7 / "drop.csv").open(encoding="utf-8")):
        gone[r["held7_image"]] = "audit held7 drop.csv: " + r["reason"]
        if r["original"]:
            gone[r["original"]] = "audit held7 drop.csv: " + r["reason"]
    for r in csv.DictReader((AUDIT7 / "eye.csv").open(encoding="utf-8")):
        gone.setdefault(r["image"], f"audit held7 eye.csv: {r['problem']} ({'sure' if r['sure'] == 'yes' else 'unsure'})")
        if r["image"] in origin_of:
            gone.setdefault(origin_of[r["image"]], f"audit held7 eye.csv: {r['problem']}")
    for r in csv.DictReader((AUDIT_V2 / "drop.csv").open(encoding="utf-8")):
        if r["pool"] != dataset:
            gone[r["image"]] = "audit v2 drop.csv: " + r["reason"]
    kept, excluded = [], []
    for r in rows:
        key = session_key(r["group"])
        why = (gone.get(r["image"]) or gone.get(r["origin"]) or
               ("its source calls it a phone picture, but it has no phone label" if r.get("doubt") else None) or
               ("in val3 (same group or file)" if r["group"] in val3_groups or os.stat(r["origin"]).st_ino in val3_ino else None) or
               (f"same capture session as val3 {val3_sessions[key]} ({key})" if key in val3_sessions else None))
        (excluded if why else kept).append({**r, "why": why} if why else r)
    same = same_pictures([r["image"] for r in kept])
    for r in list(kept):
        if r["image"] in same:
            kept.remove(r)
            excluded.append({**r, "why": f"same picture as {same[r['image']][0]} ({same[r['image']][1]} bits, mirror included)"})
    fields = ["image", "pool", "source", "group", "label", "kind", "origin", "route"]
    with (VERIFY / out).open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(kept)
    with (VERIFY / (Path(out).stem + ".excluded.csv")).open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fields + ["why"], extrasaction="ignore")
        w.writeheader()
        w.writerows(excluded)
    print(f"{out}: {len(kept)} pictures ({sum(r['label'] for r in kept)} phone); left out {len(excluded)}; "
          f"routes {dict(Counter(r['route'].split(' ')[0] for r in kept if r['pool'] == dataset))}")
    for (pool, source), n in sorted(Counter((r["pool"], r["source"]) for r in kept).items()):
        ph = sum(1 for r in kept if r["pool"] == pool and r["source"] == source and r["label"] == 1)
        print(f"  {pool} {source}: {ph} phone, {n - ph} without")
    print("left out: " + str(dict(Counter((r["pool"], re.sub(r"(same picture as|same capture session as val3).*", r"\1", r["why"])
                                           [:70]) for r in excluded).most_common())))


def labelfix_boxes(pics: list[dict]) -> tuple[dict, list[dict]]:
    """labelfix.csv's box fixes placed on the listed pictures: the fixed file and the listed picture share the
    original file (a hard link, or the picture was reshaped from it: a stretch, no crop or pad, checked on
    40 pictures, correlation 0.998 or more), so a box keeps its position as shares of width and height.
    Returns {image: [(fix, box in the picture's pixels)]} and every fix with where it went."""
    import os

    by_origin = defaultdict(list)
    for p in pics:
        try:
            by_origin[os.stat(p["origin"]).st_ino].append(p)
        except OSError:
            pass
    placed, report = defaultdict(list), []
    for f in read(VERIFY / "labelfix.csv"):
        try:
            hits = by_origin.get(os.stat(f["image"]).st_ino, [])
        except OSError:
            hits = []
        if not hits:
            report.append({**f, "picture": "", "box": ""})
            continue
        fh, fw = cv2.imread(f["image"]).shape[:2]
        for p in hits:
            ph, pw = cv2.imread(p["image"]).shape[:2]
            x1, y1, x2, y2 = box_of(f)
            box = (x1 / fw * pw, y1 / fh * ph, x2 / fw * pw, y2 / fh * ph)
            placed[p["image"]].append((f, box))
            report.append({**f, "picture": p["image"], "box": " ".join(f"{v:.1f}" for v in box)})
    return placed, report


def labelfix_carry(pictures: str) -> None:
    """Where labelfix.csv's fixes land on a picture list, and whether the picture's detector label (held7)
    already agrees: data/verify/audit/labelfix-carry.csv and a sheet of the placed ones."""
    import verifier_data as vd

    pics = read(VERIFY / pictures)
    placed, report = labelfix_boxes(pics)
    excluded = {}
    for name in (Path(pictures).stem + ".excluded.csv",):
        for r in read(VERIFY / name):
            excluded[r["origin"]] = r["why"]
    import os

    ex_ino = {}
    for k, v in [(r["source"], r["reason"]) for r in read(DATA / "held7" / "excluded.csv")] + list(excluded.items()):
        try:
            ex_ino[os.stat(k).st_ino] = v
        except OSError:
            pass
    src_ino = {}
    for r in read(DATA / "held7" / "sources.csv"):
        try:
            src_ino[os.stat(r["source"]).st_ino] = r
        except OSError:
            pass
    audit = {r["image"] for r in read(VERIFY / "audit" / "training-fixes.csv")}
    out = []
    for r in report:
        if r["picture"]:
            img = r["picture"]
            lbl = Path(img.replace("\\images\\", "\\labels\\")).with_suffix(".txt")
            h, w = cv2.imread(img).shape[:2]
            phones = [tuple(b[1:]) for b in vd.yolo_boxes(lbl, w, h) if b[0] == vd.PHONE] if lbl.is_file() else []
            box = tuple(map(float, r["box"].split()))
            on = any(vd.iou(box, g) > 0.5 for g in phones)
            wants_phone = r["action"] == "relabel" and r["new_label"] == "1"
            status = "applied"
            agrees = "yes" if on == wants_phone else "NO"
        else:
            ino = os.stat(r["image"]).st_ino
            why = ex_ino.get(ino)
            s7 = src_ino.get(ino)
            if why:
                status = f"covered: left out ({why})"
            elif s7 and s7["split"] == "val":
                status = "covered: in the detector's validation split, not a training picture"
            elif s7 and not (DATA / "held7" / "images" / "train" / s7["image"]).is_file():
                status = "covered: the build applied it and took the picture out (its last phone went)"
            elif r["image"] in audit:
                status = "covered: training-fixes.csv"
            elif not s7:
                status = "not found: the detector build left the picture out (nothing to fix)"
            else:
                status = "not found"
            agrees = ""
        out.append({**r, "status": status, "held7_label_agrees": agrees})
    with (VERIFY / "audit" / "labelfix-carry.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, list(out[0]))
        w.writeheader()
        w.writerows(out)
    print(f"{len(read(VERIFY / 'labelfix.csv'))} fixes: " + str(dict(Counter(o["status"].split(":")[0] for o in out))) +
          f"; applied with the held7 label disagreeing: {sum(1 for o in out if o['held7_label_agrees'] == 'NO')}")
    tiles = []
    for o in out:
        if o["status"] == "applied":
            img = cv2.imread(o["picture"])
            x1, y1, x2, y2 = map(float, o["box"].split())
            cx, cy, side = (x1 + x2) / 2, (y1 + y2) / 2, max(x2 - x1, y2 - y1, 40) * 3
            t = crop(img, (x1, y1, x2, y2), 3.0, 200)
            k = 200 / side
            cv2.rectangle(t, (int(100 + (x1 - cx) * k), int(100 + (y1 - cy) * k)), (int(100 + (x2 - cx) * k), int(100 + (y2 - cy) * k)),
                          (0, 255, 0) if o["new_label"] == "1" else (0, 0, 255), 2)
            cv2.putText(t, f"{len(tiles)} {o['action'][:4]}{o['new_label']} {o['held7_label_agrees']}", (3, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 0), 1)
            tiles.append(t)
    if tiles:
        cols = 8
        tiles += [np.full_like(tiles[0], 40)] * (-len(tiles) % cols)
        sheet = np.vstack([np.hstack(tiles[i:i + cols]) for i in range(0, len(tiles), cols)])
        cv2.imwrite(str(VERIFY / "audit" / "labelfix-carry.jpg"), sheet)


def train_rows_from(onnx: str, pictures: str, out: str, device: str = "cpu") -> None:
    """Training rows of a detector on a picture list (from `pictures`): each labelled phone (gt), each
    labelled object of the object and everyday pictures, and the detector's candidates (the worker's decode,
    phone 0.02, top 3), a candidate on a labelled phone (IoU > 0.4) a phone row, one elsewhere on a phone
    picture left out, one on a picture without a phone a "not a phone" row of the kind it sits on.
    On object and everyday pictures a candidate on no labelled object (IoU <= 0.3) is skipped: nobody looked
    at what it sits on. labelfix.csv boxes are carried over by IoU > 0.5 (labelfix_boxes)."""
    import os

    import verifier_data as vd

    det = worker_detector(Path(onnx), device)
    gt_objects = defaultdict(list)
    for r in read(VERIFY / "objects-pick.csv"):
        gt_objects[r["image"]].append(r)
    gt_rows = defaultdict(list)
    for name in ("train-everyday.csv", "train-synthetic.csv"):
        for r in read(VERIFY / name):
            if r["origin"] in ("gt", "synthetic") and not r["det"]:
                gt_rows[r["image"]].append(r)
    rows, skipped = [], Counter()
    pics = read(VERIFY / pictures)
    fixes, _ = labelfix_boxes(pics)
    for n, p in enumerate(pics):
        if n % 1000 == 0:
            log(f"  {pictures} {n}/{len(pics)}")
        img = cv2.imread(p["image"])
        h, w = img.shape[:2]
        base = {"image": p["image"], "source": p["source"], "group": p["group"], "pool": p["pool"]}
        objs = []  # (kind, box) of labelled things that are not phones
        phones = []
        if p["pool"] == "objects":
            for r in gt_objects[p["image"]]:
                cx, cy, bw, bh = (float(r[k]) for k in ("cx", "cy", "w", "h"))
                objs.append((r["kind"], ((cx - bw / 2) * w, (cy - bh / 2) * h, (cx + bw / 2) * w, (cy + bh / 2) * h)))
        elif p["pool"] in ("everyday", "synthetic"):
            for r in gt_rows[p["image"]]:
                (phones if r["label"] == "1" else objs).append(box_of(r) if r["label"] == "1" else (r["kind"], box_of(r)))
        else:
            lbl = Path(p["image"].replace("\\images\\", "\\labels\\")).with_suffix(".txt")
            for c, *b in vd.yolo_boxes(lbl, w, h):
                if c == vd.PHONE:
                    phones.append(tuple(b))
                elif c != 0:
                    objs.append((vd.COCO_NAMES[c], tuple(b)))
        cand = [{**base, "x1": g[0], "y1": g[1], "x2": g[2], "y2": g[3], "label": 1, "kind": "phone", "det": "", "origin": "gt"} for g in phones]
        cand += [{**base, "x1": g[0], "y1": g[1], "x2": g[2], "y2": g[3], "label": 0, "kind": k, "det": "", "origin": "gt"}
                 for k, g in objs if p["pool"] in ("objects", "everyday", "synthetic")]
        for x1, y1, x2, y2, score in vd.candidates(det, img):
            box = (x1, y1, x2, y2)
            if phones:
                if max(vd.iou(box, g) for g in phones) <= 0.4:
                    skipped["detector box off the labelled phone"] += 1
                    continue
                label, kind = 1, "phone"
            else:
                over = max(objs, key=lambda o: vd.iou(box, o[1]), default=None)
                on = over is not None and vd.iou(box, over[1]) > 0.3
                if not on and p["pool"] in ("objects", "everyday"):
                    skipped["object or everyday candidate on no labelled object"] += 1
                    continue  # whatever it sits on was never looked at: it may be a phone
                label, kind = 0, over[0] if on else (p["kind"] if p["kind"] not in ("", "phone", "other") else "background")
            cand.append({**base, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "label": label, "kind": kind, "det": score, "origin": "detector"})
        linked = fixes.get(p["image"], [])
        for r in cand:
            near = [(vd.iou((r["x1"], r["y1"], r["x2"], r["y2"]), fb), fx) for fx, fb in linked]
            fx = max(near, key=lambda t: t[0], default=(0, None))
            fx = fx[1] if fx[0] > 0.5 else None
            if fx and fx["action"] == "drop":
                skipped["labelfix drop"] += 1
                continue
            if fx:
                r = {**r, "label": int(fx["new_label"]), "kind": "phone" if fx["new_label"] == "1" else r["kind"]}
                skipped[f"labelfix relabel to {fx['new_label']}"] += 1
            rows.append(r)
        if not cand:
            skipped["no row (no label, no candidate)"] += 1
    for r in rows:
        for k in ("x1", "y1", "x2", "y2"):
            r[k] = f"{float(r[k]):.1f}"
        r["det"] = "" if r["det"] == "" else f"{float(r['det']):.4f}"
    with (VERIFY / out).open("w", newline="", encoding="utf-8") as fh:
        wr = csv.DictWriter(fh, ["image", "x1", "y1", "x2", "y2", "label", "source", "group", "kind", "det", "origin", "pool"])
        wr.writeheader()
        wr.writerows(rows)
    print(f"{out}: {len(rows)} rows ({sum(int(r['label']) for r in rows)} phone) on {len({r['image'] for r in rows})} pictures; {dict(skipped)}")


def four(setups: list[str]) -> None:
    """Set-ups DET[+VERIFIER.onnx] side by side on clean validation + proctoring frames, at both rules, every
    number against held-B alone at 0.24 (the shipped detector): rule 1, the lowest threshold with no more
    false alarms than it on the proctoring frames and on clean validation; rule 2, the highest catching as
    many phones as it (each set), with the fewest false alarms. Detector alone: the lowest threshold
    within held-B's proctoring false alarms (16), and 0.24 for held-B."""
    config = json.loads((RUNS / "config.json").read_text())
    data = {}

    def load(det_name, ver):
        out = {}
        for part_name in ("clean", "proctval"):
            rows = read(VERIFY / f"four-{det_name}-{part_name}.csv")
            order, by = [], {}
            for i, r in enumerate(rows):
                if r["image"] not in by:
                    order.append(r["image"])
                    by[r["image"]] = (int(r["label"]), r["kind"], [])
                if r["det"]:
                    by[r["image"]][2].append(i)
            pics = [by[im] for im in order]
            det = np.array([float(r["det"]) if r["det"] else 0.0 for r in rows])
            v = None
            if ver:
                v = onnx_logits(session(Path(ver)), rows, [i for _, _, m in pics for i in m], config["scale"], config["size"])
            out[part_name] = (pics, det, v)
        return out

    ref = load("heldB", None)

    def scores(d, w, floor):
        return {k: picture_scores(p, fused(det, v, w, floor)) for k, (p, det, v) in d.items()}

    def count(d, s, t):
        c = {}
        for k, (p, _, _) in d.items():
            lab = np.array([l for l, _, _ in p])
            c[k] = (int(((s[k] >= t) & (lab == 1)).sum()), int(((s[k] >= t) & (lab == 0)).sum()), int(lab.sum()), int((lab == 0).sum()))
        return c

    base = count(ref, scores(ref, 1, 0), DET_THRESHOLD)
    print(f"clean validation: {base['clean'][2]} phone pictures, {base['clean'][3]} without; proctoring {base['proctval'][2]} / {base['proctval'][3]}")

    def line(label, d, s, t, extra=""):
        c = count(d, s, t)
        kinds = defaultdict(lambda: [0, 0])
        for k in ("clean", "proctval"):
            for (lab, kind, _), x in zip(d[k][0], s[k]):
                if not lab:
                    kinds[kind][0] += 1
                    kinds[kind][1] += int(x >= t)
        top = sorted(((k, v) for k, v in kinds.items() if v[1]), key=lambda kv: -kv[1][1])[:10]
        print(f"| {label} | {t} {extra}| {c['clean'][0] + c['proctval'][0]} | {c['clean'][0]} / {c['proctval'][0]} | "
              f"{c['clean'][1] + c['proctval'][1]} | {c['clean'][1]} / {c['proctval'][1]} | " + ", ".join(f"{k} {v[1]}/{v[0]}" for k, v in top) + " |")

    print("| set-up | threshold | phones | clean / proctoring | false alarms | clean / proctoring | false alarms by kind |")
    print("|---|---|---|---|---|---|---|")
    for setup in setups:
        det_name, _, ver = setup.partition("+")
        d = load(det_name, ver or None)
        if not ver:
            s = scores(d, 1, 0)
            t = DET_THRESHOLD if det_name == "heldB" else next(
                (float(t) for t in THRESHOLDS if count(d, s, t)["proctval"][1] <= base["proctval"][1]), 1.0)
            line(f"{det_name} alone", d, s, t)
            continue
        best1 = best2 = None
        for w in (0.5, 1, 2, 4):
            for floor in (0.02, 0.05):
                s = scores(d, w, floor)
                t1 = next((float(t) for t in THRESHOLDS if count(d, s, t)["proctval"][1] <= base["proctval"][1]
                           and count(d, s, t)["clean"][1] <= base["clean"][1]), 1.0)
                c1 = count(d, s, t1)
                key1 = (c1["clean"][0] + c1["proctval"][0], -(c1["clean"][1] + c1["proctval"][1]))
                if best1 is None or key1 > best1[0]:
                    best1 = (key1, w, floor, t1)
                ok = [float(t) for t in THRESHOLDS if count(d, s, t)["clean"][0] >= base["clean"][0]
                      and count(d, s, t)["proctval"][0] >= base["proctval"][0]]
                t2 = max(ok, default=0.01)
                c2 = count(d, s, t2)
                key2 = (c2["clean"][1] + c2["proctval"][1], -t2)
                if best2 is None or key2 < best2[0]:
                    best2 = (key2, w, floor, t2)
        for rule, (_, w, floor, t) in (("rule 1", best1), ("rule 2", best2)):
            line(f"{det_name} + {Path(ver).stem}, {rule}", d, scores(d, w, floor), t, f"(w {w}, floor {floor}) ")


def rule3_sets(det_name: str = "heldB") -> dict:
    """Validation for the third rule: the held-out pool val3 (data/verify/val3-final.csv, indexed by the detector
    as val3-DET.csv) in its two parts, proctoring and the rest, and the proctoring validation frames
    (four-DET-proctval.csv, labels as corrected by the audit) for the false-alarm budget. Candidate rows and
    pictures (label, kind, row indexes) of each."""
    sets = {}
    members = {r["image"] for r in read(VERIFY / VAL3)}
    val3 = [r for r in read(VERIFY / f"val3-{det_name}.csv") if r["image"] in members]
    for part, keep in (("proctoring", lambda r: r["source"] == "proctoring"), ("rest", lambda r: r["source"] != "proctoring")):
        sets[part] = [r for r in val3 if keep(r)]
    sets["proctval"] = read(VERIFY / f"four-{det_name}-proctval.csv")
    out = {}
    for k, rows in sets.items():
        by = {}
        for i, r in enumerate(rows):
            e = by.setdefault(r["image"], [int(r["label"]), r["kind"], []])
            if r["det"]:
                e[2].append(i)
        out[k] = (rows, [tuple(e) for e in by.values()])
    return out


def run_val_logits(name: str, sets: dict) -> dict:
    """A tuned run's logits on the rule-3 validation rows, cached in its folder."""
    cache = RUNS / name / "rule3-logits.npz"
    if cache.is_file():
        z = np.load(cache)
        if all(k in z and len(z[k]) == len(sets[k][0]) for k in sets):
            return {k: z[k] for k in sets}
    import torch

    ck = torch.load(RUNS / name / "best.pt", weights_only=False)
    model = verifier_module(ck["size"], ck["blocks"])
    model.load_state_dict(ck["state"])
    model = model.cuda().eval()
    out = {k: run_logits(model, rows, [i for _, _, m in pics for i in m], ck["scale"], ck["size"]) for k, (rows, pics) in sets.items()}
    np.savez(cache, **out)
    return out


BASE_T = 0.24  # the shipped detector's threshold: the rule's detector-alone baseline
BASE_DET = "heldB"  # the shipped detector, whose val3 candidates are val3-heldB.csv
TOP = 2  # candidates the fusion checks per picture


def rule3(names: list[str], det_name: str = "heldB") -> list[dict]:
    """The third rule, per run: the detector alone is held-B at its shipped BASE_T. Among w in {0.5, 1, 2, 4},
    floor in {0.02, 0.05} and every T, with the top TOP candidates checked, keep the points with val3 false
    alarms at most half the detector's and at least its phones on val3's proctoring part AND on its rest,
    counted separately; of those the most phones, ties to fewer false alarms, then the higher T. With no runs,
    only the baseline. Proctoring validation (labels as corrected by the audit) is reported, not used."""
    sets = rule3_sets(det_name)
    for k, (rows, pics) in list(sets.items()):  # the top TOP candidates of each picture, by detector score
        sets[k] = (rows, [(l, kind, sorted(m, key=lambda i: -float(rows[i]["det"]))[:TOP]) for l, kind, m in pics])

    def scores(k, w, floor, ver):
        rows, pics = sets[k]
        det = np.array([float(r["det"]) if r["det"] else 0.0 for r in rows])
        return picture_scores(pics, fused(det, ver[k] if ver else None, w, floor))

    lab = {k: np.array([l for l, _, _ in sets[k][1]]) for k in sets}
    n_none = int((lab["proctoring"] == 0).sum() + (lab["rest"] == 0).sum())

    def counts(sc, t):
        caught = {k: int(((sc[k] >= t) & (lab[k] == 1)).sum()) for k in sets}
        fa = {k: int(((sc[k] >= t) & (lab[k] == 0)).sum()) for k in sets}
        return caught["proctoring"], caught["rest"], fa["proctoring"] + fa["rest"], fa["proctval"], caught["proctval"]

    base_sets = rule3_sets(BASE_DET)
    base_sc = {k: picture_scores(base_sets[k][1], np.array([float(r["det"]) if r["det"] else 0.0 for r in base_sets[k][0]]))
               for k in sets}
    base_lab = {k: np.array([l for l, _, _ in base_sets[k][1]]) for k in sets}
    assert all((base_lab[k] == 1).sum() == (lab[k] == 1).sum() and len(base_lab[k]) == len(lab[k]) for k in sets)
    caught = {k: int(((base_sc[k] >= BASE_T) & (base_lab[k] == 1)).sum()) for k in sets}
    fa = {k: int(((base_sc[k] >= BASE_T) & (base_lab[k] == 0)).sum()) for k in sets}
    bpp, bpr, bfa, bpf, bpc = caught["proctoring"], caught["rest"], fa["proctoring"] + fa["rest"], fa["proctval"], caught["proctval"]
    print(f"rule 3 validation: val3 proctoring {len(sets['proctoring'][1])} pictures ({int(lab['proctoring'].sum())} phone), rest "
          f"{len(sets['rest'][1])} ({int(lab['rest'].sum())} phone); proctoring validation {len(sets['proctval'][1])} "
          f"({int(lab['proctval'].sum())} phone, {int((lab['proctval'] == 0).sum())} without)")
    print(f"  shipped {BASE_DET} alone at {BASE_T}: val3 phones proctoring {bpp}, rest {bpr}; val3 false alarms {bfa}/{n_none}; "
          f"proctoring validation phones {bpc}, false alarms {bpf}")
    for k in ("proctoring", "rest"):
        by_kind = Counter(kd for (l, kd, _), sc in zip(base_sets[k][1], base_sc[k]) if l == 0 and sc >= BASE_T)
        print(f"  its val3 false alarms by kind ({k}): {dict(by_kind.most_common())}")
    out = []
    for name in names:
        ver = run_val_logits(name, sets)
        best = None
        for w in (0.5, 1, 2, 4):
            for floor in (0.02, 0.05):
                sc = {k: scores(k, w, floor, ver) for k in sets}
                for t in THRESHOLDS:
                    pp, pr, fa, pf, pc = counts(sc, t)
                    if pp < bpp or pr < bpr or fa > bfa / 2:
                        continue
                    if best is None or (-(pp + pr), fa, -t) < (-(best["phones_proctoring"] + best["phones_rest"]), best["fa"], -best["t"]):
                        best = {"run": name, "w": w, "floor": floor, "t": float(t), "phones_proctoring": pp, "phones_rest": pr,
                                "fa": fa, "proct_fa": pf, "proct_phones": pc}
        out.append(best)
        print(f"  {name}: " + (f"w {best['w']}, floor {best['floor']}, T {best['t']}: phones proctoring {best['phones_proctoring']}, "
              f"rest {best['phones_rest']}; false alarms {best['fa']}/{n_none}; proctoring validation {best['proct_phones']} phones, "
              f"{best['proct_fa']} false alarms" if best else "no point meets the rule"))
    got = [b for b in out if b]
    if len(got) > 1:
        for key in ("phones_proctoring", "phones_rest", "fa", "proct_fa"):
            v = [b[key] for b in got]
            print(f"  spread of {key}: {min(v)} .. {max(v)} (mean {np.mean(v):.3f}, sd {np.std(v, ddof=1):.3f})")
    return out


def seeds(name: str, args: list[str]) -> None:
    """The same recipe with seeds 0, 1 and 2 (runs/verifier/NAME-s0..s2; a finished run is kept), then rule 3."""
    import subprocess

    runs = []
    for seed in (0, 1, 2):
        run = f"{name}-s{seed}"
        runs.append(run)
        if not (RUNS / run / "best.pt").is_file():
            subprocess.run([sys.executable, "-W", "ignore", __file__, "tune", run, f"seed={seed}", *args], check=True)
    rule3(runs, opts(args).get("det", "heldB"))


def average(out: str, names: list[str]) -> None:
    """The mean of tuned runs' weights (same recipe, other seeds) as run OUT."""
    import torch

    cks = [torch.load(RUNS / n / "best.pt", weights_only=False) for n in names]
    ck = dict(cks[0])
    ck["state"] = {k: (sum(c["state"][k].float() for c in cks) / len(cks)).to(v.dtype) if v.is_floating_point() else v
                   for k, v in cks[0]["state"].items()}
    ck["averaged"] = names
    (RUNS / out).mkdir(exist_ok=True)
    torch.save(ck, RUNS / out / "best.pt")
    print(f"{out}: mean of {names}")


def compare(names: list[str]) -> None:
    """Tuned runs side by side on validation, at both operating points: totals, phones by source, false
    alarms by kind."""
    rows, pool, part = rows_and_parts()
    v = Val(rows, pool, part)
    print("detector alone at 0.24:", v.line(v.base))
    for name in names:
        ver = np.load(RUNS / name / "val-logits.npy")
        for label, op in (("rule 1 (spend on phones)", v.best(ver)), ("rule 2 (detector's phones, fewest false alarms)", v.quiet(ver))):
            print(f"{name}, {label}: {v.line(op)}")
            print("   phones by source (pictures, detector, verifier):", {k: tuple(x) for k, x in sorted(v.by_source(ver, op).items())})
            k = v.kinds(ver, op)
            print("   false alarms by kind (pictures, detector, verifier):", {kk: tuple(k[kk]) for kk in sorted(k, key=lambda kk: -k[kk][0])[:14]})


def quiet() -> None:
    """A second operating point, on validation only: for each fusion, the highest threshold that still catches
    as many phones as the detector alone at 0.24 (validation and proctoring); the fusion with the fewest
    false alarms there. Writes config-recall.json (the name the coordinator asked for) from config.json."""
    rows, pool, part = rows_and_parts()
    v = Val(rows, pool, part)
    ver = np.load(RUNS / "val-logits-fp32.npy")
    need_v, need_p = v.base["val_phones"], v.base["proct_phones"]
    best = None
    for w in (0.5, 1, 2, 4):
        for floor in (0.02, 0.05):
            rs = fused(v.det, ver, w, floor)
            s, ps = picture_scores(v.pics, rs), picture_scores(v.proct, rs)
            ok = [t for t in THRESHOLDS if v.counts(s, ps, t)["val_phones"] >= need_v and v.counts(s, ps, t)["proct_phones"] >= need_p]
            c = {**v.counts(s, ps, float(max(ok))), "w": w, "floor": floor}
            print(f"w {w} floor {floor}: {v.line(c)}")
            if best is None or (c["val_fa"] + c["proct_fa"], -c["t"]) < (best["val_fa"] + best["proct_fa"], -best["t"]):
                best = c
    print("chosen:", v.line(best))
    rs = fused(v.det, ver, best["w"], best["floor"])
    s, ps = picture_scores(v.pics, rs), picture_scores(v.proct, rs)
    print("trade curve at the chosen fusion (T: val phones / val FA / proctval phones / proctval FA):")
    for t in (0.15, 0.185, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5, best["t"], 0.55, 0.6, 0.7, 0.8):
        c = v.counts(s, ps, t)
        print(f"  {t}: {c['val_phones']} / {c['val_fa']} / {c['proct_phones']} / {c['proct_fa']}")
    print("kinds (pictures, detector@0.24, verifier):", {k: tuple(x) for k, x in sorted(v.kinds(ver, best).items(), key=lambda kv: -kv[1][0])[:10]})
    config = json.loads((RUNS / "config.json").read_text())
    config.update(weight=best["w"], floor=best["floor"], threshold=best["t"])
    config["phone_class_threshold_note"] = config["phone_class_threshold_note"].replace("(0.02)", f"({best['floor']})").replace(
        "(0.185)", f"({best['t']})") + (" Second operating point: as many validation phones as the detector alone at 0.24, "
                                        "fewest false alarms.")
    (RUNS / "config-recall.json").write_text(json.dumps(config, indent=1), encoding="utf-8")


def main() -> int:
    cmd, args = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("", [])
    if cmd == "baseline":
        baseline()
    elif cmd == "feats":
        feats()
    elif cmd == "probe":
        probe(args)
    elif cmd == "tune":
        tune(args[0], args[1:])
    elif cmd == "export":
        export(args[0])
    elif cmd == "ship":
        ship(args[0], args[1])
    elif cmd == "sizes":
        sizes()
    elif cmd == "bench":
        bench(args)
    elif cmd == "path":
        path_cost(args)
    elif cmd == "frequency":
        frequency(float(args[0]))
    elif cmd == "final":
        final(*args[:2])
    elif cmd == "four-cands":
        four_cands(args[0], args[1])
    elif cmd == "pictures":
        picture_list(args[0], args[1])
    elif cmd == "labelfix-carry":
        labelfix_carry(args[0])
    elif cmd == "train-rows":
        train_rows_from(args[0], args[1], args[2])
    elif cmd == "four":
        four(args)
    elif cmd == "clean":
        clean()
    elif cmd == "rule3":
        o = opts([a for a in args if "=" in a])
        rule3([a for a in args if "=" not in a], o.get("det", "heldB"))
    elif cmd == "average":
        average(args[0], args[1:])
    elif cmd == "seeds":
        seeds(args[0], args[1:])
    elif cmd == "compare":
        compare(args)
    elif cmd == "quiet":
        quiet()
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
