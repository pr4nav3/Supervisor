"""Installs the older test copy, presses its update button, and looks at what is really there.

    python scripts/update-test/drive.py BUILT OUT        (BUILT is build.py's folder)

First two controls that must be refused with nothing changed: a damaged signature, and a damaged
file with its good signature. Then the good update, in the same running app: only the damage
differs. OUT gets log.txt, results.json, pictures and the app's own log.
"""
import base64, hashlib, json, os, pathlib, plistlib, shutil, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler
from socketserver import ThreadingTCPServer  # HTTPServer looks its own name up, which raises a dialog on a Mac

if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
    sys.exit("only on a GitHub-hosted machine")
WINDOWS = sys.platform == "win32"
NAME, IDENTIFIER = "Supervisor Updater Test", "app.supervisor.updatertest"
OLD = os.environ.get("OLD")  # the older copy is the published app (see build.py)
ROUNDS = os.environ.get("ROUNDS")  # only count who is in front, this many times
built, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
hook = out / "hook"
hook.mkdir(parents=True)
if WINDOWS:
    APP = pathlib.Path(os.environ["LOCALAPPDATA"]) / NAME
    EXE = APP / "supervisor.exe"
    WORKER = APP / "webcam/version.txt"
    DATA = pathlib.Path(os.environ["APPDATA"]) / IDENTIFIER
else:
    APP = pathlib.Path("/Applications") / f"{NAME}.app"
    EXE = APP / "Contents/MacOS/supervisor"
    WORKER = APP / "Contents/Resources/webcam/version.txt"
    DATA = pathlib.Path.home() / "Library/Application Support" / IDENTIFIER
began, results = time.time(), []


def log(*words):
    line = f"{time.time() - began:7.1f}s  " + " ".join(str(word) for word in words)
    print(line, flush=True)
    with open(out / "log.txt", "a", encoding="utf-8") as file:
        file.write(line + "\n")


def check(what, ok, detail=""):
    results.append({"check": what, "ok": bool(ok), "detail": str(detail)})
    log("PASS" if ok else "FAIL", what, f"({detail})" if detail != "" else "")
    return ok


def shell(command):
    return subprocess.run(["powershell", "-NoProfile", "-Command", command], capture_output=True, text=True, timeout=60).stdout


def running():
    """The test copy's processes, by its program's path: {pid}."""
    if WINDOWS:
        return {int(pid) for pid in shell(f"Get-Process supervisor -ErrorAction SilentlyContinue | Where-Object Path -eq '{EXE}' | ForEach-Object Id").split()}
    rows = subprocess.run(["ps", "-axo", "pid=,comm="], capture_output=True, text=True).stdout.splitlines()
    return {int(row.split(None, 1)[0]) for row in rows if row.split(None, 1)[1] == str(EXE)}


def installers():
    return shell("Get-Process | Where-Object Name -like '*-installer*' | ForEach-Object Name").split("\n")[:-1] if WINDOWS else []


def version():
    try:
        if WINDOWS:
            return shell(f"(Get-Item '{EXE}').VersionInfo.ProductVersion").strip()
        return plistlib.loads((APP / "Contents/Info.plist").read_bytes())["CFBundleShortVersionString"]
    except OSError:
        return "nothing"


def fingerprint():
    """Every installed file's path and bytes, as one hash."""
    whole = hashlib.sha256()
    for file in sorted(path for path in APP.rglob("*") if path.is_file()):
        whole.update(str(file.relative_to(APP)).encode() + hashlib.sha256(file.read_bytes()).digest())
    return whole.hexdigest()[:16]


def app_log():
    return (DATA / "log.txt").read_text(encoding="utf-8", errors="replace") if (DATA / "log.txt").exists() else ""


