"""Drives the real app with the real voice engine on a disposable GitHub-hosted machine.

    python drive.py <the app: supervisor.exe or Supervisor.app> OUT_DIR scenario ...

The app is a debug build under a test identifier, steered through its own automation hook
(`start_automation` in src-tauri/src/lib.rs). `js` and `wait` come from scripts/mac-drive/drive.py
on the mac-harness branch. A failed check makes the exit code 1. Stops at once, with the numbers,
where the app itself would refuse to make a line for lack of memory.
"""

import array
import csv
import io
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import traceback
import wave
from pathlib import Path

from measure import machine
from memory import memory

WINDOWS = sys.platform == "win32"
IDENTIFIER = "app.supervisor.voicetest"
DATA = (Path(os.environ["LOCALAPPDATA"]) if WINDOWS else Path.home() / "Library/Application Support") / IDENTIFIER
VOICE = DATA / "voice"
MODEL = VOICE / "model_packs/chatterbox-nano-minimal"
DAMAGED = MODEL / "t3_nano_v1.safetensors"
CLIPS = VOICE / "profiles/hosted_test/clips"
ENGINE = "supervisor-voice-worker"
RECORDING = Path(__file__).resolve().parents[2] / "src-tauri/voices/elise.wav"
GB = 2**30


class Failed(Exception):
    pass


