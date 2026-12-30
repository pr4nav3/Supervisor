"""Drives the real Supervisor.app on a disposable hosted Mac and checks what it does.

    python3 drive.py Supervisor.app OUT_DIR missing     the app without Accessibility
    python3 drive.py Supervisor.app OUT_DIR granted     the same build, with it

The app is a debug build, started by `open` as a user would start it, and steered through its
own automation hook (`start_automation` in src-tauri/src/lib.rs). What it did is read from three
places that do not trust each other: the app's state, the system's window list, and a picture.
Every check is written to OUT_DIR/results.json; any failure makes the exit code 1.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import grant

HERE = Path(__file__).resolve().parent
DATA = Path.home() / "Library/Application Support/app.supervisor.desktop"
CARD_WIDTH = 420
# The stand-in sites: reserved names, sent to this machine by /etc/hosts and served by a small
# web server. The browser really opens http://example.com/, and the app reads that from it.
DISTRACTION = "example.com"
WORK = "example.org"


class Failed(Exception):
    pass


class Mac:
    def __init__(self, app, out):
        self.app, self.out = Path(app).resolve(), Path(out).resolve()
        self.hook = self.out / "hook"
        self.hook.mkdir(parents=True, exist_ok=True)
        self.look_tool = self.out / "look"
        self.results = []
        self.shots = 0
        subprocess.run(
            ["clang", "-O", "-fobjc-arc", "-framework", "Cocoa", "-framework", "ApplicationServices",
             "-o", str(self.look_tool), str(HERE / "look.m")], check=True)

    # Reading and touching the machine
    def look(self, *words):
        done = subprocess.run([str(self.look_tool), *map(str, words)], capture_output=True, text=True, timeout=30, check=True)
        return json.loads(done.stdout) if done.stdout.strip() else None

    def shot(self, name):
        self.shots += 1
        path = self.out / f"{self.shots:02d}-{name}.png"
        subprocess.run(["screencapture", "-x", str(path)], timeout=30, check=True)
        return path.name

    def pid(self):
        found = subprocess.run(["pgrep", "-f", str(self.app / "Contents/MacOS")], capture_output=True, text=True).stdout.split()
        return int(found[0]) if found else None

    def windows(self):
        """Supervisor's windows as the system lists them, on the Space in view."""
        pid = self.pid()
        return [window for window in self.look("windows") if window["pid"] == pid and window["layer"] < 25]

    def card(self):
        """The reminder card, if the system says it is on screen and nothing is over it."""
        everything = [w for w in self.look("windows") if w["alpha"] > 0 and w["layer"] < 25]
        pid = self.pid()
        for index, window in enumerate(everything):
            if window["pid"] == pid and window["w"] == CARD_WIDTH:
                covered = [
                    other["app"] for other in everything[:index]
                    if other["x"] < window["x"] + window["w"] and window["x"] < other["x"] + other["w"]
                    and other["y"] < window["y"] + window["h"] and window["y"] < other["y"] + other["h"]
                ]
                return {**window, "covered_by": covered}
        return None

    # The app
    def start(self):
        if self.pid():
            raise Failed("Supervisor is already running")
        for name in ("cmd.js", "result.json"):
            (self.hook / name).unlink(missing_ok=True)
        subprocess.run(
            ["open", "-n", str(self.app), "--env", f"SUPERVISOR_AUTOMATION={self.hook}",
             "--stderr", str(self.out / "app-stderr.txt")], check=True, timeout=60)
        self.wait("the app to answer", lambda: self.js("return document.readyState") == "complete", 40)

    def stop(self):
        pid = self.pid()
        if pid:
            os.kill(pid, 15)
            self.wait("the app to quit", lambda: self.pid() is None, 20)

    def js(self, body, window="main", timeout=15):
        """Runs `body` in one of the app's pages and returns its value."""
        result = self.hook / "result.json"
        result.unlink(missing_ok=True)
        part = self.hook / "cmd.part"
        part.write_text(f"//window={window}\nconst invoke = window.__TAURI_INTERNALS__.invoke;\n{body}\n")
        part.rename(self.hook / "cmd.js")
        until = time.time() + timeout
        while time.time() < until:
            if result.exists():
                answer = json.loads(result.read_text())
                if "error" in answer:
                    raise Failed(f"in the page: {answer['error']}")
                return answer.get("ok")
            time.sleep(0.05)
        raise Failed(f"the page did not answer within {timeout} s")

    def press(self, action, window="main"):
        """Clicks the button a user would click, and fails if it is not there or disabled."""
        self.js(
            f"const b = document.querySelector('[data-action=\"{action}\"]');"
            f"if (!b) throw new Error('no {action} button');"
            f"if (b.disabled) throw new Error('{action} is disabled'); b.click();", window)

    def state(self):
        return self.js("return await invoke('get_session_snapshot')")

    def access(self):
        return self.js("return await invoke('get_capture_access')")

    # Waiting and judging
    def wait(self, what, ready, seconds):
        until, last = time.time() + seconds, None
        while time.time() < until:
            try:
                value = ready()
                if value:
                    return value
            except (Failed, subprocess.SubprocessError) as error:
                last = error
            time.sleep(0.5)
        raise Failed(f"waited {seconds} s for {what}" + (f" ({last})" if last else ""))

    def check(self, name, test):
        """Records one check. `test` returns details, or raises Failed / AssertionError."""
        started = time.time()
        try:
            detail, passed = test(), True
        except (Failed, AssertionError, subprocess.SubprocessError) as error:
            detail, passed = f"{type(error).__name__}: {error}", False
        entry = {"check": name, "passed": passed, "seconds": round(time.time() - started, 1), "detail": detail}
        entry["picture"] = self.shot(("ok-" if passed else "FAILED-") + name.replace(" ", "-"))
        self.results.append(entry)
        print(json.dumps(entry), flush=True)
        (self.out / "results.json").write_text(json.dumps(self.results, indent=1))
        return passed


