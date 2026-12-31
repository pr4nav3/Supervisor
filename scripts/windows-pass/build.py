"""TESTING BRANCH ONLY. Builds the real app under a test name, as a release is built, twice: 1.1.0
and 1.1.1, so that a first start after an update can be seen.   python build.py OUT"""
import json, os, pathlib, shutil, subprocess, sys

if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
    sys.exit("only on a GitHub-hosted machine")
ROOT = pathlib.Path(__file__).resolve().parents[2]
NAME = "Supervisor Pass Test"
out = pathlib.Path(sys.argv[1]).resolve()
out.mkdir(parents=True, exist_ok=True)


def run(*command):
    print("+", *command, flush=True)
    subprocess.run([str(part) for part in command], check=True, cwd=ROOT)


# The one change to the code: the hook that reads the page works in a release build too.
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
(ROOT / "build/webcam").mkdir(parents=True, exist_ok=True)
(ROOT / "build/webcam/version.txt").write_text("no camera worker in this test")
test = {"productName": NAME, "identifier": "app.supervisor.passtest",
        "plugins": {"updater": {"endpoints": ["http://127.0.0.1:9/latest.json"], "dangerousInsecureTransportProtocol": True}},
        "bundle": {"createUpdaterArtifacts": False}}
for version in ("1.1.0", "1.1.1"):
    run(sys.executable, "scripts/bump_version.py", version)
    run(shutil.which("npx"), "tauri", "build", "--bundles", "nsis", "--config", "src-tauri/tauri.bundle.conf.json", "--config", json.dumps(test))
    shutil.copy(ROOT / f"src-tauri/target/release/bundle/nsis/{NAME}_{version}_x64-setup.exe", out / f"setup-{version}.exe")
