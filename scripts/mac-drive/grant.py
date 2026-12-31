"""Gives one signed app a permission on a throwaway GitHub-hosted Mac, by writing the row the
system would write after a person says yes.

    python3 grant.py Supervisor.app Accessibility
    python3 grant.py check          only says whether this is such a Mac

For the disposable runner only. It refuses to run anywhere else: a person's Mac has its
permissions set by that person, in System Settings.
"""

import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path

SYSTEM_DB = "/Library/Application Support/com.apple.TCC/TCC.db"
USER_DB = str(Path.home() / "Library/Application Support/com.apple.TCC/TCC.db")
# Which of the two lists macOS reads for each permission.
DATABASE = {
    "Accessibility": SYSTEM_DB,
    "ScreenCapture": SYSTEM_DB,
    "Camera": USER_DB,
    "Microphone": USER_DB,
}


def run(*command, **options):
    return subprocess.run(command, check=True, capture_output=True, text=True, **options).stdout


def refuse_unless_disposable():
    """Every one of these must hold. The virtual machine and the disabled system protection are
    read from the machine, so setting environment variables on a real Mac is not enough."""
    reasons = []
    if sys.platform != "darwin":
        reasons.append("not macOS")
    else:
        if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
            reasons.append("not a GitHub-hosted runner")
        if Path.home() != Path("/Users/runner"):
            reasons.append("not the runner's account")
        if run("sysctl", "-n", "kern.hv_vmm_present").strip() != "1":
            reasons.append("not a virtual machine")
        if "disabled" not in run("csrutil", "status"):
            reasons.append("System Integrity Protection is on")
    if reasons:
        sys.exit("grant.py only runs on a disposable GitHub-hosted Mac: " + ", ".join(reasons))


def requirement(app):
    """The app's own code requirement, as the bytes macOS stores beside the permission."""
    shown = subprocess.run(["codesign", "-d", "-r-", app], check=True, capture_output=True, text=True)
    text = next(line.split("=>", 1)[1].strip() for line in shown.stdout.splitlines() if "designated =>" in line)
    out = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "requirement.bin"
    run("csreq", "-r-", "-b", str(out), input=text)
    return text, out.read_bytes()


def identifier(app):
    with open(Path(app) / "Contents/Info.plist", "rb") as file:
        return plistlib.load(file)["CFBundleIdentifier"]


def change(permission, sql):
    refuse_unless_disposable()
    run("sudo", "sqlite3", "-cmd", ".timeout 10000", DATABASE[permission], sql)
    # The daemons keep answers in memory; both start again by themselves.
    subprocess.run(["sudo", "killall", "tccd"], check=False)
    time.sleep(2)


def revoke(app, permission):
    """Takes away what `grant` gave, as the minus button in System Settings does."""
    change(permission, f"DELETE FROM access WHERE service = 'kTCCService{permission}' AND client = '{identifier(app)}';")


def grant(app, permission):
    bundle = identifier(app)
    text, blob = requirement(app)
    row = {
        "service": "kTCCService" + permission,
        "client": bundle,
        "client_type": 0,
        "auth_value": 2,
        "auth_reason": 4,
        "auth_version": 1,
        "csreq": blob,
        "indirect_object_identifier": "UNUSED",
        "flags": 0,
        "last_modified": int(time.time()),
    }
    names = ", ".join(row)
    values = ", ".join("X'%s'" % v.hex() if isinstance(v, bytes) else repr(v) for v in row.values())
    change(permission, f"INSERT OR REPLACE INTO access ({names}) VALUES ({values});")
    print(f"{permission} given to {bundle}, for code matching: {text}")


if __name__ == "__main__":
    refuse_unless_disposable()
    if sys.argv[1:] == ["check"]:
        sys.exit(0)
    if len(sys.argv) != 3 or sys.argv[2] not in DATABASE:
        sys.exit(__doc__)
    grant(sys.argv[1], sys.argv[2])
