"""Builds 1.0.0 and 1.0.1 of a test copy the way a release is built, for drive.py.

    python scripts/update-test/build.py nsis|app OUT

Same build command, bundle config, updater settings and latest.json script as a release. What
differs: the name and identifier, a signing key made here, a feed on this machine, and a text file
where the camera worker goes (its models are not in git). It edits the checkout, so it runs only
on a GitHub-hosted machine. OUT gets old/ (what is installed first) and feed/ (what is served).
"""
import json, os, pathlib, shutil, subprocess, sys

if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
    sys.exit("only on a GitHub-hosted machine")
ROOT = pathlib.Path(__file__).resolve().parents[2]
NAME = "Supervisor Updater Test"
FEED = "http://127.0.0.1:8779"
bundle, out = sys.argv[1], pathlib.Path(sys.argv[2]).resolve()
npx = shutil.which("npx")


def run(*command, **options):
    print("+", *command, flush=True)
    subprocess.run([str(part) for part in command], check=True, cwd=ROOT, **options)


(out / "old").mkdir(parents=True)
(out / "feed").mkdir()
# The key pair: made now, never printed, gone with this machine.
key = pathlib.Path(os.environ["RUNNER_TEMP"]) / "throwaway.key"
run(npx, "tauri", "signer", "generate", "-w", key, "-p", "throwaway", "--ci", stdout=subprocess.DEVNULL)
signing = {**os.environ, "TAURI_SIGNING_PRIVATE_KEY": str(key), "TAURI_SIGNING_PRIVATE_KEY_PASSWORD": "throwaway"}

path = ROOT / "src-tauri/tauri.conf.json"
config = json.loads(path.read_text(encoding="utf-8"))
config |= {"productName": NAME, "identifier": "app.supervisor.updatertest"}
config["plugins"]["updater"] |= {
    "pubkey": pathlib.Path(f"{key}.pub").read_text(encoding="utf-8").strip(),
    "endpoints": [f"{FEED}/latest.json"],
    "dangerousInsecureTransportProtocol": True,  # the feed is http, on this machine
}
path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

if bundle == "app":
    # A Mac's webview has no debugging port, so drive.py steers the app through the hook debug
    # builds have. Only that hook changes; the updater refuses to run in a debug build.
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
built = ROOT / "src-tauri/target/release/bundle"
for version in ("1.0.0", "1.0.1"):
    run(sys.executable, "scripts/bump_version.py", version)
    (ROOT / "build/webcam/version.txt").write_text(version)
    run(npx, "tauri", "build", "--bundles", bundle, "--config", "src-tauri/tauri.bundle.conf.json", env=signing)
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
