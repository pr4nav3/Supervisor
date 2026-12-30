#!/usr/bin/env python3
"""Fine-tune the stock YOLO26s on data/yolo and export it to ONNX as the worker runs it.
Run in .venv-train after `dataset.py build`.

  python train.py NAME [key=value ...]   trains runs/NAME; e.g. freeze=16 distill_model=yolo26x.pt lr0=0.001 batch=8
                                         start=PATH starts from other weights than the stock yolo26s.pt
                                         pull=SHARE moves trained weights SHARE back to stock after each step
  python train.py resume NAME            carries on from runs/NAME/weights/last.pt
  python train.py blend NAME CKPT SHARE  stock weights plus SHARE of the way to runs/NAME/weights/CKPT.pt
  python train.py export NAME CKPT [OUT] runs/NAME/CKPT.onnx (or OUT), as the app runs it, with no path
                                         of this computer in its metadata

Gentle on purpose, so it learns the desk-webcam view without forgetting what it knew: by default
only the detection head learns, plain SGD at a fifth of the usual learning rate, no bias warm-up.
A checkpoint is kept every two rounds and none is picked here: Ultralytics would pick by all-class
accuracy on validation, and `evaluate.py select` picks by phones caught at a fixed false-alarm
rate. A blend (WiSE-FT, Wortsman et al. 2022) moves only part of the way from the stock weights to
the fine-tuned ones, which keeps more of what the stock model knew.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNS = HERE / "runs"


def export(pt: Path, dest: Path) -> None:
    import tempfile

    import onnx
    from ultralytics import YOLO

    # Ultralytics writes the export next to the checkpoint: work on a copy, so nothing in runs/ changes.
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / pt.name
        shutil.copy2(pt, copy)
        model = onnx.load(str(YOLO(str(copy)).export(format="onnx", imgsz=640, simplify=True, device="cpu")))
    no_paths(model)
    onnx.save(model, str(dest))
    print(f"{dest}  {dest.stat().st_size}  sha256={hashlib.sha256(dest.read_bytes()).hexdigest()}")


def no_paths(model) -> None:
    """Take out metadata that names a file on this computer: Ultralytics' "description" holds the full path
    of the training data's yaml, and an app file must not carry the user's folders."""
    import re

    absolute = re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/]|(^|[\s'\"(=])/(home|Users|tmp|mnt|root)/|\\Users\\", re.I)
    keep = [p for p in model.metadata_props if p.key != "description" and not absolute.search(p.value)]
    del model.metadata_props[:]
    model.metadata_props.extend(keep)


def keep_app_head_weight() -> None:
    """YOLO26 trains two heads: one-to-many (the app's ONNX uses it, with its own NMS) and one-to-one.
    Ultralytics moves the loss from the first to the second over a run (0.8 down to 0.1), which in a
    fine-tune sends most of the learning to the head the app never runs. Hold it at 0.8."""
    from ultralytics.utils.loss import E2ELoss

    E2ELoss.decay = lambda self, x: self.o2m_copy


def no_distillation_on_held_negatives() -> None:
    """The teacher itself takes a fair share of held pens and earbud cases for phones (23 % and 41 % on
    data/held at 0.15). On a held picture with no phone, the student learns from its labels alone: the
    feature distillation is switched off there, so the teacher's view of a pen as phone-like is not
    copied. The same for pictures the build marks "nodistil-" (desk phones the teacher cannot see, kept
    on their human labels). With mosaic on, a batch image is four pictures and only its first one's name is known, so
    run it with mosaic off (close_mosaic=epochs)."""
    import torch
    from ultralytics.nn.distill_model import DistillationModel

    loss, loss_sl2 = DistillationModel.loss, DistillationModel.loss_sl2

    def masked_loss(self, batch, preds=None):
        names = [Path(f).name for f in batch["im_file"]]
        has_phone = set(batch["batch_idx"][batch["cls"].view(-1) == 67].long().tolist())
        off = [n.startswith("nodistil-") or (n.startswith("held-") and i not in has_phone) for i, n in enumerate(names)]
        self._keep = torch.tensor([0.0 if o else 1.0 for o in off],
                                  device=batch["img"].device).view(-1, 1, 1)
        return loss(self, batch, preds)

    def masked_sl2(self, student_feat, teacher_feat, feat_idx, teacher_scores):
        keep = getattr(self, "_keep", None)
        if keep is not None and keep.shape[0] == student_feat.shape[0]:
            teacher_scores = tuple(s * keep for s in teacher_scores)
        return loss_sl2(self, student_feat, teacher_feat, feat_idx, teacher_scores)

    DistillationModel.loss, DistillationModel.loss_sl2 = masked_loss, masked_sl2


def pull_towards_stock(share: float) -> None:
    """After every optimiser step, move each trained weight `share` of the way back to the stock model's
    (L2-SP, Li et al. 2018, in its decoupled form). A blend after training (WiSE-FT) gave back the pen
    fix along with the forgetting, so this asks the run for a fix near the stock weights instead. At 0.0003
    and 0.002 a step it kept the pen fix but not COCO person accuracy, which a round of the held set costs
    whatever the weights' distance (README, "People holding things")."""
    import torch
    from ultralytics.utils.torch_utils import ModelEMA, unwrap_model

    stock = torch.load(HERE / "data" / "yolo26s.pt", weights_only=False)["model"].float().state_dict()
    update, pairs = ModelEMA.update, []

    def pulled_update(self, model):
        if not pairs:
            for name, p in unwrap_model(model).named_parameters():
                key = name.removeprefix("student_model.")
                if p.requires_grad and key in stock and stock[key].shape == p.shape:
                    pairs.append((p, stock[key].to(p.device)))
        with torch.no_grad():
            for p, anchor in pairs:
                p.lerp_(anchor.to(p.dtype), share)
        update(self, model)

    ModelEMA.update = pulled_update


def blend(name: str, ckpt: str, share: float) -> None:
    import torch

    stock = torch.load(HERE / "data" / "yolo26s.pt", weights_only=False)["model"].float().state_dict()
    saved = torch.load(RUNS / name / "weights" / f"{ckpt}.pt", weights_only=False)
    model = (saved.get("ema") or saved["model"]).float().cpu()  # mid-run checkpoints keep the weights under "ema", on the GPU
    tuned = model.state_dict()
    key = lambda k: k.removeprefix("student_model.")  # a distillation checkpoint wraps the student, and carries the teacher too
    model.load_state_dict({k: stock[key(k)] + share * (v - stock[key(k)]) if v.is_floating_point() and key(k) in stock else v
                           for k, v in tuned.items()})
    torch.save({**saved, "model": model.half(), "ema": None, "optimizer": None}, RUNS / name / "weights" / f"{ckpt}-blend-{share}.pt")


def main() -> int:
    args = sys.argv[1:]
    from ultralytics import YOLO, settings

    settings.update({"sync": False})
    os.chdir(HERE / "data")  # stock weights download here, not into the repo
    if len(args) == 4 and args[0] == "blend":
        blend(args[1], args[2], float(args[3]))
        return 0
    if len(args) in (3, 4) and args[0] == "export":
        export(RUNS / args[1] / "weights" / f"{args[2]}.pt", Path(args[3]) if len(args) == 4 else RUNS / args[1] / f"{args[2]}.onnx")
        return 0
    keep_app_head_weight()
    no_distillation_on_held_negatives()
    if len(args) == 2 and args[0] == "resume":
        YOLO(str(RUNS / args[1] / "weights" / "last.pt")).train(resume=True)
    elif args and "=" not in args[0] and all("=" in a for a in args[1:]):
        settings_ = dict(
            data=str(HERE / "data" / "yolo" / "data.yaml"),
            epochs=20,
            patience=0,  # no early stop on all-class accuracy; `evaluate.py select` picks the checkpoint
            save_period=2,
            imgsz=640,
            batch=16,
            freeze=23,  # 23 = everything but the detection head
            optimizer="SGD",  # "auto" would pick its own learning rate and ignore lr0
            lr0=0.002,
            lrf=0.1,
            warmup_epochs=1,
            warmup_bias_lr=0.0,  # the default 0.1 is for training from scratch; it knocks the stock head off
            workers=2,  # four ran this 16 GB laptop out of memory twice
            seed=42,
            project=str(RUNS),
            name=args[0],
            exist_ok=True,
        )
        for a in args[1:]:
            key, value = a.split("=", 1)
            settings_[key] = int(value) if value.isdigit() else float(value) if value.replace(".", "", 1).isdigit() else value
        if "pull" in settings_:
            pull_towards_stock(float(settings_.pop("pull")))
        YOLO(str(settings_.pop("start", "yolo26s.pt"))).train(**settings_)
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
