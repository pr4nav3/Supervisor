"""What both halves of the test need: a log with checks, pictures, the stored data, the app's files."""
import hashlib, json, os, pathlib, shutil, sqlite3, subprocess, sys, time

if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
    sys.exit("only on a GitHub-hosted machine: this installs and uses the app under its real name")
WINDOWS = sys.platform == "win32"
HERE = pathlib.Path(__file__).resolve().parent
HOME = pathlib.Path.home()
if WINDOWS:
    LOCAL, ROAMING = pathlib.Path(os.environ["LOCALAPPDATA"]), pathlib.Path(os.environ["APPDATA"])
    INSTALLED = LOCAL / "Supervisor"
    DATA = [ROAMING / "app.supervisor.desktop", LOCAL / "app.supervisor.desktop"]
else:
    INSTALLED = pathlib.Path("/Applications/Supervisor.app")
    DATA = [HOME / "Library/Application Support/app.supervisor.desktop"]
OUT = pathlib.Path(sys.argv[1]).resolve()
OUT.mkdir(parents=True, exist_ok=True)
BEGAN, results, shots = time.time(), [], [0]


def log(*words):
    line = f"{time.strftime('%H:%M:%S')}  " + " ".join(str(word) for word in words)
    print(line, flush=True)
    with open(OUT / "log.txt", "a", encoding="utf-8") as file:
        file.write(line + "\n")


def check(name, good, detail=""):
    results.append({"check": name, "passed": bool(good), "detail": str(detail)})
    log("PASS" if good else "FAIL", name, "|", detail)


def finish(name):
    (OUT / f"results-{name}.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    failed = [result for result in results if not result["passed"]]
    log(len(results) - len(failed), "of", len(results), "passed")
    sys.exit(1 if failed else 0)


def run(*command, timeout=120, **options):
    return subprocess.run([str(part) for part in command], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, **options)


def powershell(script, **options):
    return run("powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script, **options)


def picture(name):
    shots[0] += 1
    path = OUT / f"{sys.argv[0].rsplit('_', 1)[-1][:-3]}-{shots[0]:02d}-{name}.png"
    if WINDOWS:
        powershell("Add-Type -A System.Windows.Forms,System.Drawing; $b=[Windows.Forms.SystemInformation]::VirtualScreen;"
                   "$i=New-Object Drawing.Bitmap $b.Width,$b.Height; [Drawing.Graphics]::FromImage($i).CopyFromScreen(0,0,0,0,$i.Size);"
                   f"$i.Save('{path}')")
    else:
        run("screencapture", "-x", path)


def wait(what, ready, seconds, every=0.5):
    until = time.time() + seconds
    while time.time() < until:
        value = ready()
        if value:
            return value
        time.sleep(every)
    raise RuntimeError(f"waited {seconds} s for {what}")


def running():
    """{pid: path} of everything that runs from the installed app's folder."""
    if WINDOWS:
        rows = powershell("Get-CimInstance Win32_Process | ? { $_.ExecutablePath } | % { \"$($_.ProcessId)`t$($_.ExecutablePath)\" }").stdout
        pairs = [row.split("\t") for row in rows.splitlines()]
    else:
        pairs = [row.split(None, 1) for row in run("ps", "-axo", "pid=,comm=").stdout.splitlines()]
    return {int(pid): path for pid, path in pairs if path.lower().startswith(str(INSTALLED).lower() + os.sep)}


def files(folder):
    folder = pathlib.Path(folder)
    return sorted(str(path.relative_to(folder)).replace("\\", "/") for path in folder.rglob("*") if path.is_file() or path.is_symlink())


def database():
    return next(folder / "sessions.db" for folder in DATA if (folder / "sessions.db").exists())


def stored(name):
    """A copy of the database made the safe way, and what is in it."""
    copy = OUT / f"{name}.db"
    copy.unlink(missing_ok=True)
    source, target = sqlite3.connect(f"file:{database().as_posix()}?mode=ro", uri=True), sqlite3.connect(copy)
    source.backup(target)
    source.close()
    target.row_factory = sqlite3.Row
    read = lambda sql: [dict(row) for row in target.execute(sql)]
    found = {"version": target.execute("PRAGMA user_version").fetchone()[0], "sessions": read("SELECT * FROM session ORDER BY id"),
             "spans": read("SELECT * FROM span ORDER BY id"), "events": read("SELECT * FROM event ORDER BY id"),
             "rules": read("SELECT target, value, classification, source FROM rule ORDER BY id"),
             "settings": {row["key"]: row["value"] for row in read("SELECT * FROM setting")},
             "site_names": {row["key"]: row["name"] for row in read("SELECT * FROM site_name")},
             "app_names": {row["key"]: row["name"] for row in read("SELECT * FROM app_name")}}
    target.close()
    (OUT / f"{name}.json").write_text(json.dumps(found, indent=1, ensure_ascii=False), encoding="utf-8")
    return found


def voices():
    """{file: hash} of every voice's files, the engine left out (none is installed)."""
    out = {}
    for folder in DATA:
        for path in sorted((folder / "voice/profiles").rglob("*")):
            if path.is_file():
                out[str(path.relative_to(folder)).replace("\\", "/")] = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    return out


def listed():
    """Where the system lists the app: [name, version, place]."""
    if WINDOWS:
        rows = powershell("foreach ($k in 'HKCU:','HKLM:','HKLM:\\SOFTWARE\\WOW6432Node') { $p = if ($k -like '*WOW*') { \"$k\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*\" } else { \"$k\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*\" };"
                          "Get-ItemProperty $p -ErrorAction SilentlyContinue | ? { $_.DisplayName -like '*Supervisor*' } | % { \"$($_.DisplayName)`t$($_.DisplayVersion)`t$($_.InstallLocation)`t$($_.PSChildName)\" } }").stdout
        return [row.split("\t") for row in rows.splitlines() if row]
    apps = run("bash", "-c", "find /Applications ~/Applications -maxdepth 2 -iname '*supervisor*' 2>/dev/null").stdout.splitlines()
    return [[path, run("defaults", "read", path + "/Contents/Info", "CFBundleShortVersionString").stdout.strip(), ""] for path in apps]


def shortcuts():
    if not WINDOWS:
        return []
    places = [ROAMING / "Microsoft/Windows/Start Menu", pathlib.Path(os.environ["PROGRAMDATA"]) / "Microsoft/Windows/Start Menu",
              HOME / "Desktop", pathlib.Path(os.environ["PUBLIC"]) / "Desktop"]
    return [str(path) for place in places if place.exists() for path in place.rglob("*upervisor*.lnk")]
