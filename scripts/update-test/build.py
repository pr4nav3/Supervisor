"""Builds 1.0.0 and 1.0.1 of a test copy the way a release is built, for drive.py.

    python scripts/update-test/build.py nsis|app OUT

Same build command, bundle config, updater settings and latest.json script as a release. What
differs: the name and identifier, a signing key made here, a feed on this machine, and a text file
where the camera worker goes (its models are not in git). It edits the checkout, so it runs only
on a GitHub-hosted machine. OUT gets old/ (what is installed first) and feed/ (what is served).
With OLD set to a commit, 1.0.0 is built from that commit: the published app's own updater.
"""
import json, os, pathlib, shutil, subprocess, sys

if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
    sys.exit("only on a GitHub-hosted machine")
ROOT = pathlib.Path(__file__).resolve().parents[2]
NAME = "Supervisor Updater Test"
FEED = "http://127.0.0.1:8779"
OLD = os.environ.get("OLD")
bundle, out = sys.argv[1], pathlib.Path(sys.argv[2]).resolve()
npx = shutil.which("npx")
built = ROOT / "src-tauri/target/release/bundle"


def run(*command, cwd=ROOT, **options):
    print("+", *command, flush=True)
    subprocess.run([str(part) for part in command], check=True, cwd=cwd, **options)


(out / "old").mkdir(parents=True)
(out / "feed").mkdir()
# The key pair: made now, never printed, gone with this machine.
key = pathlib.Path(os.environ["RUNNER_TEMP"]) / "throwaway.key"
run(npx, "tauri", "signer", "generate", "-f", "-w", key, "-p", "throwaway", "--ci", stdout=subprocess.DEVNULL)
signing = {**os.environ, "TAURI_SIGNING_PRIVATE_KEY": str(key), "TAURI_SIGNING_PRIVATE_KEY_PASSWORD": "throwaway",
           "CARGO_TARGET_DIR": str(ROOT / "src-tauri/target")}


def prepare(root):
    """The test copy's name, key and feed, and the hook that lets drive.py steer it."""
    path = root / "src-tauri/tauri.conf.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    config |= {"productName": NAME, "identifier": "app.supervisor.updatertest"}
    config["plugins"]["updater"] |= {
        "pubkey": pathlib.Path(f"{key}.pub").read_text(encoding="utf-8").strip(),
        "endpoints": [f"{FEED}/latest.json"],
        "dangerousInsecureTransportProtocol": True,  # the feed is http, on this machine
    }
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    # drive.py steers the app through the hook debug builds have: a Mac's webview has no debugging
    # port, and WebView2 ignored one on the runner. Only that hook changes; the updater refuses to
    # run in a debug build.
    source = root / "src-tauri/src/lib.rs"
    text = source.read_text(encoding="utf-8")
    answer = ("fn automation_result(text: String) -> Result<(), String> {\n    if !cfg!(debug_assertions) {",
              "fn automation_result(text: String) -> Result<(), String> {\n    if false {") if root != ROOT else ("        .filter(|_| cfg!(debug_assertions))\n", "")
    for old, new in [
        ("#[cfg(debug_assertions)]\nfn start_automation", "fn start_automation"),
        ("#[cfg(debug_assertions)]\n            start_automation(", "start_automation("),
        answer,
    ]:
        if text.count(old) != 1:
            sys.exit(f"lib.rs has changed; not found once: {old!r}")
        text = text.replace(old, new)
    source.write_text(text, encoding="utf-8")
    (root / "build/webcam").mkdir(parents=True, exist_ok=True)


prepare(ROOT)
for version in ("1.0.0", "1.0.1"):
    root = ROOT
    if OLD and version == "1.0.0":
        root = pathlib.Path(os.environ["RUNNER_TEMP"]) / "published"
        run("git", "fetch", "-q", "--depth", "1", "origin", OLD)
        run("git", "worktree", "add", "-q", "--detach", root, OLD)
        run(shutil.which("npm"), "ci", cwd=root)
        prepare(root)  # its number is 1.0.0 already
    else:
        run(sys.executable, "scripts/bump_version.py", version)
    if os.environ.get("FRONT") and version == "1.0.1":
        # A trial in this copy alone: does the new version come to the front if it asks to?
        source = ROOT / "src-tauri/src/lib.rs"
        text = source.read_text(encoding="utf-8")
        old = "        let _ = window.show();\n        after_first_show(window);\n"
        assert text.count(old) == 1
        ask = "raise_main_window(window.app_handle())" if os.environ["FRONT"] == "raise" else "let _ = window.set_focus()"
        source.write_text(text.replace(old, "        let _ = window.show();\n        after_first_show(window.clone());\n        " + ask + ";\n"), encoding="utf-8")
    (root / "build/webcam/version.txt").write_text(version)
    run(npx, "tauri", "build", "--bundles", bundle, "--config", "src-tauri/tauri.bundle.conf.json", cwd=root, env=signing)
    if bundle == "nsis":
        made = built / f"nsis/{NAME}_{version}_x64-setup.exe"
        update, served, platform = made, "Supervisor-windows-x64-setup.exe", "windows-x86_64"
    else:
        made = built / f"macos/{NAME}.app"
        update, served, platform = built / f"macos/{NAME}.app.tar.gz", "Supervisor-macos-aarch64.app.tar.gz", "darwin-aarch64"
    if version == "1.0.0":
        if bundle == "nsis":
            shutil.copy(made, out / "old")
        else:
            run("ditto", made, out / "old" / made.name)
    else:
        shutil.copy(update, out / "feed" / served)
        shutil.copy(f"{update}.sig", out / "feed" / f"{served}.sig")
        run(sys.executable, "scripts/updater_manifest.py", "--base-url", FEED, platform, out / "feed" / served)
