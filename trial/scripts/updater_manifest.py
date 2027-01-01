"""Add one platform's update to latest.json, the file the app's updater reads.

    python scripts/updater_manifest.py windows-x86_64 build/release/Supervisor-windows-x64-setup.exe
    python scripts/updater_manifest.py darwin-aarch64 build/release/Supervisor-macos-aarch64.app.tar.gz

Run it on the file under its release name (Supervisor-windows-x64-setup.exe), with the .sig the
build wrote copied beside it under the same name. The version is tauri.conf.json's. The app reads
latest.json from the release GitHub marks Latest (releases/latest/download/latest.json), but the
installer address written here is the versioned one (releases/download/v<version>/...), so a copy
that read latest.json before the next release never downloads the next release's bytes with this
one's signature. The release must therefore be tagged v<version>, e.g. v1.0.1 (--tag overrides).
Windows and Mac are built on different machines: download the release's latest.json into the same
folder first, so the second platform joins the first; --join stops unless that file already holds
another platform for this version. On Windows the installer's own version (its file properties)
must match, or the script stops; so must the version inside the .sig, which the app checks against
latest.json's, and the .sig's key must be the one tauri.conf.json's updater trusts.
"""
import argparse
import base64
import json
import pathlib
import platform
import subprocess
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
REPO = "pr4nav3/Supervisor"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("platform", choices=["windows-x86_64", "darwin-aarch64"])
    parser.add_argument("installer", type=pathlib.Path)
    parser.add_argument("--tag", help="the release's git tag; default: v<version> from tauri.conf.json")
    parser.add_argument("--base-url", help="where the installer is served; default: that tag's GitHub release")
    parser.add_argument("--join", action="store_true", help="stop unless latest.json already lists another platform for this version")
    args = parser.parse_args()
    try:
        return run(args)
    except (OSError, ValueError, subprocess.CalledProcessError, KeyError, IndexError) as e:
        raise SystemExit(f"error: {e}")


def run(args: argparse.Namespace) -> int:
    config = json.loads((ROOT / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    version = config["version"]
    if args.platform == "windows-x86_64":
        if platform.system() == "Windows":
            command = f"(Get-Item '{args.installer.resolve()}').VersionInfo.ProductVersion"
            built = subprocess.run(["powershell", "-NoProfile", "-Command", command], capture_output=True, text=True, check=True).stdout.strip()
            if built != version:
                raise SystemExit(f"{args.installer} is version {built}; tauri.conf.json says {version}. Wrong build?")
        else:
            print("note: not on Windows, so the installer's version was not checked against tauri.conf.json")
    tag = args.tag or f"v{version}"
    base = args.base_url or f"https://github.com/{REPO}/releases/download/{tag}"
    manifest_path = args.installer.parent / "latest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    if manifest.get("version") != version:
        if manifest:
            print(f"note: latest.json was {manifest.get('version')}; starting over")
        manifest = {"version": version, "pub_date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "platforms": {}}
    if args.join and not set(manifest["platforms"]) - {args.platform}:
        others = ", ".join(sorted({"windows-x86_64", "darwin-aarch64"} - {args.platform}))
        raise SystemExit(f"{manifest_path} has no {others} entry for version {version}. Publish that platform first and download the release's latest.json here.")
    signature = pathlib.Path(f"{args.installer}.sig").read_text(encoding="utf-8").strip()
    # A minisign signature and public key, base64 inside base64: the second line holds two
    # algorithm bytes, then the 8-byte key id. The trusted comment (third line) carries the version.
    sig_lines = base64.b64decode(signature).decode("utf-8").splitlines()
    key_lines = base64.b64decode(config["plugins"]["updater"]["pubkey"]).decode("utf-8").splitlines()
    if base64.b64decode(sig_lines[1])[2:10] != base64.b64decode(key_lines[1])[2:10]:
        raise SystemExit(f"{args.installer}.sig was made with a different key than the updater's pubkey in tauri.conf.json; every copy would refuse it.")
    # The app refuses a signature that does not name the version it was made for
    # (requireSignedVersion), which the Tauri CLI records from 2.12 on.
    if f"version:{version}" not in sig_lines[2].split("\t"):
        raise SystemExit(f"{args.installer}.sig does not say it signs version {version}. Signed with an old Tauri CLI, or the wrong build?")
    manifest["platforms"][args.platform] = {
        "signature": signature,
        "url": f"{base}/{args.installer.name}",
    }
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"{manifest_path}: {version}, {', '.join(sorted(manifest['platforms']))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
