"""Test only: a proposal for webcam_worker/detectors.py, applied on the throwaway machine."""
from pathlib import Path
p = Path("webcam_worker/detectors.py"); s = p.read_text(encoding="utf-8")
def r(a, b):
    global s
    assert s.count(a) == 1, a
    s = s.replace(a, b)
r("import os\nimport sys\n", "import hashlib\nimport os\nimport sys\n")
r("    # DirectML cannot use memory patterns", """    if name == "CoreMLExecutionProvider":
        # Otherwise each start prepares the model afresh and leaves that copy on the disk. A folder
        # for each model by its content: CoreML's own key doesn't see other weights.
        prepared = Path.home() / "Library/Caches/supervisor-webcam-worker/prepared" / hashlib.sha256(model).hexdigest()[:16]
        prepared.mkdir(parents=True, exist_ok=True)
        options = {**options, "ModelCacheDirectory": str(prepared)}
    # DirectML cannot use memory patterns""")
p.write_text(s, encoding="utf-8")