def js(body, timeout=20):
    """Runs `body` in the main page through the app's own hook (see build.py)."""
    (hook / "result.json").unlink(missing_ok=True)
    (hook / "part").write_text("const inv = window.__TAURI_INTERNALS__.invoke;\n" + body + "\n", encoding="utf-8")
    (hook / "part").replace(hook / "cmd.js")
    until = time.time() + timeout
    while time.time() < until:
        try:
            answer = json.loads((hook / "result.json").read_text(encoding="utf-8"))
            if "error" in answer:
                raise RuntimeError(answer["error"])
            return answer.get("ok")
        except (OSError, ValueError):
            time.sleep(0.1)
    raise TimeoutError("the page did not answer")


def wait(what, ready, seconds):
    until, last = time.time() + seconds, None
    while time.time() < until:
        try:
            value = ready()
            if value:
                return value
        except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as error:
            last = error
        time.sleep(0.3)
    log("not within", seconds, "s:", what, last or "")
    return None


def picture(name):
    try:
        if WINDOWS:
            shell("Add-Type -AssemblyName System.Windows.Forms,System.Drawing; $b=[Windows.Forms.SystemInformation]::VirtualScreen; $i=New-Object Drawing.Bitmap $b.Width,$b.Height; [Drawing.Graphics]::FromImage($i).CopyFromScreen($b.Location,[Drawing.Point]::Empty,$b.Size); $i.Save('" + str(out / f"{name}.png") + "')")
        else:
            subprocess.run(["screencapture", "-x", str(out / f"{name}.png")], timeout=30)
    except subprocess.SubprocessError as error:
        log("no picture:", error)


BUTTON = """document.querySelector('[data-action="%s"]')"""


def press(action):
    js(f"const b = {BUTTON % action}; if (!b || b.disabled) throw new Error('cannot press {action}'); b.click(); return true")


def open_settings():
    """As a user gets there: past Getting started, to Settings."""
    return wait("the update button in Settings", lambda: js(
        """document.querySelector('[data-action="first-run-skip"]')?.click();
        document.querySelector('[data-tab="settings"]')?.click();
        return !!document.querySelector('[data-action="check-app-update"], [data-action="install-app-update"]')"""), 60)



def front():
    """The app in front, as the system says."""
    if WINDOWS:
        return shell("Add-Type -Namespace Win -Name Front -MemberDefinition '[DllImport(\"user32.dll\")] public static extern IntPtr GetForegroundWindow(); [DllImport(\"user32.dll\")] public static extern uint GetWindowThreadProcessId(IntPtr w, out uint p);';"
                     "$p = 0; [void][Win.Front]::GetWindowThreadProcessId([Win.Front]::GetForegroundWindow(), [ref]$p); $g = Get-Process -Id $p; \"$($g.ProcessName) $($g.MainWindowTitle)\"").strip()
    return subprocess.run("lsappinfo info -only name $(lsappinfo front)", shell=True, capture_output=True, text=True).stdout.strip()


def top():
    """Whose window lies on top, whoever has the keyboard."""
    if WINDOWS:  # in the middle of where the app opens
        return shell("Add-Type -Namespace Win -Name Top -MemberDefinition '[DllImport(\"user32.dll\")] public static extern IntPtr WindowFromPoint(long p); [DllImport(\"user32.dll\")] public static extern IntPtr GetAncestor(IntPtr w, uint kind); [DllImport(\"user32.dll\")] public static extern uint GetWindowThreadProcessId(IntPtr w, out uint p);';"
                     "$p = 0; [void][Win.Top]::GetWindowThreadProcessId([Win.Top]::GetAncestor([Win.Top]::WindowFromPoint(([long]400 -shl 32) -bor 512), 2), [ref]$p); (Get-Process -Id $p).ProcessName").strip()
    return subprocess.run([str(out.parent / "ui"), "0", "top"], capture_output=True, text=True).stdout.strip()


