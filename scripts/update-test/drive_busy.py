"""Presses update while the app is busy: with a session running, and while the real voice engine
makes a line. For Windows; the engine and its handling are scripts/voice-drive's, used as they are.

    python scripts/update-test/drive_busy.py BUILT OUT        (BUILT is build.py's folder)
"""
import hashlib, json, os, pathlib, sqlite3, subprocess, sys, threading, time, traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
    sys.exit("only on a GitHub-hosted machine")
HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "voice-drive"))
import drive as voice  # voice-drive's

NAME, voice.IDENTIFIER = "Supervisor Updater Test", "app.supervisor.updatertest"
APP = pathlib.Path(os.environ["LOCALAPPDATA"]) / NAME
EXE = APP / "supervisor.exe"
voice.DATA = pathlib.Path(os.environ["LOCALAPPDATA"]) / voice.IDENTIFIER
voice.VOICE = voice.DATA / "voice"
voice.MODEL = voice.VOICE / "model_packs/chatterbox-nano-minimal"
voice.DAMAGED = voice.MODEL / "t3_nano_v1.safetensors"
voice.CLIPS = voice.VOICE / "profiles/hosted_test/clips"
ROAMING = pathlib.Path(os.environ["APPDATA"]) / voice.IDENTIFIER
built, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])


def shell(command):
    return subprocess.run(["powershell", "-NoProfile", "-Command", command], capture_output=True, text=True, timeout=60).stdout.strip()


def version():
    return shell(f"(Get-Item '{EXE}' -ErrorAction SilentlyContinue).VersionInfo.ProductVersion")


def fingerprint():
    whole = hashlib.sha256()
    for file in sorted(path for path in APP.rglob("*") if path.is_file()):
        whole.update(str(file.relative_to(APP)).encode() + hashlib.sha256(file.read_bytes()).digest())
    return whole.hexdigest()[:16]


def installers():
    return shell("Get-CimInstance Win32_Process | ? { $_.Name -like '*-installer*' -or $_.Name -like '*setup*' } | % { \"$($_.ProcessId) $($_.Name)\" }").splitlines()


def sessions():
    with sqlite3.connect(f"file:{(ROAMING / 'sessions.db').as_posix()}?mode=ro", uri=True) as base:
        base.row_factory = sqlite3.Row
        return [dict(row) for row in base.execute("SELECT * FROM session ORDER BY id")]


# The feed. `slowly` makes the package take that many seconds, so that something can happen meanwhile.
good = json.loads((built / "feed/latest.json").read_text(encoding="utf-8"))
(entry,) = good["platforms"].values()
package = (built / "feed" / entry["url"].rsplit("/", 1)[1]).read_bytes()
slowly, sent = [0], []


class Feed(BaseHTTPRequestHandler):
    def do_GET(self):
        manifest = self.path == "/latest.json"
        body = json.dumps(good).encode() if manifest else package
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        parts = 1 if manifest or not slowly[0] else 40
        size = len(body) // parts + 1
        for at in range(0, len(body), size):
            self.wfile.write(body[at:at + size])
            if parts > 1:
                time.sleep(slowly[0] / parts)
        sent.append(self.path)

    def log_message(self, *_):
        pass


