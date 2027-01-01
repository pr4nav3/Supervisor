"""Take the personal path out of the installed detector, and prove that nothing else changed.

  python clean_model.py clean ORIGINAL CLEANED TRAIN_FOLDER     with the onnx package; never overwrites
  python clean_model.py outputs ORIGINAL CLEANED WORKER LIST DATA   with onnxruntime: the raw answers on every picture
"""

import hashlib
import os
import re
import sys
from pathlib import Path


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def clean(original, cleaned, train):
    sys.path.insert(0, train)
    import onnx
    from train import no_paths  # the same that cleans every newer export

    if Path(cleaned).exists():
        sys.exit(f"{cleaned} is there already")
    model = onnx.load(original)
    before = {p.key: p.value for p in model.metadata_props}
    no_paths(model)
    onnx.save(model, cleaned)
    saved, first = onnx.load(cleaned), onnx.load(original)
    after = {p.key: p.value for p in saved.metadata_props}
    print("original", sha256(original), Path(original).stat().st_size)
    print("cleaned ", sha256(cleaned), Path(cleaned).stat().st_size)
    print("taken out:", sorted(before.keys() - after.keys()))
    print("metadata_props still holds:", {k: v[:120] for k, v in after.items()})
    paths = re.findall(rb"(?i)(?<![a-z])[a-z]:[\\/][^\n]{0,60}|[\\/]users[\\/][^\n]{0,60}", b"\n".join(re.findall(rb"[\x20-\x7e]{8,}", Path(cleaned).read_bytes())[-200:]))
    user = os.environ.get("USERNAME") or os.environ.get("USER")
    named = bool(user) and user.lower().encode() in Path(cleaned).read_bytes().lower()
    print("paths left in its text:", paths, "; the account's name anywhere in the file:", named)
    del saved.metadata_props[:], first.metadata_props[:]
    same = saved.SerializeToString(deterministic=True) == first.SerializeToString(deterministic=True)
    print("everything but the metadata is the same, byte for byte:", same)
    kept = all(before[k] == v for k, v in after.items())
    return 0 if same and kept and not named and not paths and before.keys() - after.keys() == {"description"} else 1


def outputs(original, cleaned, worker, listed, data):
    sys.path.insert(0, worker)
    import cv2
    import numpy as np
    from detectors import INPUT_SIZE, create_session, letterbox  # usage reports off comes with it

    cv2.setNumThreads(2)
    a, b = (create_session(Path(path), "cpu", 2) for path in (original, cleaned))
    names = Path(listed).read_text(encoding="utf-8").splitlines()
    different = []
    for name in names:
        picture = cv2.imdecode(np.fromfile(str(Path(data, name)), np.uint8), cv2.IMREAD_COLOR)
        rgb = letterbox(picture, INPUT_SIZE)[0][:, :, ::-1].astype(np.float32) / 255.0
        fed = {a.get_inputs()[0].name: np.ascontiguousarray(rgb.transpose(2, 0, 1)[None])}
        x, y = (session.run(None, fed) for session in (a, b))
        if [(v.shape, v.tobytes()) for v in x] != [(v.shape, v.tobytes()) for v in y]:
            different.append(name)
    print(f"raw outputs on {len(names)} pictures: {len(different)} differ", different[:10])
    return 1 if different or not names else 0


sys.exit({"clean": clean, "outputs": outputs}[sys.argv[1]](*sys.argv[2:]))