def click(name):
    """A real click of the mouse on a button, for what the system allows only after one."""
    ui = pathlib.Path(__file__).resolve().parents[1] / "from-published"
    pid = str(min(running()))
    if WINDOWS:
        command = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ui / "ui.ps1"), pid, "click", name]
    else:
        # The page says where the button is: its webview shows Accessibility no controls here.
        tool = out.parent / "ui"
        subprocess.run(["clang", "-O", "-fobjc-arc", "-framework", "Cocoa", "-framework", "ApplicationServices", "-o", str(tool), str(ui / "ui.m")], check=True)
        at = js("const b = [...document.querySelectorAll('button')].find((b) => b.innerText.trim().toLowerCase() === " + json.dumps(name.lower()) + ");"
                " b.scrollIntoView({ block: 'center' }); await new Promise((done) => setTimeout(done, 500)); const r = b.getBoundingClientRect();"
                " return [r.x + r.width / 2, r.y + r.height / 2, window.innerHeight]")
        log("the button is at", at)
        command = [str(tool), pid, "at", *(str(round(part)) for part in at)]
    answer = subprocess.run(command, capture_output=True, text=True, timeout=60)
    log("click", name, "->", answer.stdout.strip(), answer.stderr.strip()[:300])
    return answer.returncode == 0


started = []


def explain():
    """Why a page can't be reached: what runs, what it was started with, and the screen."""
    picture("desktop")
    log("exit codes of what this script started (None: still running):", [process.poll() for process in started])
    log("the app's folder:", [str(path.relative_to(DATA)) for path in list(DATA.rglob("*"))[:30]])
    if WINDOWS:
        log(shell("Get-CimInstance Win32_Process | Where-Object Name -match 'supervisor|setup|installer|WerFault' | ForEach-Object { \"$($_.ProcessId) $($_.ParentProcessId) $($_.Name) $($_.CommandLine)\".Substring(0, [Math]::Min(700, \"$($_.ProcessId) $($_.ParentProcessId) $($_.Name) $($_.CommandLine)\".Length)) }"))
        log(shell("Get-WinEvent -FilterHashtable @{LogName='Application'; Level=1,2; StartTime=(Get-Date).AddMinutes(-15)} -MaxEvents 5 -ErrorAction SilentlyContinue | ForEach-Object Message"))
        log("WebView2:", shell("Get-ItemProperty 'HKLM:\\SOFTWARE\\WOW6432Node\\Microsoft\\EdgeUpdate\\Clients\\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}' -ErrorAction SilentlyContinue | ForEach-Object pv").strip() or "not installed for the machine")
    else:
        log(subprocess.run(["ps", "-axo", "pid,ppid,command"], capture_output=True, text=True).stdout[-6000:])