class Busy(voice.Driver):
    def settings(self):
        """The main Settings page, with the newer version offered."""
        def there():
            return self.js("q('[data-tab=\"settings\"]').click(); await new Promise((r) => setTimeout(r, 300)); q('[data-action=\"back-settings\"]')?.click();"
                           "await new Promise((r) => setTimeout(r, 400)); return !!q('[data-action=\"check-app-update\"], [data-action=\"install-app-update\"]')")
        self.wait("the update button", there, 30)
        if not self.js("return !!q('[data-action=\"install-app-update\"]')"):
            self.press("check-app-update")
            self.wait("the offer", lambda: self.js("return !!q('[data-action=\"install-app-update\"]')"), 60)

    def refused(self, what):
        self.wait("the refusal", lambda: self.js("const b = q('[data-action=\"install-app-update\"]'); return !!b && !b.disabled && document.body.innerText.includes('End the session first, then update.')"), 90)
        self.picture(what.replace(" ", "-"))
        time.sleep(3)
        self.check(f"{what}: refused in plain words", True, "End the session first, then update.")
        self.check(f"{what}: nothing was installed, no installer runs", version() == "1.0.0" and fingerprint() == self.print and not installers(), version())
        now = self.call("get_session_snapshot")["current"]
        self.check(f"{what}: the session goes on", bool(now) and sessions()[-1]["ended_at"] is None, (now or {}).get("goal"))

    def begin(self, goal):
        self.call("start_session", input={"goal": goal, "strictness": "normal", "duration_minutes": 30, "source": "start screen"})

    def with_a_session(self):
        self.settings()
        self.begin("Running when update is pressed")
        self.settings()
        before = len(sent)
        self.press("install-app-update")
        self.refused("a session running")
        self.check("a session running: the update is not even downloaded", not any(path != "/latest.json" for path in sent[before:]), sent[before:])
        time.sleep(20)
        self.call("stop_session")
        self.wait("the session saved", lambda: sessions()[-1]["ended_at"], 15)
        row = sessions()[-1]
        self.check("that session is saved whole", row["ended_reason"] == "stopped" and row["elapsed_seconds"] >= 20, {key: row[key] for key in ("goal", "ended_reason", "elapsed_seconds")})

        self.log("---- a session started while the update downloads")
        self.settings()
        slowly[0], before = 20, len(sent)
        self.press("install-app-update")
        time.sleep(4)
        self.begin("Started during the download")
        self.refused("a session started during the download")
        self.check("a session started during the download: it was downloaded first", any(path != "/latest.json" for path in sent[before:]), sent[before:])
        slowly[0] = 0
        self.call("stop_session")
        self.wait("the session saved", lambda: sessions()[-1]["ended_at"], 15)

    def with_a_line(self):
        self.setup()  # the real engine, through the page
        enough, words = self.room()
        if not enough:
            self.check("there is memory to make a line here", False, words)
            return
        self.settings()
        self.start_voice_page()
        made = self.first_line()
        self.busy_now("before the update")
        kept = {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in self.clips().items()}
        self.settings()
        engine = {pid: words for pid, words in self.processes().items() if voice.ENGINE in words}
        self.check("the engine still works when update is pressed", engine and self.engine_runs(), f"{engine}, unfinished: {self.staging()}")
        self.picture("before-the-press")
        old, pressed = self.pid(), time.time()
        self.press("install-app-update")
        self.wait("the old app gone", lambda: self.pid() != old, 180, 0.1)
        self.log(f"the old app closed {time.time() - pressed:.1f} s after the press")
        self.nothing_left("no engine outlives the old app", 10)
        self.picture("installing")
        self.wait("1.0.1", lambda: version() == "1.0.1", 120)
        self.wait("the installer to end", lambda: not installers(), 120)
        self.log(f"the installer ended {time.time() - pressed:.1f} s after the press")
        self.wait("the new app", self.pid, 60)
        time.sleep(5)
        self.picture("updated")
        self.check("1.0.1 is installed and running, by itself", version() == "1.0.1" and self.pid() != old, version())
        self.check("the file beside the program is the newer one", (APP / "webcam/version.txt").read_text() == "1.0.1")
        self.log("the unfinished folder under the new app, before its voice page:", self.staging())
        # The installer starts the app without this script's environment, so without the hook.
        self.quit()
        self.start()
        self.choose_voice()
        now = {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in self.clips().items()}
        self.check("the finished lines are kept as they were", kept.items() <= now.items(), f"{len(kept)} before, {len(now)} after")
        self.check("nothing half-made is left", not self.staging(), self.staging())
        self.check("every kept line is a whole sound file", all(path.stat().st_size > 1000 and path.read_bytes()[:4] == b"RIFF" for path in self.clips().values()))
        whole = self.call("get_voice_backend_status")
        self.check("the engine needs no new download", whole["runtime"]["installed"] and whole["model"]["installed"])
        self.log("a line under the new version")
        self.sound(self.first_line())
        self.press("cancel-clip-queue")
        self.nothing_left("Cancel leaves no engine", 10)
        self.check("both sessions are still there", len(sessions()) == 2 and all(row["ended_at"] for row in sessions()), [row["goal"] for row in sessions()])

    def start_voice_page(self):
        self.js("q('[data-action=\"open-voice-settings\"]').click(); await new Promise((r) => setTimeout(r, 1000));")
        self.choose_voice()


if __name__ == "__main__":
    installer, = (built / "old").glob("*.exe")
    subprocess.run([str(installer), "/S"], check=True, timeout=300)
    threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", 8779), Feed).serve_forever, daemon=True).start()
    app = Busy(EXE, out)
    try:
        app.check("1.0.0 is installed", version() == "1.0.0", version())
        app.print = fingerprint()
        app.start()
        app.with_a_session()
        app.quit()
        app.with_a_line()
    except Exception:
        app.check("the test ran to its end", False, traceback.format_exc())
        app.picture("stopped")
    finally:
        try:
            if app.pid():
                app.quit()
            app.nothing_left("a normal quit at the end leaves nothing", 10, app=True)
        except Exception as error:
            app.check("the app quits at the end", False, error)
        if (ROAMING / "log.txt").exists():
            (out / "app-log.txt").write_bytes((ROAMING / "log.txt").read_bytes())
        (out / "results.json").write_text(json.dumps(app.results, indent=1), encoding="utf-8")
    failed = [result["check"] for result in app.results if not result["passed"]]
    print(f"{len(app.results) - len(failed)} of {len(app.results)} passed", failed or "")
    sys.exit(1 if failed else 0)
