"""Builds the 1.0 of its tag (5 November 2026), which had the old Elise. The Windows installer now on
the release was replaced on 18 November and has the new one; the Mac's is still from 8 November.

    python build_old.py OUT
"""
import json, os, pathlib, shutil, subprocess, sys

if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
    sys.exit("only on a GitHub-hosted machine")
ROOT = pathlib.Path(__file__).resolve().parents[2]
out, old = pathlib.Path(sys.argv[1]).resolve(), ROOT.parent / "v1.0"
out.mkdir(parents=True, exist_ok=True)


def run(*command, cwd=ROOT):
    print("+", *command, flush=True)
    subprocess.run([str(part) for part in command], check=True, cwd=cwd)


run("git", "fetch", "--depth", "1", "origin", "refs/tags/v1.0:refs/tags/v1.0")
run("git", "worktree", "add", "--detach", old, "v1.0")
shutil.copytree(pathlib.Path(os.environ["LOCALAPPDATA"], "Supervisor/webcam"), old / "build/webcam")
npm, npx = shutil.which("npm"), shutil.which("npx")
run(npm, "ci", cwd=old)
run(npx, "tauri", "build", "--bundles", "nsis", "--config", "src-tauri/tauri.bundle.conf.json",
    "--config", json.dumps({"bundle": {"createUpdaterArtifacts": False}}), cwd=old)
shutil.copy(old / "src-tauri/target/release/bundle/nsis/Supervisor_1.0.0_x64-setup.exe", out / "old-setup.exe")
