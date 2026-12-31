"""Builds today's version under its real name, as build/release would hold it, to install over the
published one.

    python build_new.py OUT

What differs from a release: the number (1.1.0), so that the versions can be told apart; the page can
be steered in a release build; no update file is made, so no signing key is needed; on a Mac the
signature is ad hoc. The camera worker's files are the published build's own, less its old model,
which today's builds no longer hold. Lists every file it installs in new-files.json.
"""
import hashlib, json, os, pathlib, shutil, subprocess, sys

if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
    sys.exit("only on a GitHub-hosted machine")
WINDOWS = sys.platform == "win32"
ROOT = pathlib.Path(__file__).resolve().parents[2]
out = pathlib.Path(sys.argv[1]).resolve()
out.mkdir(parents=True, exist_ok=True)


def run(*command):
    print("+", *command, flush=True)
    subprocess.run([str(part) for part in command], check=True, cwd=ROOT)


source = ROOT / "src-tauri/src/lib.rs"
text = source.read_text(encoding="utf-8")
for old, new in [
    ("#[cfg(debug_assertions)]\nfn start_automation", "fn start_automation"),
    ("#[cfg(debug_assertions)]\n            start_automation(", "start_automation("),
    ("        .filter(|_| cfg!(debug_assertions))\n", ""),
]:
    if text.count(old) != 1:
        sys.exit(f"lib.rs has changed; not found once: {old!r}")
    text = text.replace(old, new)
source.write_text(text, encoding="utf-8")

resources = pathlib.Path(os.environ["LOCALAPPDATA"], "Supervisor") if WINDOWS else pathlib.Path("/Applications/Supervisor.app/Contents/Resources")
webcam = ROOT / "build/webcam"
shutil.copytree(resources / "webcam", webcam, symlinks=True, ignore=shutil.ignore_patterns("yolo26s.onnx"))
run(sys.executable, "scripts/bump_version.py", "1.1.0")
run(shutil.which("npx"), "tauri", "build", "--bundles", "nsis" if WINDOWS else "app", "--config", "src-tauri/tauri.bundle.conf.json",
    "--config", json.dumps({"bundle": {"createUpdaterArtifacts": False}}))
bundle = ROOT / "src-tauri/target/release/bundle"
if WINDOWS:
    made = out / "Supervisor-windows-x64-setup.exe"
    shutil.copy(bundle / "nsis/Supervisor_1.1.0_x64-setup.exe", made)
else:
    made = out / "Supervisor-macos-aarch64.zip"
    run("ditto", "-c", "-k", "--keepParent", bundle / "macos/Supervisor.app", made)
digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
(out / f"{made.name}.sha256").write_text(f"{digest(made)}  {made.name}\n")
files = {}
for folder, name in [(webcam, "webcam"), (ROOT / "src-tauri/voices", "voices")]:
    files |= {f"{name}/{path.relative_to(folder).as_posix()}": digest(path) for path in folder.rglob("*") if path.is_file()}
files |= {"THIRD_PARTY.md": digest(ROOT / "THIRD_PARTY.md"), "webcam/LICENSE": digest(ROOT / "webcam_worker/LICENSE")}
(out / "new-files.json").write_text(json.dumps(files, indent=1))