class Driver:
    def __init__(self, app, out):
        self.app, self.out = Path(app).resolve(), Path(out).resolve()
        self.exe = self.app if WINDOWS else next((self.app / "Contents/MacOS").iterdir())
        self.hook = self.out / "hook"
        self.hook.mkdir(parents=True, exist_ok=True)
        self.results, self.began, self.starts, self.shots, self.process = [], time.time(), 0, 0, None

    def log(self, *words):
        line = f"{time.time() - self.began:7.1f}s  " + " ".join(map(str, words))
        print(line, flush=True)
        with open(self.out / "log.txt", "a", encoding="utf-8") as file:
            file.write(line + "\n")

    def check(self, name, good, detail=""):
        self.results.append({"check": name, "passed": bool(good), "detail": str(detail)})
        self.log("PASS" if good else "FAIL", name, "|", detail)

    # The page
    def js(self, body, timeout=20):
        result = self.hook / "result.json"
        result.unlink(missing_ok=True)
        part = self.hook / "cmd.part"
        part.write_text("const invoke = window.__TAURI_INTERNALS__.invoke; const q = (s) => document.querySelector(s);"
                        "const flat = (e) => e?.textContent.replace(/\\s+/g, ' ').trim() ?? null;\n" + body, encoding="utf-8")
        part.replace(self.hook / "cmd.js")
        until = time.time() + timeout
        while time.time() < until:
            try:
                answer = json.loads(result.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                time.sleep(0.05)
                continue
            if "error" in answer:
                raise Failed(f"in the page: {answer['error']}")
            return answer.get("ok")
        raise Failed(f"the page did not answer within {timeout} s")

    def call(self, command, **arguments):
        return self.js(f"return await invoke({json.dumps(command)}, {json.dumps(arguments)})")

    def press(self, action):
        self.js(f"const b = q('[data-action=\"{action}\"]'); if (!b) throw new Error('no {action} button');"
                f"if (b.disabled) throw new Error('{action} is disabled: ' + flat(q('.clips-foot'))); b.click();")

    def foot(self):
        return self.js("return flat(q('.clips-foot'))")

    def wait(self, what, ready, seconds, every=0.3):
        until = time.time() + seconds
        while time.time() < until:
            value = ready()
            if value:
                return value
            time.sleep(every)
        raise Failed(f"waited {seconds} s for {what}")

    def picture(self, name):
        self.shots += 1
        path = self.out / f"{self.shots:02d}-{name}.png"
        try:
            if WINDOWS:
                subprocess.run(["powershell", "-NoProfile", "-Command",
                                "Add-Type -A System.Windows.Forms,System.Drawing; $b=[Windows.Forms.SystemInformation]::VirtualScreen;"
                                "$i=New-Object Drawing.Bitmap $b.Width,$b.Height; [Drawing.Graphics]::FromImage($i).CopyFromScreen(0,0,0,0,$i.Size);"
                                f"$i.Save('{path}')"], check=True, timeout=60)
            else:
                subprocess.run(["screencapture", "-x", str(path)], check=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as error:
            self.log("no picture:", error)

    # The machine
    def processes(self):
        """Everything of the app that runs: {pid: words}. On the Mac with its group, so what the engine
        started is found by that too; on Windows whatever runs from the voice folder counts as well."""
        if WINDOWS:
            text = subprocess.run(["powershell", "-NoProfile", "-Command",
                                   "Get-CimInstance Win32_Process | select ProcessId,ParentProcessId,Name,ExecutablePath | ConvertTo-Json -Compress"],
                                  capture_output=True, text=True, check=True).stdout
            every = json.loads(text)
            mine = [p for p in every if ENGINE in (p["Name"] or "") or str(VOICE).lower() in (p["ExecutablePath"] or "").lower()
                    or (p["ExecutablePath"] or "").lower() == str(self.exe).lower()]
            ids = {p["ProcessId"] for p in mine if ENGINE in p["Name"]}
            mine += [p for p in every if p["ParentProcessId"] in ids and p not in mine]
            return {p["ProcessId"]: p["Name"] for p in mine}
        text = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,pgid=,command="], capture_output=True, text=True, check=True).stdout
        rows = [line.split(None, 3) for line in text.splitlines()]
        groups = getattr(self, "groups", set())
        groups |= {row[2] for row in rows if ENGINE in row[3] and "drive.py" not in row[3]}
        self.groups = groups
        return {int(row[0]): f"group {row[2]}: {row[3][:200]}" for row in rows
                if row[2] in groups or str(self.exe) in row[3] and "drive.py" not in row[3] or "kill -9 0" in row[3]}

    def engine_runs(self):
        """Quick, for waiting on."""
        if WINDOWS:
            text = subprocess.run(["tasklist", "/fo", "csv", "/nh", "/fi", f"imagename eq {ENGINE}.exe"], capture_output=True, text=True).stdout
            return any(row and row[0].startswith(ENGINE) for row in csv.reader(io.StringIO(text)))
        return subprocess.run(["pgrep", "-f", ENGINE + " "], capture_output=True).returncode == 0 or \
            subprocess.run(["pgrep", "-x", ENGINE], capture_output=True).returncode == 0

    def staging(self):
        return [path.name for path in CLIPS.parent.glob(".generation-*")]

    def nothing_left(self, name, seconds=5, app=False):
        """`app`: the app itself has to be gone too."""
        began, left = time.time(), None
        while time.time() - began < seconds:
            left = self.processes()
            if not app:
                left = {pid: words for pid, words in left.items() if str(self.exe) not in words and words != self.exe.name}
            if not left:
                break
            time.sleep(0.2)
        self.check(name, not left, left or f"nothing found, {time.time() - began:.1f} s after")

    # The app
    def start(self):
        self.starts += 1
        for name in ("cmd.js", "result.json"):
            (self.hook / name).unlink(missing_ok=True)
        errors = self.out / f"app-stderr-{self.starts:02d}.txt"
        if WINDOWS:
            with open(errors, "wb") as file:
                self.process = subprocess.Popen([str(self.exe)], stdout=file, stderr=file, env={**os.environ, "SUPERVISOR_AUTOMATION": str(self.hook)})
        else:
            subprocess.run(["open", "-n", str(self.app), "--env", f"SUPERVISOR_AUTOMATION={self.hook}", "--stderr", str(errors)], check=True, timeout=60)

        def answers():
            try:
                return self.js("return document.readyState", 5) == "complete"
            except Failed:
                return False
        self.wait("the app to answer", answers, 90)
        if not WINDOWS:
            time.sleep(1)
            subprocess.run(["pkill", "-f", "universalAccessAuthWarn"])

        def voice_page():
            return self.js("const go = async (s) => { q(s)?.click(); await new Promise((r) => setTimeout(r, 400)); };"
                           "await go('[data-action=\"first-run-skip\"]'); await go('[data-tab=\"settings\"]');"
                           "await go('[data-action=\"open-voice-settings\"]'); return flat(q('.voice-tiles'))")
        self.log("voice page:", self.wait("the voice page", voice_page, 60, 1))

    def pid(self):
        for pid, words in self.processes().items():
            if str(self.exe) in words or words == self.exe.name:
                return pid
        return None

    def quit(self):
        """As a person quits: `--quit` on Windows, what the menu bar icon's Quit calls on the Mac."""
        if WINDOWS:
            subprocess.run([str(self.exe), "--quit"], timeout=30)
        else:
            part = self.hook / "cmd.part"
            part.write_text("window.__TAURI_INTERNALS__.invoke('automation_tray')", encoding="utf-8")
            part.replace(self.hook / "cmd.js")
        self.wait("the app to exit", lambda: not self.pid(), 30)

    def force_quit(self):
        os.kill(self.pid(), signal.SIGTERM if WINDOWS else signal.SIGKILL)  # TerminateProcess on Windows
        self.wait("the app to be gone", lambda: not self.pid(), 15, 0.1)

    def choose_voice(self):
        self.js("const c = [...document.querySelectorAll('.voice-card')].find((e) => /Hosted/.test(e.innerText)); if (!c) throw new Error('no voice'); c.click();"
                "await new Promise((r) => setTimeout(r, 800));")
        self.log("lines:", self.foot())

    def room(self):
        """Whether the app would make a line now. A refusal is read again for two minutes, as memory settles."""
        until = time.time() + 120
        while True:
            system = self.call("get_voice_backend_status")["system"]
            free, need, total = system["available_ram_bytes"], system["min_free_ram_bytes"], system["total_ram_bytes"]
            words = f"the app counts {free / GB:.2f} GB free of {total / GB:.2f} GB and asks for {need / GB:.0f}: {'enough' if system['has_enough_ram'] else 'REFUSED'}"
            self.log(words, "| read here:", {key: round(value / GB, 2) if value > 1 << 20 else value for key, value in machine().items()}
                     if not WINDOWS else f"{memory()[0] / GB:.2f} GB free")
            if system["has_enough_ram"] or time.time() > until:
                return system["has_enough_ram"], words
            time.sleep(10)

    def clips(self):
        return {path.name: path for path in CLIPS.glob("*.wav")} if CLIPS.exists() else {}

    def popup(self):
        self.press("open-model-info")
        time.sleep(0.6)
        return self.js("return flat(q('.voice-popup'))")

    def download(self, seconds):
        """Presses Download in the open popup and waits for the end."""
        self.press("download-model-pack")
        last, until = None, time.time() + seconds
        while time.time() < until:
            time.sleep(1)
            words = self.js("return flat(q('.busy-panel'))")
            status = self.call("get_voice_model_download")
            brief = re.sub(r"[\d.,]+", "#", str(words))
            if brief != last:
                last = brief
                self.log("download:", words, "|", status["phase"])
            if status["phase"] in ("complete", "error", "idle", "cancelled"):
                time.sleep(1)
                self.log("download ended:", status["phase"], status.get("message"))
                return status["phase"]
        raise Failed("the download did not end in time")

    def close_popups(self):
        self.js("for (const a of ['close-model-download', 'close-model-info']) { q(`[data-action=\"${a}\"]`)?.click(); await new Promise((r) => setTimeout(r, 300)); }")

    def first_line(self, count=1, seconds=600):
        """Starts the missing lines and comes back when `count` of them are there and the next is under way."""
        before, began, times = set(self.clips()), time.time(), []
        self.press("generate-missing")

        def landed():
            foot = self.foot() or ""
            if "Last line failed" in foot:
                raise Failed(foot)
            new = set(self.clips()) - before
            if len(new) > len(times):
                times.append(round(time.time() - began, 1))
            return len(new) >= count and new
        new = self.wait(f"{count} lines", landed, seconds, 0.5)
        self.log("lines there after", times, "s:", new)
        time.sleep(1)
        return new

    def sound(self, names):
        for name in names:
            with wave.open(str(self.clips()[name])) as file:
                rate, channels, width = file.getframerate(), file.getnchannels(), file.getsampwidth()
                samples = array.array("h", file.readframes(file.getnframes()))[::channels]
            seconds = len(samples) / rate
            step = rate // 50
            loud = [math.sqrt(sum(x * x for x in samples[i:i + step]) / step) > 32768 * 10 ** (-45 / 20) for i in range(0, len(samples) - step, step)]
            peak = 20 * math.log10(max(max(map(abs, samples)), 1) / 32768)
            voiced = sum(loud) / max(len(loud), 1)
            shutil.copy(self.clips()[name], self.out / name)
            self.check("the line has a sensible length and is not silent", width == 2 and 0.7 < seconds < 15 and peak > -20 and voiced > 0.3,
                       f"{name}: {seconds:.2f} s, peak {peak:.1f} dBFS, sound in {voiced:.0%} of it")

    def busy_now(self, what):
        """The search must find the engine while it works, or finding nothing later proves nothing."""
        found = self.processes()
        foot = self.foot()
        self.check(f"{what}: the engine is at work on a line", any(ENGINE in words for words in found.values()) and "done" in (foot or ""), f"{foot} | {found}")
        if not WINDOWS:
            self.check(f"{what}: the helper that ends the engine with the app is there", any("kill -9 0" in words for words in found.values()))

    # What is checked
    def setup(self):
        self.start()
        recordings = VOICE / "recordings"
        recordings.mkdir(parents=True, exist_ok=True)
        shutil.copy(RECORDING, recordings / "hosted.wav")
        self.call("save_voice_reference_from_path", input={"profile_id": "hosted_test", "display_name": "Hosted", "reference_audio_path": str(recordings / "hosted.wav")})
        self.log("before the engine:", self.popup())
        self.picture("not-installed")
        self.check("the engine downloads and unpacks through the page", self.download(1500) == "complete")
        self.picture("downloaded")
        self.close_popups()
        self.quit()
        self.start()
        self.choose_voice()

    def damaged(self):
        good = DAMAGED.stat().st_size
        with open(DAMAGED, "r+b") as file:
            file.write(bytes(4096))
        self.press("generate-missing")
        self.wait("the engine to start", self.engine_runs, 60, 0.1)
        self.wait("the engine to give up on the damaged file", lambda: not self.engine_runs(), 300, 0.1)
        during = self.foot()
        self.press("cancel-clip-queue")
        time.sleep(3)
        after = self.foot()
        self.check("Cancel while the files are checked stops it and deletes nothing",
                   "Stop after this line" in (during or "") and "damaged" not in after and "Stop" not in after and DAMAGED.exists(), f"during: {during} | after: {after}")
        self.press("generate-missing")
        row = "[...document.querySelectorAll('.line-row')].find((e) => /Failed/.test(e.textContent))"
        self.wait("the line to fail", lambda: self.js(f"return !!{row}"), 400)
        time.sleep(3)
        self.check("the damaged file is deleted", not DAMAGED.exists(), DAMAGED)
        tip = self.js(f"return {row}.querySelector('.is-bad').title")
        shown = self.js("q('.clips-foot').scrollIntoView({block: 'center'}); return document.body.innerText")
        words = "Part of the voice engine is damaged. Download it again, then press Generate."
        self.check("the page says what happened and what to do", words in shown, f"under the lines: {self.foot()} | only when hovering over Failed: {tip}")
        self.nothing_left("no engine is left after it")
        self.picture("damaged")
        offer = self.popup()
        wanted = f"{good / GB:.1f} GB" if good >= GB else f"{good / 2**20:.0f} MB"
        self.check("the page offers only the missing file's size", f"about {wanted}." in offer, f"{offer} | the file is {wanted}")
        self.picture("offer")
        self.check("the repair goes through the page", self.download(900) == "complete" and DAMAGED.stat().st_size == good)
        self.close_popups()
        self.js("q('.clips-foot').scrollIntoView({block: 'center'})")
        time.sleep(1)
        gone = self.js(f"return !{row}") and "damaged" not in self.js("return document.body.innerText")
        self.check("after the repair the page no longer says it is damaged", gone, self.foot())
        self.picture("repaired")
        size = self.popup()
        disk = sum(path.lstat().st_size for root in ("model_packs", "runtime") for path in (VOICE / root).rglob("*") if path.is_file() and not path.is_symlink())
        self.check("the page gives the size on disk", f"{disk / GB:.1f} GB on disk" in size, f"{size} | counted here: {disk:,} bytes, {disk / GB:.2f} GB; folders {[p.name for p in VOICE.iterdir()]}")
        self.picture("size")
        self.close_popups()

    def cancel(self):
        self.sound(self.first_line(3))
        self.busy_now("before Cancel")
        before = set(self.clips())
        self.press("cancel-clip-queue")
        self.nothing_left("Cancel in the middle of a line leaves no engine")
        time.sleep(2)
        self.check("Cancel keeps the finished line and adds none", set(self.clips()) == before and not self.staging(), f"{len(before)} lines, unfinished folders {self.staging()} | {self.foot()}")
        self.picture("cancelled")

    def quitting(self):
        self.sound(self.first_line())
        self.busy_now("before quitting")
        self.quit()
        self.nothing_left("quitting in the middle of a line leaves nothing", app=True)
        self.log("unfinished folder after quitting:", self.staging())
        self.start()
        self.choose_voice()
        self.check("the start after a quit clears the unfinished folder", not self.staging(), self.staging())

    def forced(self):
        self.sound(self.first_line())
        self.busy_now("before the force-quit")
        self.force_quit()
        self.nothing_left("a force-quit in the middle of a line leaves nothing", app=True)
        self.start()
        self.choose_voice()
        self.check("the next start clears the unfinished folder", not self.staging(), self.staging())

    def run(self, scenarios):
        try:
            self.setup()
            enough, words = self.room()
            if not enough:
                self.log("STOPPED: the app refuses to make a line here:", self.foot())
                self.results.append({"check": "enough memory to make a line", "passed": None, "detail": words})
                self.picture("no-memory")
                return
            for name in scenarios:
                self.log("==", name)
                enough, words = self.room()
                if not enough:
                    self.log("LEFT OUT, the app refuses:", self.foot())
                    self.results.append({"check": f"enough memory for {name}", "passed": None, "detail": words})
                    self.picture(f"no-memory-{name}")
                    continue
                try:
                    getattr(self, name)()
                except Exception:
                    self.check(f"{name} got to its end", False, traceback.format_exc())
                    self.picture(f"{name}-failed")
                    if self.pid():
                        self.force_quit()
                    self.start()
                    self.choose_voice()
        except Exception:
            self.check("the run got to its end", False, traceback.format_exc())
            self.picture("failed")
        finally:
            try:
                if self.pid():
                    self.quit()
                self.nothing_left("a normal quit at the end leaves nothing", app=True)
            except Exception as error:
                self.check("the app quits at the end", False, error)
            (self.out / "results.json").write_text(json.dumps(self.results, indent=1), encoding="utf-8")


if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        sys.exit("for GitHub's disposable machines only")
    driver = Driver(sys.argv[1], sys.argv[2])
    driver.run(sys.argv[3:])
    failed = [result["check"] for result in driver.results if result["passed"] is False]
    refused = [result["check"] for result in driver.results if result["passed"] is None]
    print(f"\n{len(driver.results)} checks, failed: {failed or 'none'}, refused for memory: {refused or 'none'}")
    sys.exit(1 if failed or not driver.results else 0)
