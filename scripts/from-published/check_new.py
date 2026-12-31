"""Installs today's build over the published one with a copy of the install script, and looks.

    python check_new.py OUT BUILT
"""
import http.server, re, socketserver, threading
from common import *

BUILT = pathlib.Path(sys.argv[2]).resolve()
PORT = 8779
HOOK = OUT / "hook"
HOOK.mkdir(exist_ok=True)


class Files(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *arguments):
        super().__init__(*arguments, directory=str(BUILT))

    def log_message(self, form, *words):
        log("asked for", words[0])


# Not HTTPServer: that looks its own name up, which raises a dialog on a Mac.
server = socketserver.ThreadingTCPServer(("127.0.0.1", PORT), Files)
threading.Thread(target=server.serve_forever, daemon=True).start()


def js(body, timeout=20):
    (HOOK / "result.json").unlink(missing_ok=True)
    (HOOK / "part").write_text("const wait = (ms) => new Promise((done) => setTimeout(done, ms)); const flat = (e) => e?.innerText.replace(/\\s+/g, ' ').trim() ?? null;\n" + body + "\n", encoding="utf-8")
    (HOOK / "part").replace(HOOK / "cmd.js")
    until = time.time() + timeout
    while time.time() < until:
        try:
            answer = json.loads((HOOK / "result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            time.sleep(0.1)
            continue
        if "error" in answer:
            raise RuntimeError(answer["error"])
        return answer.get("ok")
    raise RuntimeError("the page did not answer")


def answers():
    try:
        return js("return document.readyState === 'complete' && !!document.querySelector('nav')", 5)
    except RuntimeError:
        return False


def install_script():
    """The repo's own script with the few changes it needs to fetch from here."""
    name = "install-win.ps1" if WINDOWS else "install-mac.sh"
    text = (HERE.parent / name).read_text(encoding="utf-8")
    if WINDOWS:
        changes = [('$base = "https://github.com/pr4nav3/Supervisor/releases/latest/download"', f'$base = "http://127.0.0.1:{PORT}"', 1),
                   ('--proto "=https"', '--proto "=http"', 2)]
    else:
        # The address needs no change (SUPERVISOR_INSTALL_BASE); this machine has no Supervisor certificate.
        changes = [(re.search(r"(?m)^\s*REQUIREMENT=.*$", text)[0], "REQUIREMENT='identifier \"app.supervisor.desktop\"'", 1)]
    for old, new, times in changes:
        assert text.count(old) == times, old
        text = text.replace(old, new)
        log("install script, changed:", old, "->", new)
    path = OUT / f"copy-of-{name}"
    path.write_text(text, encoding="utf-8")
    return path


def version():
    if WINDOWS:
        return powershell(f"(Get-Item '{INSTALLED}\\supervisor.exe').VersionInfo.ProductVersion").stdout.strip()
    return run("defaults", "read", INSTALLED / "Contents/Info", "CFBundleShortVersionString").stdout.strip()


try:
    before, heard = stored("before"), voices()
    old = running()
    log("before:", version(), old, listed(), "voice files:", len(heard), {key.split("/voice/")[0] for key in heard} and [str(f) for f in DATA if (f / "voice").exists()])
    check("the published app still runs, its session too", old and not before["sessions"][-1]["ended_at"], before["sessions"][-1]["goal"])
    environment = {**os.environ, "SUPERVISOR_AUTOMATION": str(HOOK), "SUPERVISOR_INSTALL_BASE": f"http://127.0.0.1:{PORT}"}
    script = install_script()
    if not WINDOWS:
        run("launchctl", "setenv", "SUPERVISOR_AUTOMATION", HOOK)  # `open` passes nothing of ours on
    picture("before")
    began = time.time()
    done = run(*(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script] if WINDOWS else ["sh", script]), env=environment, timeout=300)
    log(f"the install script took {time.time() - began:.0f} s\n", done.stdout[-700:], done.stderr[-500:])
    check("the install script finishes", done.returncode == 0, done.returncode)
    if not WINDOWS:
        try:
            wait("the new app's page", answers, 45, 1)
        except RuntimeError:
            # `open` did not hand the hook on: started once more, with it.
            log("the app the script opened has no hook; running:", running())
            picture("opened-by-the-script")
            run("pkill", "-TERM", "-f", str(INSTALLED) + "/Contents/MacOS/")
            wait("the app to close", lambda: not running(), 30)
            run("open", INSTALLED, "--env", f"SUPERVISOR_AUTOMATION={HOOK}")
    wait("the new app's page", answers, 60, 1)
    time.sleep(5)
    picture("after")
    now = running()
    check("the old copy is gone", not set(old) & set(now), f"{old} -> {now}")
    check("one copy runs", len([p for p in now.values() if "webcam" not in p.lower()]) == 1, list(now.values()))
    check("it is today's version", version() == "1.1.0", version())
    entries = listed()
    check("it is in the list of apps once", len(entries) == 1 and entries[0][1] == "1.1.0", entries)
    links = shortcuts()
    check("each shortcut is there once", len(links) == (2 if WINDOWS else 0), links)

    # Files
    wanted = json.loads((BUILT / "new-files.json").read_text())
    base = INSTALLED if WINDOWS else INSTALLED / "Contents/Resources"
    present = {name for name in files(base)}
    own = {"supervisor.exe", "uninstall.exe"} if WINDOWS else {name for name in present if name.endswith((".icns", ".car"))}
    wrong = [name for name, digest in wanted.items() if name not in present or hashlib.sha256((base / name).read_bytes()).hexdigest() != digest]
    check("every new file is there, byte for byte", not wrong, wrong[:10] or f"{len(wanted)} files")
    left = sorted(present - set(wanted) - own)
    check("nothing of the old version is left among them", not left, [(name, (base / name).stat().st_size) for name in left[:10]])
    if not WINDOWS:
        check("no half-installed copy is left", not list(pathlib.Path("/Applications").glob(".Supervisor*")))

    # The stored data
    after = stored("after")
    log("schema", before["version"], "->", after["version"])
    check("the finished session is unchanged", before["sessions"][0] == after["sessions"][0], after["sessions"][0])
    first = lambda data, table: [row for row in data[table] if row["session_id"] == before["sessions"][0]["id"]]
    for table in ("spans", "events"):
        check(f"its {table} are unchanged", first(before, table) == first(after, table) and first(after, table), len(first(after, table)))
    running_one = after["sessions"][1]
    check("the running session was ended and saved", running_one["ended_at"] and running_one["ended_reason"] == "stopped",
          {key: running_one[key] for key in ("goal", "started_at", "ended_at", "ended_reason", "elapsed_seconds", "focused_seconds", "distracted_seconds")})
    kinds = lambda data: [(rule["target"], rule["value"], rule["classification"]) for rule in data["rules"]]
    check("every distraction is kept as stored", kinds(before) == kinds(after), [value for _, value, _ in kinds(after)])
    changed = {key: (value, after["settings"].get(key)) for key, value in before["settings"].items() if after["settings"].get(key) != value}
    check("every stored setting is unchanged", not changed, changed)
    log("new settings:", {key: value[:100] for key, value in after["settings"].items() if key not in before["settings"]})
    for table in ("site_names", "app_names"):
        lost = {key: name for key, name in before[table].items() if after[table].get(key) != name}
        check(f"the {table.replace('_', ' ')} are kept", not lost, lost or len(after[table]))
    speaks = voices()
    log("voice folders now:", [str(folder) for folder in DATA if (folder / "voice").exists()])
    check("every voice file is still there", set(heard) <= set(speaks), sorted(set(heard) - set(speaks))[:8] or len(speaks))
    log("voice files with other bytes:", [name for name in heard if speaks.get(name) not in (None, heard[name])], "new:", sorted(set(speaks) - set(heard))[:8])

    # The page
    check("Getting started does not come back", not js("return !!document.querySelector('.first-run-panel')"))
    check("the session the update ended is shown at the start", "still running at the update" in js("return document.querySelector('#app').innerText").lower())
    picture("page-session")
    settings = js("document.querySelector('[data-tab=\"settings\"]').click(); await wait(800);"
                  "return { timer: document.querySelector('#status-window-enabled')?.checked, chips: [...document.querySelectorAll('.rule-chip')].map(flat), notices: [...document.querySelectorAll('.notice')].map(flat), text: flat(document.querySelector('#app')) }")
    picture("page-settings")
    (OUT / "page-settings.json").write_text(json.dumps(settings, indent=1, ensure_ascii=False), encoding="utf-8")
    check("the changed setting shows as it was left", settings["timer"] is False, settings["timer"])
    chips = [chip.lower() for chip in settings["chips"]]
    check("both added distractions show", all(any(name in chip for chip in chips) for name in ("google news", "notepad" if WINDOWS else "textedit")), settings["chips"])
    check("Settings shows no error", not settings["notices"], settings["notices"])
    lines = js("document.querySelector('[data-action=\"open-voice-settings\"]').click(); await wait(1500); return flat(document.querySelector('#app'))")
    picture("page-voice")
    (OUT / "page-voice.txt").write_text(lines, encoding="utf-8")
    check("the added line shows", "the runner is watching you." in lines.lower())
    history = js("document.querySelector('[data-tab=\"history\"]').click(); await wait(800); document.querySelector('[data-action=\"close-report\"]')?.click(); await wait(1500); return { items: [...document.querySelectorAll('.history-item')].map(flat), text: flat(document.querySelector('#app')) }")
    picture("page-history")
    check("History lists both sessions", len(history["items"]) == 2 and any("Finish the report".lower() in item.lower() for item in history["items"]), history["items"])
    report = js("[...document.querySelectorAll('.history-item')].find((e) => /finish the report/i.test(e.innerText)).click(); await wait(1500); return flat(document.querySelector('#app'))")
    picture("page-report")
    (OUT / "page-report.txt").write_text(report, encoding="utf-8")
    check("its report opens", "finish the report" in report.lower(), report[:300])
    if WINDOWS:
        run(INSTALLED / "supervisor.exe", "--quit")
        wait("the app to close", lambda: not running(), 30)
        run(INSTALLED / "uninstall.exe", "/S")
        time.sleep(10)
        check("an uninstall leaves no file of the program", not files(INSTALLED), files(INSTALLED)[:10])
        check("nor an entry or a shortcut", not listed() and not shortcuts(), listed() + shortcuts())
        check("the sessions are left for a later install", len(stored("uninstalled")["sessions"]) == 2)
    else:
        run("pkill", "-TERM", "-f", str(INSTALLED) + "/Contents/MacOS/")
        wait("the app to close", lambda: not running(), 30)
        signed = run("codesign", "--verify", "--deep", "--strict", INSTALLED)
        check("the installed app's signature is whole", signed.returncode == 0, signed.stderr.strip())
except Exception as error:
    check("the test ran to its end", False, repr(error))
    picture("stopped")
finally:
    for folder in DATA:
        if (folder / "log.txt").exists():
            shutil.copy(folder / "log.txt", OUT / "app-log.txt")
finish("today")