def launch():
    if WINDOWS:
        started.append(subprocess.Popen([str(EXE)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         env={**os.environ, "SUPERVISOR_AUTOMATION": str(hook)}))
    else:
        subprocess.run(["open", str(APP), "--env", f"SUPERVISOR_AUTOMATION={hook}"], check=True, timeout=60)


# ---- the feed
good = json.loads((built / "feed/latest.json").read_text(encoding="utf-8"))
(platform, entry), = good["platforms"].items()
package = (built / "feed" / entry["url"].rsplit("/", 1)[1]).read_bytes()
serving, asked = {}, []


class Feed(BaseHTTPRequestHandler):
    def do_GET(self):
        asked.append(self.path)
        body = serving.get(self.path)
        self.send_response(200 if body else 404)
        self.send_header("Content-Length", str(len(body or b"")))
        self.end_headers()
        self.wfile.write(body or b"")

    def log_message(self, *_):
        pass


def serve(signature, data):
    manifest = {**good, "platforms": {platform: {**entry, "signature": signature}}}
    serving["/latest.json"] = json.dumps(manifest).encode()
    serving["/" + entry["url"].rsplit("/", 1)[1]] = data


def damaged_signature():
    """One bit of the signature itself; its layout, key id and version stay as they were."""
    lines = base64.b64decode(entry["signature"]).decode().splitlines()
    raw = bytearray(base64.b64decode(lines[1]))
    raw[40] ^= 1
    lines[1] = base64.b64encode(raw).decode()
    return base64.b64encode(("\n".join(lines) + "\n").encode()).decode()


def damaged_package():
    data = bytearray(package)
    data[len(data) // 2] ^= 1
    return bytes(data)


def refused(what):
    """Presses update and expects a refusal that leaves everything as it was."""
    before, pids, logged, requests = fingerprint(), running(), len(app_log()), len(asked)
    press("install-app-update")
    told = wait("a refusal", lambda: len(app_log()) > logged and js(
        f"const b = {BUTTON % 'install-app-update'}; return !!b && !b.disabled && document.body.innerText"), 120) or ""
    time.sleep(3)
    reason = app_log()[logged:].strip()
    picture(what.replace(" ", "-"))
    check(f"{what}: the update was downloaded", any(path != "/latest.json" for path in asked[requests:]), asked[requests:])
    check(f"{what}: refused, because of the signature", "signature" in reason.lower(), reason)
    check(f"{what}: the page says it failed", "could not be downloaded" in told)
    check(f"{what}: still 1.0.0, not one file changed", version() == "1.0.0" and fingerprint() == before, version())
    check(f"{what}: the same app is still running, no installer", running() == pids and not installers(), running())


def main():
    if WINDOWS:
        installer, = (built / "old").glob("*.exe")
        subprocess.run([str(installer), "/S"], check=True, timeout=300)
        wait("1.0.0 installed", EXE.exists, 60)
    else:
        old, = (built / "old").glob("*.app")
        subprocess.run(["ditto", str(old), str(APP)], check=True)
    check("the older version is installed", version() == "1.0.0" and WORKER.read_text() == "1.0.0", version())
    threading.Thread(target=ThreadingTCPServer(("127.0.0.1", 8779), Feed).serve_forever, daemon=True).start()
    serve(entry["signature"], package)

    launch()
    if not check("the older version starts", wait("its page", lambda: js("return await inv('app_version')") == "1.0.0", 90)):
        return
    first = running()
    js("await inv('update_settings', {update: {default_strictness: 'strict'}}); return true")
    open_settings()
    press("check-app-update")
    offered = wait("the offer", lambda: js(f"return !!{BUTTON % 'install-app-update'} && document.body.innerText.includes('Version 1.0.1 is out')"), 60)
    picture("offered")
    if not check("it offers 1.0.1", offered):
        return

    if not OLD:  # the published app says neither why nor where; its refusals are not looked at
        serve(damaged_signature(), package)
        refused("damaged signature")
        serve(entry["signature"], damaged_package())
        refused("damaged file")

    log("---- the good update")
    serve(entry["signature"], package)
    requests, pressed = len(asked), time.time()
    clicked = click("Update and restart")
    log("in front after the click:", front())
    if not clicked:
        press("install-app-update")
    gone = wait("the old app gone", lambda: not first & running(), 180)
    check("the old app closed by itself", gone, f"{time.time() - pressed:.0f} s after the press")
    check("the update was downloaded", any(path != "/latest.json" for path in asked[requests:]), asked[requests:])
    wait("1.0.1 on disk", lambda: version() == "1.0.1", 180)
    check("1.0.1 is what is installed", version() == "1.0.1", version())
    check("the files beside the program are the newer ones", WORKER.read_text() == "1.0.1", WORKER.read_text())
    check("the newer version started by itself", wait("it", running, 90), running())
    for second in range(12):
        log("in front:", front(), "| running:", running(), "| installer:", installers())
        time.sleep(1)
    if WINDOWS:
        check("the installer finished", wait("no installer", lambda: not installers(), 90), installers())
        shown = shell(f"(Get-ItemProperty HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\* | Where-Object DisplayName -eq '{NAME}').DisplayVersion").strip()
        check("Windows' list of apps says 1.0.1", shown == "1.0.1", shown)
    else:
        signed = subprocess.run(["codesign", "--verify", "--deep", "--strict", str(APP)], capture_output=True, text=True)
        check("the new app's code signature is whole", signed.returncode == 0, signed.stderr.strip())
    if not wait("its page", lambda: js("return await inv('app_version')"), 60):
        # The installer may start it without this script's environment, so without the hook.
        log("the app the update started has no hook; closing it and starting it again to ask it")
        picture("started-by-the-update")
        subprocess.run([str(EXE), "--quit"], timeout=60)
        wait("closed", lambda: not running(), 30)
        launch()
    check("the running app says it is 1.0.1", wait("its page", lambda: js("return await inv('app_version')") == "1.0.1", 90))
    kept = wait("its settings", lambda: js("return (await inv('get_session_snapshot')).settings.default_strictness"), 20)
    check("the user's setting is still there", kept == "strict", kept)
    open_settings()
    press("check-app-update")
    newest = wait("the answer", lambda: js("return document.body.innerText.includes('This is the newest version')"), 60)
    picture("updated")
    check("it finds nothing newer", newest)

    log("---- closed and started again, as the next day")
    subprocess.run([str(EXE), "--quit"], timeout=60)
    check("it closes", wait("closed", lambda: not running(), 30))
    launch()
    check("it starts again as 1.0.1", wait("its page", lambda: js("return await inv('app_version')") == "1.0.1", 90))
    subprocess.run([str(EXE), "--quit"], timeout=60)


def rounds(count):
    """The same clicked update many times over: how often is the new window in front afterwards?"""
    threading.Thread(target=ThreadingTCPServer(("127.0.0.1", 8779), Feed).serve_forever, daemon=True).start()
    serve(entry["signature"], package)
    ahead = above = 0
    if not WINDOWS:
        subprocess.run(["open", "-a", "TextEdit"])  # someone else to be behind
    for turn in range(1, count + 1):
        if WINDOWS:
            installer, = (built / "old").glob("*.exe")
            subprocess.run([str(installer), "/S"], check=True, timeout=300)
        else:
            old, = (built / "old").glob("*.app")
            subprocess.run(["pkill", "-TERM", "-f", str(EXE)])  # an earlier run that stopped halfway
            wait("closed", lambda: not running(), 30)
            shutil.rmtree(APP, ignore_errors=True)
            subprocess.run(["ditto", str(old), str(APP)], check=True)
        launch()
        assert wait("its page", lambda: js("return await inv('app_version')") == "1.0.0", 90)
        js("[...document.querySelectorAll('button')].find((b) => b.innerText.trim().toLowerCase() === 'skip')?.click(); return true")  # Getting started would lie over the button
        time.sleep(1)
        open_settings()
        press("check-app-update")
        assert wait("the offer", lambda: js(f"return !!{BUTTON % 'install-app-update'}"), 60)
        time.sleep(2)
        first, before = running(), front()
        assert click("Update and restart")
        # Nothing is looked at while it happens, or the looking could change who gets the front.
        time.sleep(20)
        assert version() == "1.0.1" and running() and not first & running(), (version(), running())
        after, highest = front(), top()
        in_front = after.startswith("supervisor ") if WINDOWS else NAME in after
        ahead += in_front
        on_top = highest == ("supervisor" if WINDOWS else NAME)
        above += on_top
        log(f"round {turn}: before the click {before!r}, 20 s after it {after!r}:", "has the keyboard," if in_front else "no keyboard,", "on top" if on_top else f"BEHIND {highest}")
        if turn <= 3 or not on_top:
            picture(f"round-{turn}")
        subprocess.run([str(EXE), "--quit"], timeout=60) if WINDOWS else subprocess.run(["pkill", "-TERM", "-f", str(EXE)])
        wait("closed", lambda: not running(), 30)
    log(f"on top {above} of {count} times, with the keyboard {ahead}")


try:
    rounds(int(ROUNDS)) if ROUNDS else main()
except Exception as error:  # a fault of this script is a failed run, with its results kept
    check("the test ran to its end", False, repr(error))
finally:
    if any(not result["ok"] for result in results):
        explain()
    shutil.rmtree(hook, ignore_errors=True)
    (out / "app-log.txt").write_text(app_log(), encoding="utf-8")
    (out / "results.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
failed = [result["check"] for result in results if not result["ok"]]
log(f"{len(results) - len(failed)} of {len(results)} checks passed", failed or "")
sys.exit(1 if failed or not ROUNDS and len(results) < (10 if OLD else 20) else 0)
