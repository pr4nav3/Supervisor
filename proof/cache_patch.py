"""Test only: writes /tmp/v/<variant>/ with webcam_worker as it is today and with each proposal in detectors.py.
kept: CoreML's prepared copy is kept and used again. own: both leftovers go in a folder that is emptied at the
next start. shared: kept in one folder for every model, the mistake to be seen."""
import os
if os.environ.get("GITHUB_ACTIONS") != "true": raise SystemExit("only on GitHub's machines")
import shutil, sys
from pathlib import Path
today = Path("webcam_worker/detectors.py").read_text(encoding="utf-8")
def r(s, a, b):
    assert s.count(a) == 1, a
    return s.replace(a, b)
CREATE = """        session = ort.InferenceSession(
            model, sess_options=opts, providers=[(name, options), "CPUExecutionProvider"]
        )
"""
KEPT = '''CACHE = Path.home() / "Library/Caches/supervisor-webcam-worker"


def coreml_session(file: str, model: bytes, start):
    """start(options) with a folder where CoreML keeps its prepared copy of the model. Without one
    every start prepares it afresh and leaves that copy on the disk."""
    import fcntl

    folder = CACHE / file
    # By content and version: onnxruntime doesn't see that a model has other weights.
    kept = folder / f"{hashlib.sha256(model).hexdigest()[:16]}-{ort.__version__}"
    done = kept / "done"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with open(folder / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for old in folder.iterdir():
                if old.is_dir() and not (old == kept and done.exists()):
                    shutil.rmtree(old)
            kept.mkdir(exist_ok=True)
            # Gone while the copy is written or read, so a copy that breaks the start is made again.
            done.unlink(missing_ok=True)
            session = start({"ModelCacheDirectory": str(kept)})
            done.touch()
            return session
    except Exception as exc:
        if sys.stderr:
            print(f"GPU mode starts without its prepared copy of {file}: {exc}", file=sys.stderr)
        return start({})


def create_session('''
imports = r(today, "import os\nimport sys\n", "import hashlib\nimport os\nimport shutil\nimport sys\n")
START = """    def start(more: dict) -> ort.InferenceSession:
        return ort.InferenceSession(
            model, sess_options=opts, providers=[(name, {**options, **more}), "CPUExecutionProvider"]
        )

    try:
        session = """
kept = r(r(r(imports, "def create_session(", KEPT), CREATE, """        session = coreml_session(Path(onnx_path).stem, model, start) if sys.platform == "darwin" else start({})
"""), "    try:\n        session = ", START)
shared = r(today, CREATE, '        options = {**options, "ModelCacheDirectory": "/tmp/shared"}; Path("/tmp/shared").mkdir(exist_ok=True)\n' + CREATE)
for name, text in {"today": today, "kept": kept, "shared": shared}.items():
    shutil.copytree("webcam_worker", f"/tmp/v/{name}", ignore=shutil.ignore_patterns("models", "train"))
    Path(f"/tmp/v/{name}/detectors.py").write_text(text, encoding="utf-8")