def equal(got, wanted, what):
    if got != wanted:
        raise Failed(f"{what}: wanted {wanted!r}, got {got!r}")
    return got


def serve_stand_ins(mac):
    site = mac.out / "site"
    site.mkdir(exist_ok=True)
    (site / "index.html").write_text("<!doctype html><title>Stand-in page</title><h1>Stand-in page</h1><p>Served by this runner.")
    hosts = f"127.0.0.1 {DISTRACTION} {WORK}\\n"
    subprocess.run(["sudo", "sh", "-c", f"printf '{hosts}' >> /etc/hosts; dscacheutil -flushcache; killall -HUP mDNSResponder"], check=True)
    # Not -m http.server from the site folder: -I keeps Python from importing out of it.
    subprocess.Popen(["sudo", "python3", "-I", "-m", "http.server", "80", "--bind", "127.0.0.1", "--directory", str(site)],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    mac.wait("the stand-in site", lambda: "Stand-in" in subprocess.run(
        ["curl", "-s", f"http://{DISTRACTION}/"], capture_output=True, text=True).stdout, 15)


def start_session(mac, rules, goal="Check the Mac build"):
    mac.js(f"await invoke('update_rules', {{ rules: {json.dumps(rules)} }})")
    mac.js(f"await invoke('start_session', {{ input: {{ goal: {json.dumps(goal)}, duration_minutes: 15, "
           "strictness: 'strict', exceptions: [], source: 'mac check' } })")
    equal(mac.state()["status"], "active", "the session")


def end_session(mac):
    mac.js("await invoke('stop_session')")


def focus(mac):
    return (mac.state().get("current") or {}).get("focus") or {}


def card_over_app(mac, rules, bundle="com.apple.TextEdit"):
    """The card comes up over TextEdit, on top, with TextEdit still in front."""
    note = mac.out / "note.txt"
    note.write_text("A neutral document.\n")
    start_session(mac, rules)
    try:
        subprocess.run(["open", "-a", "TextEdit", str(note)], check=True, timeout=30)
        mac.wait("TextEdit in front", lambda: mac.look("front")["bundle"] == bundle, 20)
        card = mac.wait("the card on screen", mac.card, 45)
        equal(card["covered_by"], [], "windows over the card")
        text = mac.js("return document.querySelector('.interrupt-alert h2')?.textContent", "overlay")
        equal(text, "You opened TextEdit.", "the card's words")
        equal(mac.look("front")["bundle"], bundle, "the app in front")
        return card
    finally:
        mac.shot("card-over-app")
        end_session(mac)
        subprocess.run(["pkill", "-x", "TextEdit"])


def site_read(mac, browser):
    """The browser on the stand-in distraction: named, and counted. Only the address can name
    it: the page's title says nothing, and example.com is not a site the app knows by title."""
    start_session(mac, [{"target": "website", "value": DISTRACTION}])
    extra = ["--args", "--no-first-run", "--no-default-browser-check"] if browser == "Google Chrome" else []
    try:
        subprocess.run(["open", "-a", browser, f"http://{DISTRACTION}/", *extra], check=True, timeout=60)
        seen = mac.wait(f"{DISTRACTION} read in {browser}", lambda: (lambda f: f if f.get("activity", {}).get("key") == DISTRACTION else None)(focus(mac)), 40)
        equal(seen["distracting"], True, "counted as a distraction")
        return seen["activity"]
    finally:
        print("last focus:", json.dumps(focus(mac)), flush=True)
        mac.shot(f"site-{browser.replace(' ', '-')}")
        end_session(mac)
        subprocess.run(["pkill", "-x", browser])


def must_fail(test, because):
    """A control: the same check with the behaviour taken away has to come out red, and for the
    reason given; a check that broke for some other reason proves nothing."""
    def control():
        try:
            detail = test()
        except Failed as error:
            if because not in str(error):
                raise AssertionError(f"red for the wrong reason: {error}")
            return f"red, as it should be: {error}"
        raise AssertionError(f"the check passed with the behaviour taken away: {detail}")
    return control


def main():
    grant.refuse_unless_disposable()
    app, out, mode = sys.argv[1:]
    mac = Mac(app, out)
    text_edit = [{"target": "app", "value": "TextEdit"}]
    if mode == "granted":
        grant.grant(str(mac.app), "Accessibility")
    serve_stand_ins(mac)
    mac.start()
    mac.check("first launch opens Getting started", lambda: mac.wait(
        "the first run", lambda: mac.js("return document.querySelector('#first-run-title')?.textContent"), 15))
    wanted = "granted" if mode == "granted" else "missing"
    mac.check(f"accessibility is {wanted}", lambda: equal(
        mac.access()["permissions"]["accessibility"], wanted, "accessibility"))
    time.sleep(3)
    print("windows:", json.dumps(mac.look("windows")), flush=True)
    mac.js("document.querySelector('[data-action=\"first-run-skip\"]')?.click()")
    mac.check("card over an app", lambda: card_over_app(mac, text_edit))
    mac.check("control - no card for an app not on the list", must_fail(lambda: card_over_app(mac, []), "for the card on screen"))
    for browser in ("Safari", "Google Chrome"):
        read = lambda browser=browser: site_read(mac, browser)
        if mode == "granted":
            mac.check(f"site read by address in {browser}", read)
        else:
            mac.check(f"control - no permission, no site in {browser}", must_fail(read, f"for {DISTRACTION} read in"))
    mac.stop()
    return 0 if mac.results and all(entry["passed"] for entry in mac.results) else 1


if __name__ == "__main__":
    sys.exit(main())
