"""Drives the real Supervisor.app on a disposable hosted Mac and checks what it does.

    python3 drive.py Supervisor.app OUT_DIR missing|granted [scenario ...]

`missing` runs the app without the Accessibility permission, `granted` the same build with it.
The app is a debug build, started by `open` as a user would start it, and steered through its
own automation hook (`start_automation` in src-tauri/src/lib.rs). What it did is read from places
that do not trust each other: the app's state, its page, its history file, the system's window
list, and a picture. OUT_DIR gets log.txt (every step), steps/ (a picture and the state at each),
and results.json. Any failed check makes the exit code 1, and so does a run that checked nothing.
"""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
import traceback
from pathlib import Path

import grant

HERE = Path(__file__).resolve().parent
DATA = Path.home() / "Library/Application Support/app.supervisor.desktop"
IDENTIFIER = "app.supervisor.desktop"
MAIN_WIDTH = 920
CARD_WIDTH = 420
TIMER_WIDTH = 228
# A window layer from here up is the menu bar and system dialogs, not an app's window.
MENU_BAR_LAYER = 24
# The strict setting shows the card after 30 s on a distraction.
CARD_WAIT = 45
# The stand-in sites: reserved names, sent to this machine by /etc/hosts and served by a small
# web server. The browser really opens http://example.com/, and the app reads that from it.
DISTRACTION = "example.com"
WORK = "example.org"
STAGE = {"target": "app", "value": "Neutral"}
SITE = {"target": "website", "value": DISTRACTION}


# Every press and click the page gets from here on, with its place in a double click.
WRITE_CLICKS_DOWN = (
    "if (!window.driveClicks) for (const kind of ['mousedown', 'mouseup', 'click']) document.addEventListener(kind, (event) => "
    "window.driveClicks.push([kind, event.detail, event.target.closest?.('[data-action]')?.dataset.action ?? event.target.tagName]), true);"
    "window.driveClicks = [];")


class Failed(Exception):
    """The behaviour is not there. Anything else that goes wrong is a fault of the driver."""


class NotOnThisMac(Exception):
    """The Mac itself does not do what the check needs, so the app was not judged."""


def equal(got, wanted, what):
    if got != wanted:
        raise Failed(f"{what}: wanted {wanted!r}, got {got!r}")
    return got


def screen_size(mac):
    """The first display's, from its frame as AppKit prints it: {{0, 0}, {1024, 768}}."""
    return tuple(float(number) for number in re.findall(r"-?[\d.]+", mac.look("screens")[0]["frame"])[2:])


def overlaps(a, b):
    return a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"] and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]


class App:
    """Supervisor through its automation hook, whatever system it runs on."""

    def __init__(self, out):
        self.out = Path(out).resolve()
        self.hook = self.out / "hook"
        self.steps = self.out / "steps"
        for folder in (self.hook, self.steps):
            folder.mkdir(parents=True, exist_ok=True)
        self.results = []
        self.count = 0
        self.began = time.time()

    def log(self, *words):
        line = f"{time.time() - self.began:7.1f}s  " + " ".join(str(word) for word in words)
        print(line, flush=True)
        with open(self.out / "log.txt", "a", encoding="utf-8") as file:
            file.write(line + "\n")

    def js(self, body, window="main", timeout=15):
        """Runs `body` in one of the app's pages and returns its value."""
        result = self.hook / "result.json"
        result.unlink(missing_ok=True)
        part = self.hook / "cmd.part"
        part.write_text(f"//window={window}\nconst invoke = window.__TAURI_INTERNALS__.invoke;\n{body}\n", encoding="utf-8")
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
        raise Failed(f"the {window} page did not answer within {timeout} s")

    def call(self, command, **arguments):
        return self.js(f"return await invoke({json.dumps(command)}, {json.dumps(arguments)})")

    def press(self, action, window="main"):
        """Clicks the button a user would click, and fails if it is not there or is disabled."""
        self.js(
            f"const b = document.querySelector('[data-action=\"{action}\"]');"
            f"if (!b) throw new Error('no {action} button');"
            f"if (b.disabled) throw new Error('{action} is disabled'); b.click();", window)

    def text(self, selector, window="main"):
        return self.js(f"return document.querySelector({json.dumps(selector)})?.textContent?.trim() ?? null", window)

    def session(self):
        return self.call("get_session_snapshot")["current"]

    def focus(self):
        return (self.session() or {}).get("focus") or {}

    def start_session(self, *rules, minutes=15, goal="Check the Mac build"):
        self.call("update_rules", rules=list(rules))
        self.call("start_session", input={
            "goal": goal, "duration_minutes": minutes, "strictness": "strict", "exceptions": [], "source": "mac check"})
        # Started behind the page's back; coming into view is when it looks again by itself.
        self.js("document.dispatchEvent(new Event('visibilitychange'))")
        current = self.session()
        if not current:
            raise Failed("no session after starting one")
        return equal(current["status"], "active", "the session")

    def end_session(self):
        if self.session():
            self.call("stop_session")
            # The timer's page drops what belongs to a session when it sees there is none; one
            # started before it looked keeps the last one's card and hidden window
            # (`quick_restart`). A card has no Stop, so the card has to be gone too.
            self.wait("the timer's page without a session", lambda: self.js(
                "return !document.querySelector('[data-action=\"stop\"], .interrupt-alert')", "overlay"), 10)

    def attend(self):
        """Somebody is at the machine. Nobody touches a hosted one, and the app would say Away."""

    def wait(self, what, ready, seconds):
        until, last = time.time() + seconds, None
        while time.time() < until:
            self.attend()
            try:
                value = ready()
                if value:
                    return value
            except (Failed, subprocess.SubprocessError) as error:
                last = error
            time.sleep(0.5)
        raise Failed(f"waited {seconds} s for {what}" + (f" ({last})" if last else ""))

    # What each step leaves behind
    def picture(self, path):
        return None

    def surroundings(self):
        return {}

    def step(self, name):
        """A picture and everything known at this moment, numbered in order."""
        self.count += 1
        # GitHub refuses a whole upload over one name with any of these in it.
        stem = f"{self.count:02d}-" + re.sub(r'[\s/\\:*?"<>|]', "-", name)
        facts = {"step": name, "at": round(time.time() - self.began, 1)}
        for key, read in (("surroundings", self.surroundings), ("session", self.session),
                          ("timer_page", lambda: self.js("return document.body.innerText", "overlay", 3))):
            try:
                facts[key] = read()
            except Exception as error:  # a step's record must never be what fails the run
                facts[key] = f"{type(error).__name__}: {error}"
        try:
            facts["picture"] = self.picture(self.steps / f"{stem}.png")
        except Exception as error:
            facts["picture"] = f"{type(error).__name__}: {error}"
        (self.steps / f"{stem}.json").write_text(json.dumps(facts, indent=1), encoding="utf-8")
        self.log("step", stem)
        return stem

    def record(self, name, verdict, detail, step=None):
        self.results.append({"check": name, "verdict": verdict, "detail": detail, "step": step})
        self.log(verdict.upper(), name, "|", json.dumps(detail, default=str)[:2500])
        (self.out / "results.json").write_text(json.dumps(self.results, indent=1, default=str), encoding="utf-8")

    def check(self, name, test, after=lambda: None):
        """One check: `test` returns details, or raises Failed when the behaviour is not there.
        `after` tidies up once the picture is taken, so the picture shows what was judged."""
        try:
            detail, verdict = test(), "passed"
        except Failed as error:
            detail, verdict = str(error), "failed"
        except NotOnThisMac as error:
            detail, verdict = f"not tested: {error}", "noted"
        except Exception:
            detail, verdict = traceback.format_exc(limit=4), "broken"
        self.record(name, verdict, detail, self.step(f"{verdict} {name}"))
        after()
        return verdict == "passed"

    def control(self, name, test, because):
        """The same check with the behaviour taken away has to come out red, and for the reason
        given; a check that broke for some other reason proves nothing."""
        def turned_red():
            try:
                detail = test()
            except Failed as error:
                if because in str(error):
                    return f"red, as it should be: {error}"
                raise Failed(f"red for the wrong reason: {error}") from None
            raise Failed(f"still green with the behaviour taken away: {detail}")
        return self.check(f"control - {name}", turned_red)

    def note(self, name, detail):
        """Something seen that is not judged."""
        self.record(name, "noted", detail, self.step(f"noted {name}"))


class Mac(App):
    def __init__(self, app, out):
        super().__init__(out)
        self.app = Path(app).resolve()
        self.present, self.attended = True, 0
        self.look_tool = self.out / "look"
        subprocess.run(
            ["clang", "-O", "-fobjc-arc", "-framework", "Cocoa", "-framework", "ApplicationServices",
             "-o", str(self.look_tool), str(HERE / "look.m")], check=True)
        # A neutral app of our own, so a full-screen window is one we control.
        self.stage_app, self.other_app = self.out / "Neutral.app", self.out / "Other.app"
        self.typed = self.out / "typed.txt"
        for bundle in (self.stage_app, self.other_app):
            name, inside = bundle.stem, bundle / "Contents/MacOS"
            inside.mkdir(parents=True, exist_ok=True)
            (inside / name).write_bytes(self.look_tool.read_bytes())
            (inside / name).chmod(0o755)
            for key, value in {"CFBundleIdentifier": f"test.macdrive.{name.lower()}", "CFBundleExecutable": name,
                               "CFBundleName": name, "CFBundlePackageType": "APPL"}.items():
                subprocess.run(["/usr/libexec/PlistBuddy", "-c", f"Add :{key} string {value}",
                                str(bundle / "Contents/Info.plist")], check=True, capture_output=True)
            subprocess.run(["codesign", "--force", "--sign", "-", str(bundle)], check=True, capture_output=True)

    # Reading and touching the machine
    def look(self, *words):
        done = subprocess.run([str(self.look_tool), *map(str, words)], capture_output=True, text=True, timeout=30, check=True)
        return json.loads(done.stdout) if done.stdout.strip() else None

    def script(self, text):
        done = subprocess.run(["osascript", "-e", text], capture_output=True, text=True, timeout=30)
        if done.returncode:
            raise Failed(f"AppleScript: {done.stderr.strip()}")
        return done.stdout.strip()

    def picture(self, path):
        subprocess.run(["screencapture", "-x", str(path)], timeout=30, check=True)
        return path.name

    def surroundings(self):
        return {name: self.look(name) for name in ("front", "session", "windows", "held")}

    def front(self):
        return self.look("front")["app"]

    def pid(self):
        found = subprocess.run(["pgrep", "-f", str(self.app / "Contents/MacOS")], capture_output=True, text=True).stdout.split()
        return int(found[0]) if found else None

    def windows(self):
        """Every app's windows on the Space in view, front to back. The Dock is left out: on
        macOS 26 it owns a clear window over the whole screen."""
        return [w for w in self.look("windows") if w["alpha"] > 0 and w["layer"] < MENU_BAR_LAYER and w["app"] != "Dock"]

    def main_window(self):
        pid = self.pid()
        return next((w for w in self.windows() if w["pid"] == pid and w["w"] >= MAIN_WIDTH), None)

    def timer_window(self):
        """The timer window, which is also the reminder card, with whatever covers it."""
        pid, everything = self.pid(), self.windows()
        for index, window in enumerate(everything):
            # The main window on its way into the Dock is narrower than any card, and has another name.
            if window["pid"] == pid and 200 < window["w"] < MAIN_WIDTH:
                return {**window, "covered_by": [w["app"] for w in everything[:index] if overlaps(w, window)]}
        return None

    def attend(self):
        if self.present and time.time() - self.attended > 10:
            self.attended = time.time()
            # At the left edge, clear of the card, the timer and the Dock.
            self.look("move", 40 + int(self.attended) % 2, 400)

    # The app
    def start_session(self, *rules, **options):
        super().start_session(*rules, **options)
        self.attend()
        # Read from the system: with Supervisor itself in front the app has no focus state to ask.
        self.wait("input the app will count as somebody at the Mac", lambda: self.look("idle")["seconds"] < 60, 5)

    def start(self):
        if self.pid():
            raise RuntimeError("Supervisor is already running")
        for name in ("cmd.js", "result.json"):
            (self.hook / name).unlink(missing_ok=True)
        # A file for each start: `open` adds to one that is there, and the message of one launch
        # would count for the next.
        self.starts = getattr(self, "starts", 0) + 1
        self.stderr = self.out / f"app-stderr-{self.starts:02d}.txt"
        opened = time.time()
        subprocess.run(["open", "-n", str(self.app), "--env", f"SUPERVISOR_AUTOMATION={self.hook}",
                        "--stderr", str(self.stderr)], check=True, timeout=60)
        self.wait("the main window", self.main_window, 40)
        self.opened, self.shown_after = opened, round(time.time() - opened, 1)
        self.wait("the app to answer", lambda: self.js("return document.readyState") == "complete", 40)
        self.put_away_the_question()

    def put_away_the_question(self):
        """Without the permission macOS asks for it, in a window over everything that waits for an
        answer nobody here gives. Seen, it is put away; whatever is judged under it, `clear` refuses."""
        time.sleep(1)
        subprocess.run(["pkill", "-f", "universalAccessAuthWarn"])
        time.sleep(0.5)

    def skip_first_run(self):
        self.js("document.querySelector('[data-action=\"first-run-skip\"]')?.click()")

    def gone(self, seconds=20):
        self.wait("the app to exit", lambda: self.pid() is None, seconds)

    def stop(self):
        if pid := self.pid():
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass  # on its way out already
            self.gone()

    def last_session(self):
        """The newest session as the history file has it, read while the app is not running."""
        file = next(path for path in (DATA / "sessions-dev.db", DATA / "sessions.db") if path.exists())
        with sqlite3.connect(f"file:{file}?mode=ro", uri=True) as history:
            history.row_factory = sqlite3.Row
            row = dict(history.execute("SELECT * FROM session ORDER BY id DESC LIMIT 1").fetchone())
            row["span_seconds"] = history.execute("SELECT COALESCE(SUM(seconds), 0) FROM span WHERE session_id = ?", (row["id"],)).fetchone()[0]
        return row

    def first_frames(self, app, folder, act, seconds=8):
        """[ms after `act`, how much of it is one single colour] for each picture of `app`'s big window."""
        watcher = subprocess.Popen([str(self.look_tool), "frames", app, str(self.out / "frames" / folder), str(seconds)],
                                   stdout=subprocess.PIPE, text=True)
        time.sleep(0.5)
        began = time.time()
        act()
        seen = json.loads(watcher.communicate(timeout=seconds + 20)[0])
        if not seen:
            raise RuntimeError(f"not tested: no picture of {app}'s window in {seconds} s")
        return [(round((frame["at"] - began) * 1000), round(frame["one_colour"], 3)) for frame in seen]

    def click(self, action, page="overlay", hold=(), job="click"):
        """A real click, by the mouse, on a button of the main window or of the timer window (the card)."""
        point = self.where(action, page)
        self.look(job, *point, *hold)
        return point

    def where(self, action, page="overlay"):
        """The middle of that button on the screen."""
        window = self.main_window() if page == "main" else self.timer_window()
        if not window:
            raise Failed(f"no {page} window to click")
        at = self.js(
            WRITE_CLICKS_DOWN +
            f"const r = document.querySelector('[data-action=\"{action}\"]')?.getBoundingClientRect();"
            "if (!r) return null;"
            "return { x: r.x + r.width / 2, y: r.y + r.height / 2, right: r.right, bottom: r.bottom, w: innerWidth, h: innerHeight }", page)
        if not at:
            raise RuntimeError(f"not tested: the page has no {action} button")
        if at["right"] > window["w"] + 1 or at["bottom"] > at["h"] + 1:
            raise Failed(f"the {action} button is outside its window: {at} in {window}")
        # The page is laid out under the title bar.
        return window["x"] + at["x"], window["y"] + window["h"] - at["h"] + at["y"]


# The checks. Each takes the Mac and raises Failed when the behaviour is not there.

def open_stage(mac, *words):
    """Our own small app, the distraction of most scenarios: the same on every Mac, where TextEdit
    opens no window at all on some. Already running, it only comes to the front."""
    subprocess.run(["open", str(mac.stage_app), "--args", "stage", "Neutral window", "900", *words, str(mac.typed)], check=True, timeout=30)
    until = time.time() + 60
    while not (mac.front() == "Neutral" and any(w["app"] == "Neutral" for w in mac.windows())):
        if time.time() > until:
            raise RuntimeError("not tested: the neutral app opened no window in 60 s")
        time.sleep(1)


def watch_presses(mac):
    """From here on the card's page writes down what each reading of the session changes when it
    comes between a press and its release: those are the clicks a redraw could lose. Read where
    the answer arrives, so it is the same measure whatever the page then does with it."""
    mac.js("""
        window.drivePress = null;
        if (window.driveWatches) return;
        window.driveWatches = true;
        let last = null, down = 0, button = null;
        const read = ({ status, focus, metrics, exceptions, supervisor_in_front }) => ({
          status, state: focus?.state, distracting: focus?.distracting, interrupt: focus?.interrupt, should_nudge: focus?.should_nudge,
          app: focus?.activity?.key, nudges: metrics.nudges, allowed: exceptions.length, supervisor_in_front });
        const json = Response.prototype.json;
        Response.prototype.json = function () {
          return json.call(this).then((reply) => {
            if (reply && typeof reply === "object" && "current" in reply && "storage_notice" in reply) {
              const next = reply.current ? read(reply.current) : {};
              if (down) window.drivePress.readings.push({ after_ms: Math.round(performance.now() - down),
                changed: Object.keys(next).filter((name) => last && next[name] !== last[name]) });
              last = next;
            }
            return reply;
          });
        };
        window.addEventListener("pointerdown", (event) => {
          down = performance.now();
          button = event.target.closest?.("[data-action]");
          window.drivePress = { readings: [] };
        }, true);
        window.addEventListener("pointerup", () => {
          if (!down) return;
          Object.assign(window.drivePress, { held_ms: Math.round(performance.now() - down), button_replaced: !!button && !button.isConnected });
          down = 0;
        }, true);""", "overlay")


def the_press(mac):
    return mac.js("return window.drivePress", "overlay")


def clicked(mac, action, what, done):
    """`done` after one real click on the card's button; if not, what the page got of that click
    and whether a second one does it."""
    time.sleep(1)
    mac.click(action)
    try:
        return mac.wait(what, done, 5)
    except Failed as error:
        got = mac.js("return window.driveClicks", "overlay")
        try:
            mac.click(action)
            mac.wait(what, done, 5)
            second = "a second click did it"
        except Failed as again:
            second = f"nor did a second click: {again}"
        raise Failed(f"{error}; the page got {got}; {second}") from None


def close(*names):
    for name in names:
        subprocess.run(["pkill", "-x", name])
    # `open` right after would find the one still going away.
    time.sleep(1)


def page_fits(mac):
    """The timer window is the size of what its page drew, and all of it is on the screen. Smaller,
    the reminder is cut off; bigger, it was placed by the page's size and hangs off the edge."""
    page = mac.js(
        "const s = document.querySelector('.overlay-shell').getBoundingClientRect();"
        "return { needs: [Math.round(s.width), Math.ceil(s.height)], has: [innerWidth, innerHeight] }", "overlay")
    if any(abs(needs - has) > 3 for needs, has in zip(page["needs"], page["has"])):
        raise Failed(f"the window is not the size of its page: {page}, {mac.timer_window()}")
    window = mac.timer_window()
    if not window:
        raise Failed("the timer window went away")
    width, height = screen_size(mac)
    if window["x"] < 0 or window["y"] < 0 or window["x"] + window["w"] > width or window["y"] + window["h"] > height:
        raise Failed(f"part of the window is off the {width}x{height} screen: {window}")
    return page


def card_up(mac, name, seconds=CARD_WAIT):
    """The reminder for `name`: said by the app, on the screen, whole, centred, nothing over it."""
    try:
        mac.wait("the card on screen", lambda: mac.text(".interrupt-alert h2", "overlay") and mac.timer_window(), seconds)
    except Failed as error:
        held = [w for w in mac.look("windows", "all") if w["pid"] == mac.pid() and 200 < w["w"] < MAIN_WIDTH]
        raise Failed(f"{error}; the page says {mac.text('.interrupt-alert h2', 'overlay')!r}, its window is {held}") from None
    time.sleep(1)
    equal(mac.text(".interrupt-alert h2", "overlay"), f"You opened {name}.", "the card's words")
    window = mac.timer_window()
    equal(window["covered_by"], [], "windows over the card")
    page = page_fits(mac)
    equal(window["w"], CARD_WIDTH, "the card's width")
    return {"window": window, "page": page}


def launch(mac):
    def attended():
        before = mac.look("idle")["seconds"]
        mac.look("move", 40, 400)
        after = mac.look("idle")["seconds"]
        if after > 5:
            raise Failed(f"{after:.0f} s since the last input after moving the mouse; every session here would read Away")
        return {"seconds without input before": before, "after": after}
    mac.check("the harness can stand in for a person at the Mac", attended)
    def note_calls(name):
        """When the page began, counted from `open`, and what a build made for it printed of its calls."""
        began = mac.js("return performance.timeOrigin")
        mac.note(name, {"page began ms after open": round(began - mac.opened * 1000), "calls": [
            line[6:] for line in mac.stderr.read_text(errors="replace").splitlines() if line.startswith("probe ")][:45],
            "the page's own, by the same clock": mac.js(
                "return performance.getEntriesByType('mark').map((mark) => [mark.name, Math.round(performance.timeOrigin + mark.startTime)])")})

    def drawn(name):
        times = mac.js("const paint = performance.getEntriesByType('paint')[0]; const page = performance.getEntriesByType('navigation')[0];"
                       "return { page_ready_ms: Math.round(page?.domContentLoadedEventEnd ?? -1), first_paint_ms: Math.round(paint?.startTime ?? -1) }")
        times["shown after s"] = mac.shown_after
        fell_back = "did not draw in time" in mac.stderr.read_text(errors="replace")
        if fell_back and times["page_ready_ms"] > 2500:
            # The first launch on a cold Mac: the fallback is there for just that.
            return mac.note(f"{name}: not tested, the page itself took that long", times)

        def in_time():
            if fell_back:
                raise Failed(f"the launch fell back to its 3 s timer: {times}")
            return times
        mac.check(name, in_time)
    drawn("the main window is shown once its page has drawn")
    note_calls("the first launch, call by call")
    mac.check("the first launch opens Getting started", lambda: mac.wait(
        "Getting started", lambda: mac.text("#first-run-title"), 15))

    def walked():
        """Every page of it, a practice begun and ended, then the end."""
        pages = []
        while True:
            title = mac.wait("the next page", lambda: (lambda t: t if t and t not in pages else None)(mac.text("#first-run-title")), 10)
            pages.append(title)
            mac.step(f"Getting started, page {len(pages)}")
            if title == "Get caught once":
                break
            mac.press("first-run-next")
        mac.press("first-run-practice")
        mac.wait("the practice", mac.session, 10)
        mac.press("first-run-end-practice")
        mac.wait("the practice over", lambda: not mac.session(), 10)
        mac.press("first-run-skip")
        mac.wait("Getting started closed", lambda: not mac.text("#first-run-title"), 10)
        return pages
    mac.check("Getting started can be walked through", walked)

    def one_session():
        mac.start_session(goal="The first session")
        time.sleep(8)
        counted = mac.session()["metrics"]
        mac.step("the first session running")
        mac.end_session()
        equal(mac.call("get_history")[0]["goal"], "The first session", "the newest in History")
        return counted
    mac.check("a session runs and is kept in History", one_session)
    mac.stop()
    mac.start()
    drawn("so it is at a second launch, with everything in memory")
    note_calls("the second launch, call by call")


BLANK = 0.97
CLICK_TURNS = 4
HELD_TURNS = 3
FULL_TURNS = 6


def first_moments(mac):
    """How soon the main window comes up, and whether it is ever empty on the way."""
    def tells_blank():
        # The control: a window with nothing in it has to read as blank.
        seen = mac.first_frames("Neutral", "blank window", lambda: subprocess.run(
            ["open", "-n", str(mac.stage_app), "--args", "stage", " ", "4"], check=True, timeout=30), 5)
        if min(share for _, share in seen) < BLANK:
            raise Failed(f"an empty window did not read as blank: {[one for one in seen if one[1] < BLANK][:5]} of {len(seen)}")
        return f"{len(seen)} pictures, all blank"
    mac.check("an empty window reads as blank", tells_blank)
    close("Neutral")

    def never_blank():
        launches = []
        for turn in range(1, 9):
            mac.stop()
            seen = mac.first_frames("Supervisor", f"launch {turn}", mac.start)
            blank = [at for at, share in seen if share >= BLANK]
            launches.append({"on screen after ms": seen[0][0], "pictures": len(seen), "blank at ms": blank[:20],
                             "drawn after ms": next((at for at, share in seen if share < BLANK), None),
                             "fell back": "did not draw in time" in mac.stderr.read_text(errors="replace")})
        if any(launch["blank at ms"] for launch in launches):
            raise Failed(f"the window was up with nothing in it: {launches}")
        return launches
    mac.check("the main window is never empty as it opens", never_blank)

    # What a page out of sight gets: animation frames, and a short timer in time.
    mac.script('tell application "System Events" to set visible of (first process whose bundle identifier is '
               f'"{IDENTIFIER}") to false')
    mac.wait("Supervisor hidden", lambda: mac.main_window() is None, 10)
    time.sleep(2)
    mac.note("a page out of sight, over one second", mac.js(
        "let frames = 0; const count = () => { frames += 1; requestAnimationFrame(count); }; requestAnimationFrame(count);"
        "const began = performance.now(); await new Promise((done) => setTimeout(done, 50)); const timer = performance.now() - began;"
        "await new Promise((done) => setTimeout(done, 950)); return { hidden: document.hidden, frames, timer_of_50_took_ms: Math.round(timer) }"))
    subprocess.run(["open", str(mac.app)], check=True, timeout=30)


def starts(mac):
    """Where the time goes at each start, for the build that says so (mac-timed): by turns with and
    without the page's 50 ms timer, so both are measured on one Mac under the same load."""
    machine = {"runner": os.environ.get("RUNNER_NAME"), "about": subprocess.run(
        ["sysctl", "-n", "kern.hostname", "hw.model", "hw.ncpu", "hw.memsize", "kern.boottime", "kern.osproductversion"],
        capture_output=True, text=True).stdout.split("\n")}

    def load():
        busy = subprocess.run(["ps", "-Aceo", "pcpu,comm", "-r"], capture_output=True, text=True).stdout.splitlines()[1:]
        return {"one minute": round(os.getloadavg()[0], 1), "cpu % now": round(sum(float(line.split()[0]) for line in busy)),
                "busiest": [" ".join(line.split()) for line in busy[:4]]}

    def one(turn):
        timer = turn % 2 == 1
        mac.js(f"localStorage.setItem('no launch timer', '{'' if timer else 1}')")
        time.sleep(3)  # WebKit writes it to disk a little later
        mac.stop()
        time.sleep(3)
        before = load()
        mac.start()
        time.sleep(4)  # past the 3 s fallback
        if (mac.js("return localStorage.getItem('no launch timer')") == "") != timer:
            raise RuntimeError("not tested: the switch for the timer did not last until this start")
        clock = {"page began": mac.js("return performance.timeOrigin")}
        for name, at in mac.js("return performance.getEntriesByType('mark').map((mark) => [mark.name, performance.timeOrigin + mark.startTime])"):
            clock.setdefault(name, at)
        for at, name in re.findall(r"^probe \d+ at (\d+) (.+)$", mac.stderr.read_text(errors="replace"), re.M):
            if name.startswith(("main ", "shown ", "the app is", "get_")):
                clock.setdefault(name, int(at))
        times = dict(sorted(((name, round(at - mac.opened * 1000)) for name, at in clock.items()), key=lambda one: one[1]))
        row = {"start": turn, "50 ms timer": timer, "ms after open": times, "load before": before, "load after": load()}
        mac.log("start", json.dumps(row))
        missing = [name for name in ("snapshot in", "trends in", "voice status in", "drawn", "main window_painted") if name not in times]
        shown = [name for name in times if name.startswith("shown ")]
        if missing or len(shown) != 1 or ("timer came" in times) != timer:
            raise Failed(f"the times are not all there, missing {missing}, shown {shown}: {row}")
        return row
    mac.note("the machine these starts are from", machine)
    for turn in range(1, 13):
        mac.check(f"the times of start {turn} of 12 were read", lambda: one(turn))


def permission(mac):
    wanted = "granted" if mac.granted else "missing"
    mac.check(f"the app says Accessibility is {wanted}", lambda: equal(
        mac.call("get_capture_access")["permissions"]["accessibility"], wanted, "accessibility"))
    if not mac.granted:
        time.sleep(4)
        mac.note("what a missing permission looks like", {"windows": mac.look("windows")})


def corner_timer(mac):
    def shown():
        mac.start_session()
        window = mac.wait("the session timer on screen", mac.timer_window, 15)
        time.sleep(1)
        return {"window": window, "page": page_fits(mac)}
    mac.check("the session timer is on screen, whole", shown)

    def dragged():
        """Against an ordinary window: the same drag has to move both the same way. macOS holds a
        window at the edge of another, so nothing of ours or another's stands in either's way."""
        mac.script(f'tell application "System Events" to tell (first process whose bundle identifier is "{IDENTIFIER}") '
                   'to set value of attribute "AXMinimized" of (first window whose name is "Supervisor") to true')
        mac.wait("the main window out of the way", lambda: mac.main_window() is None, 10)
        time.sleep(2)
        moved = {}
        def pull(name, window, by):
            before = window()
            x, y = before["x"] + before["w"] / 2, before["y"] + 12
            pointer = mac.look("drag", x, y, x + by[0], y + by[1])
            time.sleep(3)
            after = window()
            moved[name] = {"pointer": [round(pointer["to"][i] - pointer["from"][i]) for i in (0, 1)], "window": [after["x"] - before["x"], after["y"] - before["y"]]}
        pull("the timer", mac.timer_window, (-300, 200))
        open_stage(mac)
        pull("Neutral", lambda: next(w for w in mac.windows() if w["app"] == "Neutral"), (150, -90))
        bring_forward(mac)
        # macOS lets go of the first few points of a drag; how many, the ordinary window says.
        short = {name: [abs(m["pointer"][i]) - abs(m["window"][i]) for i in (0, 1)] for name, m in moved.items()}
        if any(abs(short["the timer"][i] - short["Neutral"][i]) > 5 for i in (0, 1)):
            raise Failed(f"the timer follows the pointer otherwise than an ordinary window: {moved}")
        return moved
    mac.check("the session timer can be moved by its title bar", dragged)
    mac.end_session()
    close("Neutral")
    mac.check("the session timer goes when the session ends", lambda: mac.wait(
        "no timer window", lambda: mac.timer_window() is None, 10))


def permission_changes(mac):
    """The same app, still running, as its row in the system's list comes and goes: the row is
    what gives it the permission, and nothing the tests or this script are allowed to do."""
    def says(wanted):
        return mac.wait(f"Accessibility to read {wanted}", lambda: mac.call(
            "get_capture_access")["permissions"]["accessibility"] == wanted, 20)

    def noticed():
        return mac.wait("the Accessibility notice", lambda: "Accessibility" in (mac.text(".notice-access") or ""), 10)

    def changed(change, wanted):
        """Beside Supervisor runs a bare app that asks once a second whether it is allowed: if that
        one is not told either while it runs, the wait is the system's and not Supervisor's."""
        told = mac.out / "bare-app.json"
        told.unlink(missing_ok=True)
        subprocess.run(["open", "-n", str(mac.stage_app), "--args", "trusted-watch", str(told), "45", str(int(wanted == "granted"))], check=True, timeout=30)
        time.sleep(3)
        change(str(mac.stage_app), "Accessibility")
        change(str(mac.app), "Accessibility")
        # A row written by hand is announced to nobody; this is what running apps listen for.
        mac.look("announce", "com.apple.accessibility.api")
        mac.put_away_the_question()
        started = time.time()
        try:
            says(wanted)
        except Failed:
            bare = mac.wait("the bare app's answer", lambda: json.loads(told.read_text()) if told.exists() else None, 45)
            mac.stop()
            mac.start()
            says(wanted)
            words = f"Supervisor saw the change only when started again; the bare app, running all along, says {bare}"
            raise (Failed if bare["accessibility"] == (wanted == "granted") else NotOnThisMac)(words)
        return f"without a restart, within {time.time() - started:.1f} s"

    def back():
        """The page asks again when its window comes back to the front, as from System Settings."""
        open_stage(mac)
        bring_forward(mac)

    def taken_away():
        how = changed(grant.revoke, "missing")
        mac.note("what the session says with the permission gone, before its window comes back", mac.text(".notice-access"))
        back()
        noticed()
        return how

    def given():
        noticed()  # or there is nothing to go away
        how = changed(grant.grant, "granted")
        back()
        mac.wait("the notice gone", lambda: mac.text(".notice-access") is None, 10)
        return how

    mac.start_session()
    # The notice stands on the session's page, and the last session's report may lie over it.
    mac.js("document.querySelector('[data-action=\"close-session-over\"]')?.click(); document.querySelector('[data-tab=\"session\"]').click()")
    mac.wait("the session's page", lambda: mac.text('[data-action="pause"]') and not mac.text("#session-over-title"), 5)
    if mac.granted:
        grant.grant(str(mac.stage_app), "Accessibility")
        mac.check("the permission taken away during a session is said once the window comes back to the front", taken_away)
        mac.check("and given back, the notice goes once the window comes back to the front", given,
                  lambda: grant.grant(str(mac.app), "Accessibility"))
    else:
        mac.check("the permission given during a session, the notice goes once the window comes back to the front", given)
        # Left as this run found it, and started again: a running app may go on reading "granted".
        grant.revoke(str(mac.app), "Accessibility")
        mac.stop()
        mac.start()
        says("missing")
    mac.end_session()
    close("Neutral")


def card_over_an_app(mac):
    def over(*rules):
        mac.start_session(*rules)
        open_stage(mac)
        card = card_up(mac, "Neutral")
        equal(mac.front(), "Neutral", "the app in front")
        return card

    def keyboard_kept():
        for key in (7, 16, 6):  # x, y, z
            mac.look("key", key)
        return mac.wait("the typing", lambda: "xyz" in (mac.typed.read_text() if mac.typed.exists() else ""), 8)

    if mac.check("a reminder card over an app", lambda: over(STAGE)):
        mac.check("typing still reaches the app under the card", keyboard_kept)
    mac.end_session()
    close("Neutral")

    def comes_back():
        """Back to my task, and the person stays: the next reminder has its card too."""
        over(STAGE)
        clicked(mac, "dismiss-distraction", "the card gone", lambda: mac.text(".interrupt-alert h2", "overlay") is None)
        gone = time.time()
        mac.wait("Neutral in front again", lambda: mac.front() == "Neutral", 5)
        time.sleep(20)
        if mac.text(".interrupt-alert h2", "overlay"):
            raise Failed("the card came back at once, not with the next reminder")
        card_up(mac, "Neutral", 200)
        return f"back after {time.time() - gone:.0f} s, reminders so far: {mac.session()['metrics'].get('nudges')}"
    mac.check("after Back to my task the card comes back with the next reminder, for who stays", comes_back)
    mac.end_session()
    close("Neutral")

    def never_in_the_corner():
        mac.start_session(STAGE)
        # Whether the page holds the card, and how wide the window is, every few milliseconds:
        # animation frames hardly run in this window.
        mac.js("window.driveFrames = []; setInterval(() => window.driveFrames.push([!!document.querySelector("
               "'.overlay-interrupt'), innerWidth]), 8);", "overlay")
        open_stage(mac)
        mac.wait("the card on screen", lambda: mac.text(".interrupt-alert h2", "overlay"), CARD_WAIT)
        time.sleep(2)
        widths = [width for card, width in mac.js("return window.driveFrames.splice(0)", "overlay") if card]
        if len(widths) < 20 or abs(widths[-1] - CARD_WIDTH) > 3:
            raise RuntimeError(f"not tested: {len(widths)} looks at the card, the window {widths[-1:]} wide at the end, {CARD_WIDTH} expected")
        early = [width for width in widths if abs(width - CARD_WIDTH) > 3]
        # Under three looks is under one drawn frame (16 ms).
        if len(early) > 2:
            raise Failed(f"at {len(early)} of {len(widths)} looks the card was in a window {early[0]} wide")
        return f"{len(widths)} looks 8 ms apart, {len(early)} of them at another width than {CARD_WIDTH}"
    mac.check("the card is never drawn in the corner window first", never_in_the_corner)
    mac.end_session()
    close("Neutral")
    mac.control("no card for an app that is not on the list", over, "for the card on screen")
    mac.end_session()
    close("Neutral")


def in_front(mac):
    """Whose time it is now, as the app counts it."""
    return ((mac.focus().get("activity") or {}).get("key") or "").lower()


def report(mac):
    """The newest session's seconds by app, from the report a user opens, and its number."""
    newest = mac.call("get_history")[0]["id"]
    seconds = {}
    for app in mac.call("get_session_report", id=newest)["apps"]:
        seconds[app["key"].lower()] = seconds.get(app["key"].lower(), 0) + app["seconds"]
    return newest, seconds


def unseen_site(mac):
    """Without Accessibility a website on the list is open and the app can't tell: the timer says
    so instead of On task, only over a browser, and the time still counts as work."""
    if mac.granted:
        mac.note("a site that can't be told", "not tested: this drive has the permission")
        return
    serve_stand_ins(mac)
    unseen = {"heading": "Can't see site", "under it": "Allow Accessibility.", "colour": "state-suspicious"}
    on_task = {"heading": "On task", "under it": "Check the Mac build", "colour": "state-focused"}

    def label(wanted):
        def said():
            return mac.js("const slab = document.querySelector('.overlay-slab'), words = (tag) => slab?.querySelector(tag)?.textContent.trim();"
                          "return { heading: words('h2'), 'under it': words('p'), colour: [...slab?.classList ?? []].find((name) => /^state-(?!slab)/.test(name)) }", "overlay")
        try:
            mac.wait("the timer's words", lambda: said() == wanted, 15)
        except Failed:
            raise Failed(f"the timer says {said()}, wanted {wanted}") from None
        # Long enough to count for something in the report.
        stay(mac, 12)
        return {"the timer": equal(said(), wanted, "the timer 12 s later"), "the app counts": (mac.focus().get("activity") or {}).get("key"), "as": mac.focus().get("state")}

    def safari():
        subprocess.run(["open", "-a", "Safari", f"http://{DISTRACTION}/"], check=True, timeout=60)
        mac.wait("Safari in front", lambda: mac.front() == "Safari", 40)

    def over(go, wanted):
        def test():
            go()
            return label(wanted)
        return test

    def counted():
        mac.end_session()
        newest = mac.call("get_history")[0]["id"]
        whole = mac.call("get_session_report", id=newest)
        seen = {name: whole[name] for name in ("focus_percent", "nudge_count")}
        equal(seen, {"focus_percent": 100, "nudge_count": 0}, "what the report says")
        seconds = {app["key"].lower(): app["seconds"] for app in whole["apps"]}
        if seconds.get("other-websites", 0) < 20 or seconds.get("neutral", 0) < 10:
            raise Failed(f"the report's time by app: {seconds}")
        return {**seen, "seconds by app": seconds}

    mac.start_session(SITE)
    mac.check("over a website the timer says it can't see the site", over(safari, unseen))
    mac.check("over another app it says On task", over(lambda: open_stage(mac), on_task))
    mac.check("over the website again it can't see the site", over(safari, unseen))
    mac.check("the report counts all of it as work, without a reminder", counted)

    # Hosted Macs tell no running app that its permission changed, so the app is started again.
    mac.stop()
    grant.grant(str(mac.app), "Accessibility")
    mac.start()
    mac.start_session()
    mac.check("with the permission given the timer says On task over the website", over(safari, on_task))
    mac.end_session()
    close("Neutral", "Safari")
    mac.stop()
    grant.revoke(str(mac.app), "Accessibility")
    mac.start()


def closed_window(mac):
    """Audit B16. The app stays in front with no window: once its last one is gone the time is
    the desktop's, which is Finder's."""
    def gone(name, key):
        mac.look("key", key, "cmd")
        mac.wait("its window gone", lambda: all(w["app"] != "Neutral" for w in mac.windows()), 8)
        at = time.time()
        equal(mac.front(), "Neutral", "the app in front with no window")
        mac.step(f"the window {name}")
        mac.wait("the time to be Finder's", lambda: in_front(mac) == "finder", 10)
        return round(time.time() - at, 1)

    def counted(name, key):
        def test():
            mac.start_session(STAGE)
            open_stage(mac)
            mac.wait("Neutral counted as a distraction", lambda: mac.focus().get("distracting"), 10)
            after = gone(name, key)
            until = time.time() + CARD_WAIT
            while time.time() < until:
                mac.attend()
                if mac.text(".interrupt-alert h2", "overlay"):
                    raise Failed(f"a window that was {name} still brought a reminder card")
                time.sleep(2)
            equal(in_front(mac), "finder", "whose time it is")
            mac.end_session()
            seconds = report(mac)[1]
            if seconds.get("finder", 0) < CARD_WAIT - 10 or seconds.get("neutral", 0) > 30:
                raise Failed(f"the report counts {seconds}")
            return {"Finder's after s": after, "report": seconds}
        return test
    for name, key in (("closed", 13), ("minimized", 46)):
        mac.check(f"a distraction whose window was {name} stops counting", counted(name, key))
        mac.end_session()
        close("Neutral")

    def nobody_asked():
        # Neutral is on no list here, so it is asked about: the control that the question works.
        mac.start_session()
        open_stage(mac)
        mac.wait("Neutral counted", lambda: in_front(mac) == "neutral", 10)
        stay(mac, 130)
        gone("minimized", 46)
        stay(mac, 130)
        mac.end_session()
        newest, seconds = report(mac)
        if min(seconds.get("finder", 0), seconds.get("neutral", 0)) < 120:
            raise RuntimeError(f"not tested: under two minutes of one of them, {seconds}")
        asked = [app["key"].lower() for app in mac.call("review_candidates", id=newest)]
        return equal(asked, ["neutral"], "what the end of the session asks about")
    mac.check("the end of a session does not ask about Finder", nobody_asked)
    mac.end_session()
    close("Neutral")


def stay(mac, seconds):
    until = time.time() + seconds
    while time.time() < until:
        mac.attend()
        time.sleep(2)


def desktop_clicked(mac):
    """Audit B16, what must stay: with its window still in view the app the user came from keeps
    the time, and going from app to app gives the desktop none."""
    def stage_window():
        return next((w for w in mac.windows() if w["app"] == "Neutral"), None)

    def click_the_desktop():
        open_stage(mac)
        mac.wait("Neutral counted as a distraction", lambda: mac.focus().get("distracting"), 10)
        before = stage_window()
        mac.look("click", 40, 300)
        try:
            mac.wait("the desktop in front", lambda: mac.front() == "Finder", 5)
        except Failed as error:
            raise RuntimeError(f"not tested: {error}; under the windows: {mac.look('desktop')}") from None
        time.sleep(2)
        after = stage_window()
        mac.step("the desktop clicked")
        return bool(after) and (before["x"], before["y"]) == (after["x"], after["y"])

    def windows_stay(on):
        # The setting "Click wallpaper to show desktop", which moves every window aside.
        subprocess.run(["defaults", "write", "com.apple.WindowManager", "EnableStandardClickToShowDesktop", "-bool", "false" if on else "true"], check=True)
        time.sleep(1)

    def finder_in_front():
        """The same without the click: Finder in front, no window of its own, the distraction in view."""
        mac.start_session(STAGE)
        open_stage(mac)
        mac.wait("Neutral counted as a distraction", lambda: mac.focus().get("distracting"), 10)
        mac.script('tell application "Finder" to activate')
        mac.wait("Finder in front", lambda: mac.front() == "Finder", 5)
        if any(w["app"] == "Finder" for w in mac.windows()) or not stage_window():
            raise RuntimeError("not tested: Finder has a window, or the distraction has none")
        for _ in range(8):
            time.sleep(1)
            equal(in_front(mac), "neutral", "whose time it is with the window in view")
        return equal(mac.focus()["distracting"], True, "still a distraction")
    mac.check("a distraction still in view keeps counting with Finder in front", finder_in_front)
    mac.end_session()

    def still_counts():
        mac.start_session(STAGE)
        windows_stay(True)
        if not click_the_desktop():
            raise RuntimeError("not tested: the click moved the windows aside")
        for _ in range(8):
            time.sleep(1)
            equal(in_front(mac), "neutral", "whose time it is with the window in view")
        return equal(mac.focus()["distracting"], True, "still a distraction")
    mac.check("a distraction still in view keeps counting after a click on the desktop", still_counts)
    mac.end_session()

    def moved_aside():
        mac.start_session(STAGE)
        windows_stay(False)
        in_place = click_the_desktop()
        time.sleep(8)
        return {"windows stayed": in_place, "window now": stage_window(), "whose time": in_front(mac)}
    try:
        mac.note("a click on the desktop that moves the windows aside, as macOS is set at first", moved_aside())
    except RuntimeError as error:
        mac.note("a click on the desktop that moves the windows aside, as macOS is set at first", str(error))
    windows_stay(True)
    mac.end_session()

    def switching():
        mac.start_session(STAGE)
        open_stage(mac)
        subprocess.run(["open", "-a", "Safari"], check=True, timeout=30)
        mac.wait("Safari in front", lambda: mac.front() == "Safari", 20)
        for turn in range(24):
            subprocess.run(["open", "-a", "Safari"] if turn % 2 else ["open", str(mac.stage_app)], check=True, timeout=30)
            time.sleep(0.8)
            mac.attend()
        mac.end_session()
        seconds = report(mac)[1]
        if len(seconds) < 2:
            raise RuntimeError(f"not tested: the report has one app, {seconds}")
        if "finder" in seconds:
            raise Failed(f"the report gives Finder time it never had: {seconds}")
        return seconds
    mac.check("going quickly from app to app gives Finder no time", switching)
    mac.end_session()
    close("Neutral", "Safari")


def history_off(app):
    """Audit B12. The history file can't be opened: a folder stands in its place. The list and
    the Accessibility check must not go with it. Runs on any system with the real app."""
    file, aside = DATA / "sessions-dev.db", DATA / "drive-aside"
    app.stop()
    aside.mkdir()
    for part in DATA.glob("sessions-dev.db*"):
        part.rename(aside / part.name)
    file.mkdir()
    try:
        app.start()
        app.check("the app says history is off", lambda: app.wait("the notice", lambda: app.call(
            "get_session_snapshot")["storage_notice"]["kind"] == "off", 10))
        app.press("open-preflight")

        def listed():
            shown = re.search(r"(\d+) on the list", app.wait("the start screen", lambda: app.text(".preflight-panel"), 5))
            return equal(int(shown.group(1)), len(app.call("get_rules")), "distractions on the start screen")
        app.check("with history off the start screen still counts the distractions", listed)
        if not app.granted:
            app.check("with history off a missing permission is still said", lambda: app.wait(
                "the Accessibility notice", lambda: "Accessibility" in (app.text(".notice-access") or ""), 10))
    finally:
        app.stop()
        file.rmdir()
        for part in aside.iterdir():
            part.rename(DATA / part.name)
        aside.rmdir()


def quits_asked(app, ask):
    """How many times one press of Quit reaches the page."""
    # One listener a page: a second would count every question twice.
    app.js("if (window.driveQuits === undefined) await invoke('plugin:event|listen', { event: 'quit-requested', target: { kind: 'Any' }, "
           "handler: window.__TAURI_INTERNALS__.transformCallback(() => { window.driveQuits += 1; }) }); window.driveQuits = 0;")
    ask()
    app.wait("the quit question", lambda: app.js("return window.driveQuits") > 0, 8)
    time.sleep(1)
    return app.js("return window.driveQuits")


def card_buttons(mac):
    def press(action, what, done):
        def test():
            mac.start_session(STAGE)
            open_stage(mac)
            watch_presses(mac)
            mac.wait("the card", lambda: mac.text(".interrupt-alert h2", "overlay"), CARD_WAIT)
            still_in_front()
            mac.typed.unlink(missing_ok=True)
            clicked(mac, action, what, done)
        return test

    def still_in_front():
        # Nothing here brings it forward again: what is in front is what the click left there.
        equal(mac.front(), "Neutral", "the app in front after the click")
        # The app can stay in front while a window of ours comes over its window.
        order = [w["app"] for w in mac.windows() if w["app"] == "Neutral" or (w["pid"] == mac.pid() and w["w"] >= MAIN_WIDTH)]
        return equal(order, ["Neutral", "Supervisor"], "the windows after the click, the top one first")

    def keyboard_kept():
        mac.look("key", 7)  # x
        return mac.wait("the letter typed", lambda: mac.typed.exists() and "x" in mac.typed.read_text(), 5)

    def allowed():
        open_stage(mac)
        mac.wait("Neutral no longer a distraction", lambda: mac.focus().get("distracting") is False, 10)
        return mac.session()["exceptions"]

    def in_the_main_window():
        # The control: the same click where nothing about the window is special.
        bring_forward(mac)
        if mac.text(".preflight-panel"):
            raise RuntimeError("not tested: the start screen was already open")
        # "Session done." lies over the page a moment after a session: closed by a real click on its
        # own button, as a person has to. A click by script on the tab goes through behind it.
        closed = False
        try:
            mac.wait("Session done.", lambda: mac.text("#session-over-title"), 4)
            mac.click("close-session-over", "main")
            mac.wait("that box closed", lambda: mac.text("#session-over-title") is None, 5)
            closed = True
        except Failed as error:
            if mac.text("#session-over-title"):
                raise Failed(f"Session done. stays up: {error}") from None
        mac.js("document.querySelector('[data-tab=\"session\"]').click()")
        time.sleep(1)
        mac.click("open-preflight", "main")
        try:
            mac.wait("the start screen", lambda: mac.text(".preflight-panel"), 5)
        except Failed as error:
            lies_over = mac.js("const r = document.querySelector('[data-action=\"open-preflight\"]')?.getBoundingClientRect();"
                               "const top = r && document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2); return top ? [top.tagName, top.className] : null")
            raise Failed(f"{error}; the page got {mac.js('return window.driveClicks')}, at the button now {lies_over}, Session done. closed first: {closed}") from None
        return "with Session done. closed first" if closed else "no box in the way"
    # Closed again: a session begun by command would leave it standing, which no person can do.
    mac.check("a real click works in the main window", in_the_main_window, lambda: mac.press("close-preflight"))

    # Several times over: the card made as an ordinary window left the app in front once in three.
    for turn in range(1, CLICK_TURNS + 1):
        for button, test in (
                ("Back to my task", press("dismiss-distraction", "the card gone", lambda: mac.text(".interrupt-alert h2", "overlay") is None)),
                ("Allow once", press("allow-session", "Neutral allowed", lambda: mac.session()["exceptions"]))):
            time_of = f"{button}, {turn} of {CLICK_TURNS}"
            if mac.check(f"a real click on {time_of}, is taken", test):
                mac.check(f"the app underneath is still in front after {time_of}", still_in_front)
                mac.check(f"typing goes on in the app underneath after {time_of}", keyboard_kept)
                if button == "Allow once":
                    mac.check(f"the app is allowed after {time_of}", allowed)
            mac.note(f"what reached the page during the press on {time_of}", the_press(mac))
            mac.end_session()
            close("Neutral")


def double_click(mac):
    """Two quick clicks on a card's button. The first takes the card away; the second must not press
    what lay behind it: our own small app, which writes down every press it gets, or our own main
    window, which takes a click without being in front and has the session's buttons in its middle."""
    presses = Path(f"{mac.typed}.clicks")

    def app_got():
        return presses.read_text().split() if presses.exists() else []

    def main_got():
        return [press for press in mac.js("return window.driveClicks") if press[0] == "mousedown"]

    def behind(place):
        """The window the second press would meet, and how to read the presses it got."""
        if place == "the app":
            open_stage(mac)
            return lambda: next(w for w in mac.windows() if w["app"] == "Neutral"), app_got
        # What the last check's session left: "Session done." lies over the buttons a person has there.
        mac.js("document.querySelector('[data-action=\"close-session-over\"]')?.click(); document.querySelector('[data-tab=\"session\"]').click()")
        mac.wait("the session's buttons in the main window", lambda: mac.text('[data-action="pause"]') and not mac.text("#session-over-title"), 5)
        open_stage(mac, "corner")
        mac.js(WRITE_CLICKS_DOWN)
        return mac.main_window, main_got

    def without_a_card(place):
        def test():
            mac.start_session()
            window, got = behind(place)
            presses.unlink(missing_ok=True)
            window = window()
            mac.look("double", window["x"] + window["w"] / 2, window["y"] + window["h"] / 2, 0.1)
            time.sleep(1)
            seen = [int(press[1] if place != "the app" else press) for press in got()]
            return equal(seen, [1, 2], f"the presses {place} got with no card over it")
        return test

    def twice(place, action, done, gap):
        def test():
            if not sees[place]:
                raise RuntimeError(f"not tested: a double click on {place} itself was not seen")
            mac.start_session(STAGE)
            window, got = behind(place)
            card_up(mac, "Neutral")
            under, order = window(), [w["id"] for w in mac.windows()]
            presses.unlink(missing_ok=True)
            x, y = mac.click(action, hold=(gap,), job="double")
            if not (under["x"] < x < under["x"] + under["w"] and under["y"] < y < under["y"] + under["h"]):
                raise RuntimeError(f"not tested: {place} was not behind the button, {under} and {x, y}")
            mac.wait("what the first click is for", done, 5)
            time.sleep(1)
            seen = {"pressed": got(), "the card's page got": mac.js("return window.driveClicks", "overlay"),
                    "the session": mac.session()["status"], "in front": mac.front(),
                    "windows in the same order": [w["id"] for w in mac.windows() if w["id"] in order] == [i for i in order if i in {w["id"] for w in mac.windows()}]}
            if place != "the app":
                seen["everything our page got"] = mac.js("return window.driveClicks")
                # What a person would have pressed there, in the page's own coordinates.
                seen["at that place"] = mac.js(
                    f"const top = document.elementFromPoint({x - under['x']}, {y - under['y'] - under['h']} + innerHeight);"
                    "return top && [top.tagName, top.closest('[data-action]')?.dataset.action ?? top.className]")
            if seen["pressed"] or seen["the session"] != "active" or seen["in front"] != "Neutral":
                raise Failed(f"the second click went through to {place}: {seen}")
            return seen
        return test

    tidy = lambda: (mac.end_session(), close("Neutral"))
    sees = {place: mac.check(f"a double click on {place} itself is seen twice", without_a_card(place), tidy)
            for place in ("the app", "our main window")}
    for place in sees:
        for gap in (0.1, 0.2, 0.35):
            for button, action, done in (
                    ("Back to my task", "dismiss-distraction", lambda: mac.text(".interrupt-alert h2", "overlay") is None),
                    ("Allow once", "allow-session", lambda: mac.session()["exceptions"])):
                mac.check(f"a double click on {button}, {gap} s apart, presses nothing in {place} behind the card", twice(place, action, done, gap), tidy)


def held_clicks(mac):
    """A click on the card's button held down over the next reminder, which draws the card again:
    with an ordinary click that meeting is a matter of luck."""
    def held(action, what, done):
        def test():
            mac.start_session(STAGE)
            open_stage(mac)
            watch_presses(mac)
            mac.wait("the card", lambda: mac.text(".interrupt-alert h2", "overlay"), CARD_WAIT)
            mac.wait("the next reminder about to come", lambda: 2 <= (mac.focus().get("next_nudge_in_seconds") or 0) <= 3, 120)
            # The page keeps its buttons for a press of up to 5 s.
            mac.click(action, hold=(4.5,))
            press = the_press(mac)
            if not press or not any("nudges" in reading["changed"] for reading in press["readings"]):
                raise RuntimeError(f"not tested: no reminder came during the press, {press}")
            try:
                mac.wait(what, done, 5)
            except Failed as error:
                raise Failed(f"{error}; the page got {mac.js('return window.driveClicks', 'overlay')}; {press}") from None
            return press
        return test
    for turn in range(1, HELD_TURNS + 1):
        for button, test in (
                ("Back to my task", held("dismiss-distraction", "the card gone", lambda: mac.text(".interrupt-alert h2", "overlay") is None)),
                ("Allow once", held("allow-session", "Neutral allowed", lambda: mac.session()["exceptions"]))):
            mac.check(f"a click on {button} held over a reminder is taken, {turn} of {HELD_TURNS}", test)
            mac.end_session()
            close("Neutral")


def live_bar(mac):
    """The main window a minute into a session: its bar with the work and the distraction so far."""
    def filled():
        mac.start_session(STAGE)
        bring_forward(mac)
        stay(mac, 25)
        open_stage(mac)
        stay(mac, 25)
        close("Neutral")
        bring_forward(mac)
        mac.js("document.querySelector('[data-tab=\"session\"]')?.click()")
        def runs():
            wide = mac.js("return [...document.querySelectorAll('.live-strip i')].map((run) => [run.className, Math.round(run.getBoundingClientRect().width)])")
            return wide if {"strip-on", "strip-off"} <= {name for name, width in wide or [] if width >= 3} else None
        return mac.wait("work and a distraction in the bar", runs, 40)
    mac.check("the main window's bar shows the session so far", filled)
    mac.end_session()


def timer_in_use(mac):
    """The timer's own buttons, with another app in use and with Supervisor itself."""
    def pressed():
        clicked(mac, "toggle-overlay-more", "More opened", lambda: mac.js("return !!document.querySelector('.overlay-more-body')", "overlay"))
        clicked(mac, "toggle-overlay-more", "More closed", lambda: not mac.js("return !!document.querySelector('.overlay-more-body')", "overlay"))
        clicked(mac, "pause", "the session paused", lambda: mac.session()["status"] == "paused")
        clicked(mac, "resume", "the session going on", lambda: mac.session()["status"] == "active")

    def under_another():
        mac.start_session()
        open_stage(mac)
        mac.wait("the session timer", mac.timer_window, 15)
        mac.typed.unlink(missing_ok=True)
        pressed()
        equal(mac.front(), "Neutral", "the app in front after four clicks")
        mac.look("key", 7)  # x
        mac.wait("the letter typed in the app in use", lambda: mac.typed.exists() and "x" in mac.typed.read_text(), 5)
        return "More, Pause and Resume, and the keyboard stayed with the app"

    def in_supervisor():
        mac.start_session()
        bring_forward(mac)
        mac.wait("the session timer", mac.timer_window, 15)
        pressed()
        more = lambda: mac.js("return !!document.querySelector('.overlay-more-body')", "overlay")
        clicked(mac, "toggle-overlay-more", "More opened", more)
        mac.js("window.driveKeys = []; document.addEventListener('keydown', (event) => window.driveKeys.push(event.key), true)", "overlay")
        mac.look("key", 53)  # Escape
        try:
            mac.wait("More closed by one Escape", lambda: not more(), 5)
        except Failed as error:
            raise Failed(f"{error}; the keys the page got: {mac.js('return window.driveKeys', 'overlay')}") from None
    mac.check("the timer's buttons work with another app in use", under_another)
    mac.end_session()
    close("Neutral")
    mac.check("the timer's buttons and the keyboard work with Supervisor in use", in_supervisor)
    mac.end_session()


def safari_full_screen(mac):
    """Several times over, at once after the session starts and with a pause first: whether the
    timer and the card are among the windows of Safari's own space."""
    serve_stand_ins(mac)
    seen = []
    for turn in range(1, FULL_TURNS + 1):
        pause = 6 if turn % 2 == 0 else 0
        facts = {"turn": turn, "pause before full screen s": pause}
        def over():
            mac.start_session(SITE)
            subprocess.run(["open", "-a", "Safari", f"http://{DISTRACTION}/"], check=True, timeout=60)
            mac.wait("Safari's window", lambda: any(w["app"] == "Safari" and w["w"] > 300 for w in mac.windows()), 40)
            time.sleep(pause)
            # Safari comes back as it was left, so it may go to full screen by itself: the key then
            # takes it out again. Pressed only while it is in a window, and more than once.
            facts["presses"] = 0
            while not fills(mac, "Safari") and facts["presses"] < 3:
                mac.look("key", 3, "cmd", "ctrl")
                facts["presses"] += 1
                time.sleep(6)
            full_screen(mac, "Safari")
            time.sleep(2)
            facts["timer in Safari's space"] = bool(mac.timer_window())
            try:
                mac.wait("the card", lambda: mac.text(".interrupt-alert h2", "overlay"), CARD_WAIT)
                time.sleep(2)
                facts["card in Safari's space"] = bool(mac.timer_window())
                return card_up(mac, DISTRACTION, 5) and facts
            except Failed as error:
                raise Failed(f"{error}; {facts}") from None

        def leave():
            seen.append(facts)
            if fills(mac, "Safari"):
                mac.look("key", 3, "cmd", "ctrl")
                time.sleep(3)
            mac.end_session()
            close("Safari")
            time.sleep(2)
        mac.check(f"the card over full-screen Safari, {turn} of {FULL_TURNS}", over, leave)
    mac.note("the timer and the card over full-screen Safari, turn by turn", seen)


def comes_along(mac):
    """The timer or the card is up when the Space in view changes: Safari to full screen, back to
    the desktop, and between two apps in full screen. Each time it has to be in the new Space, with
    the user's app in front all along. A card that comes later is `safari_full_screen`. The build
    mac-spaces tries ways of bringing it along, 3 s after the change of Space and later; what counts
    here is before that."""
    serve_stand_ins(mac)

    def there():
        return any(w["on_screen"] for w in mac.look("windows", "all") if w["pid"] == mac.pid() and 200 < w["w"] < MAIN_WIDTH)

    def to_safari():
        # With Supervisor in front the key would take Supervisor itself to full screen.
        if mac.front() != "Safari":
            subprocess.run(["open", "-a", "Safari"], check=True, timeout=60)
            mac.wait("Safari in front", lambda: mac.front() == "Safari", 10)

    def key():
        to_safari()
        mac.look("key", 3, "cmd", "ctrl")

    def ready(what):
        def test():
            subprocess.run(["open", "-a", "Safari", f"http://{DISTRACTION}/"], check=True, timeout=60)
            mac.wait("Safari's window", lambda: any(w["app"] == "Safari" and w["w"] > 300 for w in mac.windows()), 40)
            time.sleep(8)
            to_safari()
            if fills(mac, "Safari"):
                key()
                time.sleep(4)
            if fills(mac, "Safari"):
                raise RuntimeError("not tested: Safari did not leave full screen")
            mac.start_session(*((SITE, STAGE) if what == "card" else ()))
            to_safari()
            if what == "card":
                mac.wait("the card's words", lambda: mac.text(".interrupt-alert h2", "overlay"), CARD_WAIT)
            up = mac.wait(f"the {what} up on the desktop", mac.timer_window, 15)
            time.sleep(4)
            return up
        return test

    def leg(what, move, app, full):
        def test():
            said = len(mac.stderr.read_text(errors="replace").splitlines())
            began = time.time()
            move()
            # Each time either changed, in ms after the move began.
            seen, fronts = [], []
            while time.time() - began < 15:
                at = round((time.time() - began) * 1000)
                for changes, now in ((seen, there()), (fronts, mac.front())):
                    if not changes or changes[-1][1] != now:
                        changes.append([at, now])
                time.sleep(0.1)
            lines = [line[6:].split(" ", 1) for line in mac.stderr.read_text(errors="replace").splitlines()[said:] if line.startswith("probe ")]
            facts = {"on the screen, ms after the move": seen, "in front": fronts,
                     "the app's own lines": [[round(int(at) - began * 1000), line] for at, line in lines][-20:]}
            if full:
                full_screen(mac, app)
            elif fills(mac, app):
                raise RuntimeError(f"not tested: {app} did not leave full screen")
            tried = next((at for at, line in facts["the app's own lines"] if line == "step: ordered front"), 15000)
            if not [now for at, now in seen if at < tried][-1]:
                raise Failed(f"the {what} was left behind: {facts}")
            if fronts[-1][1] != app or any(now == "Supervisor" for _, now in fronts):
                raise Failed(f"{app} did not stay in front: {facts}")
            return facts
        return test

    def still_theirs(what):
        def test():
            # In a window it has the desktop round it, and Supervisor's main window with it.
            full_screen(mac, "Neutral")
            if what == "card":
                card_up(mac, "Neutral")
            mac.typed.unlink(missing_ok=True)
            mac.look("key", 7)  # x
            typed = lambda: mac.typed.exists() and "x" in mac.typed.read_text()
            mac.wait("a letter typed in the app before the click", typed, 5)
            if what == "card":
                clicked(mac, "dismiss-distraction", "the card gone", lambda: mac.text(".interrupt-alert h2", "overlay") is None)
            else:
                clicked(mac, "toggle-overlay-more", "More opened", lambda: mac.js("return !!document.querySelector('.overlay-more-body')", "overlay"))
            time.sleep(3)
            equal(mac.front(), "Neutral", "the app in front after the click")
            equal(mac.main_window(), None, "the main window after the click")
            full_screen(mac, "Neutral")
            mac.typed.unlink(missing_ok=True)
            mac.look("key", 7)
            mac.wait("a letter typed in the app after the click", typed, 5)
            return "typed before and after the click, and their app still fills the screen"
        return test

    def text_edit():
        file = mac.out / "words.txt"
        file.write_text("Some words")
        subprocess.run(["open", "-a", "TextEdit", str(file)], check=True, timeout=60)
        mac.wait("TextEdit in front", lambda: mac.front() == "TextEdit", 20)
        time.sleep(3)
        if not fills(mac, "TextEdit"):
            mac.look("key", 3, "cmd", "ctrl")

    neutral = lambda: open_stage(mac, "full")
    reached = False
    for turn in range(1, FULL_TURNS + 1):
        what = ("timer", "card")[turn % 2]
        of = f"{turn} of {FULL_TURNS}"
        if mac.check(f"Safari in a window, the {what} up, {of}", ready(what)):
            for name, move, app, full in (
                    ("comes along to Safari's full screen", key, "Safari", True),
                    ("comes back to the desktop", key, "Safari", False),
                    ("comes along to Safari's full screen again", key, "Safari", True),
                    ("comes along to another app in full screen", neutral, "Neutral", True),
                    ("comes back to Safari's full screen", to_safari, "Safari", True),
                    ("comes along to the other app again", neutral, "Neutral", True)):
                passed = mac.check(f"the {what} {name}, {of}", leg(what, move, app, full))
                reached = reached or (passed and app == "Neutral")
            mac.check(f"the keyboard and the screen stay with the app under the {what}, {of}", still_theirs(what))
        mac.end_session()
        close("Neutral", "Safari")
        time.sleep(3)
    if not reached:
        # Hosted Macs drop our own app's full screen after Safari's: once with an app of macOS's.
        if mac.check("Safari in a window, the timer up, before TextEdit", ready("timer")):
            for name, move, app in (("Safari's full screen before TextEdit", key, "Safari"), ("TextEdit in full screen", text_edit, "TextEdit"),
                                    ("Safari's full screen from TextEdit", to_safari, "Safari"), ("TextEdit in full screen again", text_edit, "TextEdit")):
                mac.check(f"the timer comes along to {name}", leg("timer", move, app, True))
        mac.end_session()
        close("TextEdit", "Safari")


def quick_restart(mac):
    """A session ended while its card is up, and another started: at once, before the timer's page
    has looked, or after it has. The timer has to be there either way."""
    for turn in range(1, 5):
        at_once = bool(turn % 2)

        def up():
            mac.start_session(STAGE)
            open_stage(mac)
            return card_up(mac, "Neutral")
        if mac.check(f"a card up before its session ends, {turn} of 4", up):
            if at_once:
                mac.call("stop_session")
            else:
                mac.end_session()

            def next_one():
                mac.start_session(STAGE)
                open_stage(mac)
                time.sleep(8)
                says = (mac.js("return document.body.innerText", "overlay") or "")[:120]
                if (mac.timer_window() or {}).get("w") != TIMER_WIDTH:
                    raise Failed(f"no timer on the screen: {mac.timer_window()}; its page says {says!r}")
                return says
            mac.check(f"the timer of a session started {'at once' if at_once else 'after the page looked'}, {turn} of 4", next_one)
        mac.end_session()
        close("Neutral")


def timer_switch(mac):
    """The timer turned off in Settings and on again in a session: at once, or after its page has
    looked. A card answered before that stays answered."""
    for turn in range(1, 5):
        at_once = bool(turn % 2)

        def there():
            mac.start_session(STAGE)
            open_stage(mac)
            card_up(mac, "Neutral")
            clicked(mac, "dismiss-distraction", "the card gone", lambda: mac.text(".interrupt-alert h2", "overlay") is None)
            return mac.wait("the timer", lambda: (mac.timer_window() or {}).get("w") == TIMER_WIDTH, 10)

        def back():
            mac.call("set_status_window_enabled", enabled=False)
            if not at_once:
                mac.wait("the timer gone", lambda: mac.timer_window() is None, 10)
                time.sleep(3)
            mac.call("set_status_window_enabled", enabled=True)
            time.sleep(5)
            equal((mac.timer_window() or {}).get("w"), TIMER_WIDTH, "the width of the timer window")
            return equal(mac.text(".interrupt-alert h2", "overlay"), None, "a card in the timer's page")
        if mac.check(f"the timer after an answered card, {turn} of 4", there):
            mac.check(f"the timer turned off and on {'at once' if at_once else 'with a look between'}, {turn} of 4", back)
        mac.end_session()
        close("Neutral")


def card_leaves_all(mac):
    """A click on the card while the main window is minimized, or the user's app is in full screen:
    a window of ours that comes up then takes them out of their app altogether."""
    def minimized():
        bring_forward(mac)
        mac.script(f'tell application "System Events" to tell (first process whose bundle identifier is "{IDENTIFIER}") '
                   'to set value of attribute "AXMinimized" of (first window whose name is "Supervisor") to true')
        mac.wait("the main window minimized", lambda: mac.main_window() is None, 10)
        open_stage(mac)

    def full():
        open_stage(mac, "full")
        full_screen(mac, "Neutral")

    def click(ready, action, done):
        def test():
            mac.start_session(STAGE)
            ready()
            card_up(mac, "Neutral")
            clicked(mac, action, "the click taken", done)
            # Long enough for a change of Space, which macOS animates.
            time.sleep(3)
            equal(mac.main_window(), None, "the main window after the click")
            equal(mac.front(), "Neutral", "the app in front after the click")
            if ready is full:
                full_screen(mac, "Neutral")
            return "nothing of ours came up"
        return test

    def put_back():
        mac.end_session()
        close("Neutral")
        time.sleep(3)
        bring_forward(mac)
    for state, ready in (("the main window minimized", minimized), ("their app in full screen", full)):
        for button, action, done in (
                ("Back to my task", "dismiss-distraction", lambda: mac.text(".interrupt-alert h2", "overlay") is None),
                ("Allow once", "allow-session", lambda: mac.session()["exceptions"])):
            for turn in range(1, CLICK_TURNS + 1):
                mac.check(f"a click on {button} with {state} brings nothing else up, {turn} of {CLICK_TURNS}", click(ready, action, done), put_back)


def card_grows(mac):
    """A card that changes size while it is up must not go and come back."""
    def watched(window, change):
        with ThreadPoolExecutor(1) as pool:
            looking = pool.submit(mac.look, "watched", window["id"], 5)
            time.sleep(1.5)
            change()
            seen = looking.result()
        if seen["changes"][0]["size"] != [window["w"], window["h"]]:
            raise Failed(f"the window was not seen before anything changed: {seen}")
        return seen

    def grows():
        mac.start_session(STAGE)
        open_stage(mac)
        mac.wait("the card", lambda: mac.text(".interrupt-alert h2", "overlay"), CARD_WAIT)
        time.sleep(2)
        card = mac.timer_window()

        def change():
            for taller in (60, 0, 60):
                # What the page itself sends when its card gets taller.
                mac.js(f"return await invoke('set_status_window_size', {{ width: {card['w']}, height: {card['h'] + taller}, center: true }})", "overlay")
                time.sleep(0.5)
        seen = watched(card, change)
        if len({tuple(each["size"]) for each in seen["changes"]}) < 2:
            raise Failed(f"the card never changed size, so nothing was tested: {seen}")
        if seen["without"]:
            raise Failed(f"the card went away while it changed size: {seen}")
        return seen
    mac.check("a card that grows stays on screen", grows)

    def sees():
        mac.end_session()
        open_stage(mac)
        stage = next(w for w in mac.windows() if w["app"] == "Neutral")
        seen = watched(stage, lambda: close("Neutral"))
        if not seen["without"]:
            raise Failed(f"a window that was closed was never missed: {seen}")
        return seen
    mac.check("a window that goes is seen to go", sees)
    mac.end_session()
    close("Neutral")


def card_with_no_mouse(mac):
    mac.start_session(STAGE)
    open_stage(mac)
    mac.wait("the card", lambda: mac.text(".interrupt-alert h2", "overlay"), CARD_WAIT)
    time.sleep(1)


def card_gone(mac):
    return mac.wait("the card gone", lambda: mac.text(".interrupt-alert h2", "overlay") is None, 5)


def by_keyboard(mac, settle=0, key=True):
    """A click leaves the keyboard with the app in use, so somebody without a mouse goes to
    Supervisor first (Cmd-Tab), from its window to the next one (Cmd-`), and to a button (Tab).
    What is judged is that the button is reached and pressed. When the page heard that it has
    the keyboard is kept beside it, by its own clock: one look a second later once called a slow
    Mac's page deaf."""
    def keyboard_in():
        return {"window": (mac.look("read", mac.pid()) or {}).get("title"), "page": mac.js("return document.hasFocus()", "overlay")}
    card_with_no_mouse(mac)
    mac.js("if (!window.driveFocus) for (const kind of ['focus', 'blur']) window.addEventListener(kind, () => window.driveFocus.push([kind, Date.now()]));"
           "if (!window.driveKeys) document.addEventListener('keydown', (event) => window.driveKeys.push(event.key), true);"
           "window.driveFocus = []; window.driveKeys = [];", "overlay")
    opened = time.time()
    bring_forward(mac)
    time.sleep(settle)
    seen = {"before": keyboard_in()}
    pressed = time.time()
    seen["ms from Supervisor opened to the key"] = round((pressed - opened) * 1000)
    if key:
        mac.look("key", 50, "cmd")  # Cmd-`
    until = pressed + 10
    while time.time() < until and not mac.js("return document.hasFocus()", "overlay"):
        time.sleep(0.1)
    seen["after"] = keyboard_in()
    seen["the page heard, ms after the key"] = [[kind, round(at - pressed * 1000)] for kind, at in mac.js("return window.driveFocus", "overlay")]
    # Whatever the page said: a person would press Tab all the same.
    seen["Tab went to"] = passed = []
    for _ in range(8):
        mac.look("key", 48)  # Tab, which wry lets go to buttons too
        passed.append(mac.js("return document.activeElement?.dataset?.action ?? document.activeElement?.tagName", "overlay"))
        if passed[-1] == "dismiss-distraction":
            mac.look("key", 49)  # space
            card_gone(mac)
            return seen
    seen["keys the page got"] = mac.js("return window.driveKeys", "overlay")
    raise Failed(f"the keyboard never came to the button: {seen}")


def keyboard_to_the_card(mac):
    """Cmd-` twelve times, in turn as soon as Supervisor is in front and two seconds later; and
    once without it, which must leave the card out of reach."""
    for turn in range(1, 13):
        settle = 0 if turn % 2 else 2
        mac.check(f"the keyboard comes to the card {'2 s after' if settle else 'as soon as'} Supervisor is in front, {turn} of 12", lambda: by_keyboard(mac, settle))
        mac.end_session()
        close("Neutral")
    mac.control("the keyboard stays with the main window without Cmd-`", lambda: by_keyboard(mac, 2, key=False), "never came to the button")
    mac.end_session()
    close("Neutral")


def card_reached(mac):
    """The card leaves the keyboard alone, and must still be there for somebody who goes to it."""
    def by_voiceover():
        card_with_no_mouse(mac)
        # The page builds its tree when first asked for it, so ask again for a while.
        until = time.time() + 10
        while (got := mac.look("press", mac.pid(), "Back to my task")).get("error") != 0:
            if time.time() > until:
                raise Failed(f"Accessibility did not press the button: {got}")
            time.sleep(1)
        card_gone(mac)
        return equal(mac.front(), "Neutral", "the app in front after that press")
    for name, test in (("VoiceOver can press a button of the card", by_voiceover),
                       ("the keyboard can go to a button of the card and press it", lambda: by_keyboard(mac))):
        mac.check(name, test)
        mac.end_session()
        close("Neutral")


def fills(mac, app):
    # A display with a notch keeps the strip beside it; hosted Macs have none. Chrome's toolbar is a
    # window of its own there, over the page's.
    width, height = screen_size(mac)
    wide = [w for w in mac.windows() if w["app"] == app and w["w"] == width]
    return bool(wide) and min(w["y"] for w in wide) == 0 and max(w["y"] + w["h"] for w in wide) == height


def full_screen(mac, app):
    """Waits until `app` alone fills the screen. The hosted macOS 26 on Intel lists the window at
    full size and goes on showing the desktop, so the menu bar and our own window must be gone."""
    until = time.time() + 20
    while time.time() < until:
        if fills(mac, app) and not mac.main_window() and all(w["title"] != "Menubar" for w in mac.look("windows")):
            return
        time.sleep(1)
    raise RuntimeError(f"not tested: this Mac never showed {app} in full screen")


def card_over_full_screen(mac):
    def over():
        mac.start_session(STAGE)
        open_stage(mac, "full")
        full_screen(mac, "Neutral")
        mac.step("the full-screen window before the card")
        return card_up(mac, "Neutral")
    mac.check("a reminder card over a full-screen window", over)
    mac.end_session()
    close("Neutral")
    time.sleep(3)


def floats(mac):
    """What macOS lets over another app's full screen, asked for as the reminder card asks, and what
    a click on it does to the app underneath: what the card's window could be. The kinds are
    described in look.m. Nothing of Supervisor's is judged here."""
    kinds = ("window", "panel", "swapped", "late", "hold", "tag", "keyed", "accessory")
    running = {}

    def put_up():
        for kind in kinds:
            running[kind] = subprocess.Popen([str(mac.look_tool), "float", kind, "120", str(mac.out / f"float-{kind}.txt")])
        time.sleep(4)

    def take_down():
        for window in running.values():
            window.kill()
        time.sleep(1)

    def up():
        return {w["title"].removeprefix("float "): w for w in mac.windows() if w["title"].startswith("float ")}

    def clicks():
        """Clicks each one that is up, then types a letter: who is in front, and who got what."""
        seen = {}
        for kind, window in up().items():
            open_stage(mac)
            for file in (mac.typed, mac.out / f"float-{kind}.txt"):
                file.unlink(missing_ok=True)
            mac.look("click", window["x"] + window["w"] / 2, window["y"] + window["h"] - 30)
            time.sleep(1)
            front = mac.front()
            mac.look("key", 7)
            time.sleep(1)
            got = mac.out / f"float-{kind}.txt"
            seen[kind] = {"in front after the click": front, "it got": got.read_text().split() if got.exists() else [],
                          "the letter reached the app underneath": mac.typed.exists()}
        return seen

    try:
        open_stage(mac)
        put_up()
        mac.note("windows over an ordinary app", {"up": sorted(up()), "clicked": clicks()})
        close("Neutral")
        open_stage(mac, "full")
        full_screen(mac, "Neutral")
        time.sleep(3)
        mac.note("windows over a full-screen app, up before it", {"still over it": sorted(up()), "clicked": clicks()})
        take_down()
        put_up()
        mac.note("windows put up over a full-screen app", {"over it": sorted(up()), "in front": mac.front()})
    except RuntimeError as error:
        mac.note("windows over a full-screen app not tested", str(error))
    finally:
        take_down()
    close("Neutral")
    time.sleep(3)


def card_when_hidden(mac):
    """Cmd-H: Supervisor's windows go, a card still shows, alone, and nothing is left after its
    answer. Unhidden, the main window and the timer are both back. Once as macOS does it for
    another app, once by Cmd-H and opening Supervisor, as a person does. A session that ends in
    between leaves no timer to come back."""
    def visible(on):
        mac.script('tell application "System Events" to set visible of (first process whose bundle identifier is '
                   f'"{IDENTIFIER}") to {str(on).lower()}')

    def away(timer="hidden"):
        equal({"main window": bool(mac.main_window()), "timer or card": bool(mac.timer_window())},
              {"main window": False, "timer or card": timer == "card"}, "Supervisor's windows on the screen")
        return equal(mac.front(), "Neutral", "the app in front")

    for turn in (1, 2):
        def hide():
            mac.start_session(STAGE)
            mac.wait("the timer", mac.timer_window, 10)
            if turn == 2:
                bring_forward(mac)
                mac.look("key", 4, "cmd")  # h
            else:
                visible(False)
            mac.wait("Supervisor hidden", lambda: mac.main_window() is None, 10)
            open_stage(mac)
            time.sleep(2)
            return away()

        def answer():
            clicked(mac, "dismiss-distraction", "the card gone", lambda: mac.text(".interrupt-alert h2", "overlay") is None)
            time.sleep(3)
            return away()

        def back():
            if turn == 2:
                bring_forward(mac)
            else:
                visible(True)
            timer = mac.wait("the main window and the timer", lambda: mac.main_window() and mac.timer_window(), 10)
            return equal(timer["w"], TIMER_WIDTH, "the timer's width")

        mac.check(f"the timer hides with Supervisor, {turn}", hide)
        if mac.check(f"a reminder card with Supervisor hidden, {turn}", lambda: card_up(mac, "Neutral")):
            mac.check(f"the card leaves Supervisor's main window hidden, {turn}", lambda: away("card"))
            mac.check(f"Supervisor is out of sight again after the answer, {turn}", answer)
        mac.check(f"the timer comes back with Supervisor, {turn}", back)
        mac.end_session()
        close("Neutral")

    def ended():
        hide()
        card_up(mac, "Neutral")
        answer()
        mac.end_session()
        visible(True)
        mac.wait("the main window", mac.main_window, 10)
        time.sleep(4)
        return equal(mac.timer_window(), None, "the timer once the session is over")
    turn = 3
    mac.check("no timer comes back when the session ended meanwhile", ended)
    close("Neutral")


def chrome_opened(mac):
    """macOS checks a downloaded browser at its first launch, for a minute or more, then asks
    whether to open it. True once Chrome has a window; anything it shows before that is no
    finding about Supervisor."""
    # Not waited for: `open` itself comes back only once the question is answered.
    # The stand-in sites are plain http, which Chrome otherwise covers with a warning of its own.
    subprocess.Popen(["open", "-g", "-a", "Google Chrome", "--args", "--no-first-run", "--no-default-browser-check",
                      "--disable-features=HttpsUpgrades,HttpsFirstBalancedMode,HttpsFirstBalancedModeAutoEnable,HttpsFirstDialogUi"])
    until = time.time() + 240
    while time.time() < until:
        if any(w["app"] == "Google Chrome" and w["w"] > 300 for w in mac.windows()):
            return True
        # Its question has an Open button; the checking window before it has none.
        subprocess.run(["osascript", "-e", 'tell application "System Events" to tell process "CoreServicesUIAgent" to '
                        'click (first button of window 1 whose name is "Open")'], check=False, capture_output=True, timeout=30)
        time.sleep(4)
    return False


def sites(mac, browser="Safari"):
    serve_stand_ins(mac)

    def visit(browser, site):
        extra = ["--args", "--no-first-run", "--no-default-browser-check"] if browser == "Google Chrome" else []
        subprocess.run(["open", "-a", browser, f"http://{site}/", *extra], check=True, timeout=60)

    def told(browser):
        """Only the address can name it: the page's title says nothing, and example.com is not a
        site the app knows by title."""
        mac.start_session(SITE)
        visit(browser, DISTRACTION)
        time.sleep(4)
        if browser != "Safari" and any(w["app"] == browser and 300 < w["w"] < 600 for w in mac.windows()):
            raise RuntimeError(f"not tested: {browser} put a question of its own over the page")
        seen = mac.wait(f"{DISTRACTION} told in {browser}", lambda: (
            lambda f: f if (f.get("activity") or {}).get("key") == DISTRACTION else None)(mac.focus()), 40)
        equal(seen["distracting"], True, "counted as a distraction")
        return seen["activity"]

    def over_full_screen(browser):
        mac.end_session()
        mac.start_session(SITE)
        visit(browser, DISTRACTION)
        mac.look("key", 3, "cmd", "ctrl")  # F, the browser's own full screen
        full_screen(mac, browser)
        mac.step(f"the full-screen {browser} before its card")
        return card_up(mac, DISTRACTION)

    def leave_full_screen():
        mac.look("key", 3, "cmd", "ctrl")
        time.sleep(3)

    def work_left_alone(browser):
        visit(browser, WORK)
        seen = mac.wait(f"{WORK} told in {browser}", lambda: (
            lambda f: f if (f.get("activity") or {}).get("key") == WORK else None)(mac.focus()), 20)
        return equal(seen["distracting"], False, "a work site counted as a distraction")

    if mac.granted:
        if mac.check(f"a site told by its address in {browser}", lambda: told(browser)):
            mac.check(f"a reminder card over {browser}", lambda: card_up(mac, DISTRACTION))
            mac.check(f"a reminder card over a full-screen {browser}", lambda: over_full_screen(browser), leave_full_screen)
            mac.check(f"a site not on the list is left alone in {browser}", lambda: work_left_alone(browser))
    else:
        mac.control(f"no permission, no site in {browser}", lambda: told(browser), f"for {DISTRACTION} told in")
        mac.note(f"what the timer says over {browser} without the permission", mac.text(".overlay-shell", "overlay"))
        # In front, as someone would look: macOS doesn't draw a page the browser covers.
        subprocess.run(["open", "-a", str(mac.app)], check=True, timeout=60)
        mac.check(f"the main window says why, after {browser}", lambda: mac.wait(
            "the Accessibility notice", lambda: "Accessibility" in (mac.text(".notice-access") or ""), 10))
    mac.end_session()
    close(browser)
    time.sleep(2)


def chrome(mac):
    if chrome_opened(mac):
        return sites(mac, "Google Chrome")
    mac.note("Google Chrome not tested, it never opened a window", [w for w in mac.look("windows") if w["app"] in DIALOGS])


def asked_first(mac, what):
    mac.wait(f"the question after {what}", lambda: mac.text("#quit-confirm-title") == "End this session and quit?", 8)
    if not mac.session():
        raise Failed("the session was already over")
    mac.press("cancel-quit")
    if not (mac.pid() and mac.session()):
        raise Failed("Cancel did not keep the session")
    return "asked, and Cancel kept the session"


def bring_forward(mac):
    subprocess.run(["open", str(mac.app)], check=True, timeout=30)
    mac.wait("Supervisor in front", lambda: mac.look("front")["bundle"] == IDENTIFIER, 10)


def main_clicked(mac):
    """A click on our main window brings it to the front, as with any app. With a card up it did not,
    once. So: without a card, with one never touched and with one clicked before. The same click
    right after another app came forward, and on another app's window, is in question_stays."""
    def known():
        return {"in front": mac.front(), "our app is active": mac.look("active", mac.pid())["active"],
                "has the keyboard": [page for page in ("main", "overlay") if mac.js("return document.hasFocus()", page)]}

    def comes(name, at):
        """What is in front for 4 s after a click there."""
        mac.look("click", *at)
        until, front = time.time() + 4, []
        while time.time() < until:
            front.append(mac.front())
            time.sleep(0.5)
        return name in front, front

    def set_up(card):
        mac.start_session(*([STAGE] if card else []))
        open_stage(mac, "corner")
        if card:
            up = card_up(mac, "Neutral")["window"]
            if card == "a card clicked before":
                mac.js(WRITE_CLICKS_DOWN, "overlay")
                mac.look("click", up["x"] + up["w"] / 2, up["y"] + 60)
        time.sleep(3)  # no click before this one is near enough to make it a double click

    def clicked(card, place):
        def test():
            set_up(card)
            window = mac.main_window()
            x, y = {"its lower right": (window["w"] - 60, window["h"] - 20), "its lower middle": (window["w"] / 2, window["h"] - 60),
                    "its title bar": (window["w"] / 2 - 120, 12)}[place]
            at = window["x"] + x, window["y"] + y
            mac.js(WRITE_CLICKS_DOWN)
            seen = {"before": known()}
            came, seen["in front after"] = comes("Supervisor", at)
            seen.update({"after": known(), "our page got": mac.js("return window.driveClicks")})
            if came:
                return seen
            seen["a second click brings it"] = comes("Supervisor", at)[0]
            raise Failed(f"Supervisor did not come to the front: {seen}")
        return test

    def tidy():
        mac.end_session()
        close("Neutral")

    for card in ("no card", "a card never touched", "a card clicked before"):
        for place in ("its lower right", "its lower middle", "its title bar"):
            mac.check(f"with {card}, a click on the main window at {place} brings it forward", clicked(None if card == "no card" else card, place), tidy)

    def with_cmd():
        """What a click with Cmd held does, which macOS gives to the window without bringing it forward."""
        set_up(None)
        window = mac.main_window()
        mac.js(WRITE_CLICKS_DOWN)
        mac.look("cmd-click", window["x"] + window["w"] - 60, window["y"] + window["h"] - 20)
        time.sleep(3)
        return {"in front": mac.front(), "our page got": mac.js("return window.driveClicks")}
    mac.note("the same click with Cmd held", with_cmd())
    tidy()


def question_in_view(mac):
    """Quit's question is asked in the main window, and nothing lies over it."""
    if not mac.text("#quit-confirm-title"):
        raise Failed("the question is gone")
    timer = mac.timer_window()
    if mac.text(".interrupt-alert h2", "overlay") or (timer and timer["w"] == CARD_WIDTH):
        raise Failed(f"a card is up with the question asked: {timer}")
    window, everything = mac.main_window(), mac.windows()
    if not window:
        raise Failed("the main window with the question is not on the screen")
    # The timer stays, in its corner or wherever it was dragged to.
    over = [w["app"] for w in everything[:next(i for i, w in enumerate(everything) if w["id"] == window["id"])]
            if w["pid"] != window["pid"] and overlaps(w, window)]
    equal(over, [], "windows over the question")
    return "asked, and nothing over it"


def question_stays(mac):
    """A round that ends while Quit's question is open: its card waits for Cancel, or for the
    question to be left behind another app. The page goes by its window's focus and blur."""
    def quit_event():
        subprocess.run(["osascript", "-e", f'tell application id "{IDENTIFIER}" to quit'], capture_output=True, timeout=30)
        mac.wait("the question", lambda: mac.text("#quit-confirm-title"), 8)

    def round_card():
        timer = mac.timer_window()
        return mac.text(".moment-round-over h2", "overlay") if timer and timer["w"] == CARD_WIDTH else None

    def phase():
        return mac.session()["pomodoro"]["phase"]

    def ends_under_it():
        mac.call("start_session", input={"goal": "The question stays", "duration_minutes": 45, "strictness": "normal", "exceptions": [], "source": "mac check",
                                         "pomodoro": {"work_minutes": 5, "break_minutes": 15, "rounds": 2}})
        mac.js("document.dispatchEvent(new Event('visibilitychange'))")
        ask_at = time.time() + 270
        open_stage(mac)
        mac.wait("the last half minute of the round", lambda: time.time() > ask_at, 300)
        quit_event()
        equal(phase(), "work", "the round as the question is asked")
        mac.wait("the round's end", lambda: phase() == "break", 60)
        time.sleep(4)
        return question_in_view(mac)

    def left_behind():
        open_stage(mac)
        return mac.wait("the round's card over the other app", round_card, 8)

    def back_at_it(come_back):
        def test():
            if not round_card():
                raise RuntimeError("not tested: no card was up to step aside")
            come_back()
            time.sleep(2)
            return question_in_view(mac)
        return test

    def click_it():
        # A corner of the main window that neither the other app nor the card covers.
        window = mac.main_window()
        mac.look("click", window["x"] + window["w"] - 60, window["y"] + window["h"] - 20)
        mac.wait("Supervisor in front", lambda: mac.look("front")["bundle"] == IDENTIFIER, 5)

    def at_once(name, card, before, place):
        """As above, as soon as the other app is in front, DRIVE_TIMES times: what is in front every
        tenth of a second after the click."""
        def test():
            rounds, lost = [], 0
            for _ in range(int(os.environ.get("DRIVE_TIMES", 1))):
                order = []
                def note(when):
                    order.append([when, [w["app"] + (" card" if w["app"] == "Supervisor" and w["w"] < MAIN_WIDTH else "") for w in mac.windows()]])
                before(note)
                since = time.time()
                note("before the card")
                if card:
                    mac.wait("the round's card", round_card, 8)
                    note("with the card")
                mac.js(WRITE_CLICKS_DOWN)
                at = place()
                known = {"s after the other app": round(time.time() - since, 2), "ours active": mac.look("active", mac.pid())["active"],
                         "has the keyboard": [page for page in ("main", "overlay") if mac.js("return document.hasFocus()", page)]}
                there = next((w["app"] for w in mac.windows() if w["x"] < at[0] < w["x"] + w["w"] and w["y"] < at[1] < w["y"] + w["h"]), None)
                if there != name:
                    raise RuntimeError(f"not tested: {there}'s window lay there, not {name}'s: front to back, {order}")
                mac.look("click", *at)
                until, seen = time.time() + 4, []
                while time.time() < until:
                    front = mac.front()
                    if not seen or seen[-1][1] != front:
                        seen.append([round(time.time() - until + 4, 2), front])
                    time.sleep(0.1)
                known["windows, front to back"] = order
                known["in front"], known["our page got"] = seen, mac.js("return window.driveClicks")
                if seen[-1][1] != name:
                    lost += 1
                    mac.step(f"a click that did not bring {name} forward")
                    mac.look("click", *at)
                    time.sleep(2)
                    known["a second click brings it"] = mac.front() == name
                rounds.append(known)
            if lost:
                raise Failed(f"{lost} of {len(rounds)} clicks did not bring {name} forward: {rounds}")
            return f"{len(rounds)} of {len(rounds)}: {rounds}"
        return test

    def our_corner():
        window = mac.main_window()
        return window["x"] + window["w"] - 60, window["y"] + window["h"] - 20

    def other_between(note):
        """Another app's window over ours, and Neutral, small, in front."""
        subprocess.run(["open", str(mac.other_app), "--args", "stage", "Other window", "900"], check=True, timeout=30)
        mac.wait("the other app in front", lambda: mac.front() == "Other" and any(w["app"] == "Other" for w in mac.windows()), 30)
        note("the third app just opened")
        open_stage(mac, "corner")

    def its_corner():
        window = next(w for w in mac.windows() if w["app"] == "Other")
        return window["x"] + window["w"] - 50, window["y"] + window["h"] - 40

    def place(x, y):
        mac.script(f'tell application "System Events" to tell (first process whose bundle identifier is "{IDENTIFIER}") '
                   f'to set position of (first window whose name is "Supervisor") to {{{round(x)}, {round(y)}}}')

    def cancel_twice(gap, button, set_up, pressed):
        """A double click on Cancel, with the card held back by the question: the card that comes
        must not get the second press. Our window stands where Cancel lies over the card's button."""
        def test():
            set_up()
            over = mac.where(button)
            quit_event()
            bring_forward(mac)
            mac.wait("the card out of the way", lambda: (mac.timer_window() or {"w": 0})["w"] != CARD_WIDTH, 5)
            cancel, main = mac.where("cancel-quit", "main"), mac.main_window()
            place(main["x"] + over[0] - cancel[0], main["y"] + over[1] - cancel[1])
            time.sleep(1)
            mac.js(WRITE_CLICKS_DOWN, "overlay")
            x, y = mac.click("cancel-quit", "main", hold=(gap,), job="double")
            at, came = time.time(), None
            while time.time() < at + 4:
                window = mac.timer_window()
                if came is None and window and window["w"] == CARD_WIDTH:
                    came = round(time.time() - at, 1)
                time.sleep(0.1)
            seen = {"clicked at": [round(x), round(y)], "over the button at": [round(v) for v in over], "the card came after s": came,
                    "the system's double click s": mac.look("double-click-time")["seconds"], "the card's page got": mac.js("return window.driveClicks", "overlay")}
            if mac.text("#quit-confirm-title"):
                raise Failed(f"the question is still there: {seen}")
            if abs(x - over[0]) > 20 or abs(y - over[1]) > 10:
                raise RuntimeError(f"not tested: Cancel did not lie over the button, {seen}")
            if pressed() or any(press[0] == "click" for press in seen["the card's page got"] or []):
                raise Failed(f"the second click went to the card: {seen}")
            return seen
        return test

    def round_is_up():
        if mac.text("#quit-confirm-title"):
            mac.press("cancel-quit")
        mac.wait("the round's card", round_card, 8)

    def distraction_is_up():
        mac.start_session(STAGE)
        open_stage(mac)
        card_up(mac, "Neutral")

    def after_cancel():
        if not mac.text("#quit-confirm-title"):
            quit_event()
        mac.press("cancel-quit")
        return mac.wait("the round's card", round_card, 8)

    def got_it():
        mac.click("dismiss-moment")
        mac.wait("the card gone", lambda: not round_card(), 5)
        return equal(phase(), "break", "the session")

    mac.check("a round that ends under Quit's open question puts no card over it", ends_under_it)
    mac.check("the question left behind another app holds no card back", left_behind)
    mac.check("back at the question by the Dock, the card steps aside", back_at_it(lambda: bring_forward(mac)))
    mac.check("the question left behind once more holds no card back", left_behind)
    mac.check("back at the question by a click on its window, the card steps aside", back_at_it(click_it))
    # Already running, it would stay over the whole of the third app's window.
    close("Neutral")
    mac.check("right after another app came forward, a click on a third app's window under a card brings that forward",
              at_once("Other", True, other_between, its_corner), lambda: close("Neutral", "Other"))
    mac.check("right after another app came forward, a click on our window under a card brings it forward",
              at_once("Supervisor", True, lambda note: open_stage(mac), our_corner), lambda: close("Neutral"))
    stood = mac.main_window()
    put_back = lambda: stood and place(stood["x"], stood["y"])
    for gap in (0.1, 0.2, 0.35):
        mac.check(f"a double click on Cancel, {gap} s apart, presses nothing on the card that comes",
                  cancel_twice(gap, "dismiss-moment", round_is_up, lambda: not round_card()), put_back)
    mac.check("after Cancel the round's card comes", after_cancel)
    mac.check("Got it closes it", got_it, lambda: mac.end_session())
    mac.check("right after another app came forward, a click on our window without a card brings it forward",
              at_once("Supervisor", False, lambda note: open_stage(mac), our_corner), lambda: close("Neutral"))
    for gap in (0.1, 0.35):
        mac.check(f"a double click on Cancel, {gap} s apart, presses nothing on a reminder's card",
                  cancel_twice(gap, "allow-session", distraction_is_up, lambda: mac.session()["exceptions"]),
                  lambda: (put_back(), mac.end_session(), close("Neutral")))


def quitting(mac):
    def by_key(code):
        bring_forward(mac)
        mac.look("key", code, "cmd")

    def by_red_button():
        bring_forward(mac)
        mac.script(f'tell application "System Events" to tell (first process whose bundle identifier is "{IDENTIFIER}") '
                   'to click (first button of (first window whose name is "Supervisor") whose subrole is "AXCloseButton")')

    def by_tray():
        # The icon itself and its menu: the app's own hook goes past what hears the menu.
        x, y, width, height = map(int, mac.script(
            f'tell application "System Events" to tell (first process whose bundle identifier is "{IDENTIFIER}") '
            'to get {position, size} of menu bar item 1 of menu bar 2').split(", "))
        mac.look("right-click", x + width // 2, y + height // 2)
        time.sleep(1)
        mac.step("the tray's menu")
        mac.look("key", 125)  # down, to its only item
        mac.look("key", 36)  # return

    def by_event():
        # What the Dock's Quit sends. The Dock's own menu is not opened here. Its answer doesn't
        # count: an app that does quit can be gone before it gives one.
        subprocess.run(["osascript", "-e", f'tell application id "{IDENTIFIER}" to quit'], capture_output=True, timeout=30)

    ways = {
        "the tray's Quit": by_tray,
        "the Dock's Quit, sent as its event,": by_event,
        "Cmd-Q": lambda: by_key(12),
        "the red button": by_red_button,
        "Cmd-W": lambda: by_key(13),
    }
    mac.start_session()
    for name, ask in ways.items():
        mac.check(f"{name} asks first during a session", lambda: (ask(), asked_first(mac, name))[1])
        if not mac.pid():
            mac.start()
        if not mac.session():
            mac.start_session()

    # Audit B85.
    for name, ask in (("Cmd-Q", lambda: by_key(12)), ("press of the tray's Quit", by_tray), ("quit event", by_event)):
        def once():
            times = quits_asked(mac, ask)
            mac.press("cancel-quit")
            return equal(times, 1, f"times one {name} asked to quit")
        mac.check(f"one {name} asks to quit once", once)

    def over_a_card():
        """The question is in the main window, and the card would lie over it."""
        mac.end_session()
        mac.start_session(STAGE)
        open_stage(mac)
        card_up(mac, "Neutral")
        by_event()
        mac.wait("the question", lambda: mac.text("#quit-confirm-title"), 8)
        time.sleep(1)
        mac.step("the question asked over a card")
        question_in_view(mac)
        mac.press("cancel-quit")
        return equal(mac.session()["status"], "active", "the session after Cancel")
    mac.check("the Dock's Quit, sent as its event, with a card up puts the question in view and the card away", over_a_card, lambda: close("Neutral"))
    if not mac.session():
        mac.start_session()

    for name, ask in (("End and quit", lambda: mac.call("automation_tray", id="quit")), ("the red button, then End and quit,", by_red_button)):
        def end_and_quit():
            if not mac.session():
                mac.start_session()
            ask()
            mac.wait("the question", lambda: mac.text("#quit-confirm-title"), 8)
            mac.js("setTimeout(() => document.querySelector('[data-action=\"confirm-quit\"]').click(), 200)")
            mac.gone()
            return equal(mac.last_session()["ended_reason"], "stopped", "how the session was saved")
        mac.check(f"{name} saves the session and exits", end_and_quit)
        if not mac.pid():
            mac.start()

    for name in ("Cmd-Q", "the Dock's Quit, sent as its event,", "the red button", "Cmd-W"):
        def without_a_session():
            mac.end_session()
            ways[name]()
            mac.gone(10)
            return "exited"
        mac.check(f"{name} with no session quits at once", without_a_session)
        if not mac.pid():
            mac.start()


def recovery(mac):
    def after(sign, reason, least):
        mac.start_session(goal=f"Ended by {sign.name}")
        time.sleep(22)
        os.kill(mac.pid(), sign)
        mac.gone()
        if reason == "abandoned":
            # The next launch is what finds and closes it.
            mac.start()
            mac.stop()
        row = mac.last_session()
        equal(row["goal"], f"Ended by {sign.name}", "the newest session")
        equal(row["ended_reason"], reason, "how it was saved")
        if row["span_seconds"] < least:
            raise Failed(f"only {row['span_seconds']} s of about 22 were kept")
        return row
    mac.check("a session survives the app being killed", lambda: after(signal.SIGKILL, "abandoned", 14))
    if not mac.pid():
        mac.start()
    mac.check("a session is saved when the app is told to end", lambda: after(signal.SIGTERM, "stopped", 20))
    if not mac.pid():
        mac.start()


def one_copy(mac):
    def second():
        first = mac.pid()
        subprocess.run(["open", "-n", str(mac.app)], check=True, timeout=30)
        time.sleep(6)
        running = subprocess.run(["pgrep", "-f", str(mac.app / "Contents/MacOS")], capture_output=True, text=True).stdout.split()
        return equal(running, [str(first)], "copies running")
    mac.check("a second copy gives way to the first", second)


def runs_out(mac):
    def to_the_report():
        mac.start_session(minutes=5, goal="Runs out by itself")
        open_stage(mac)
        mac.wait("the session over", lambda: mac.session() is None, 5 * 60 + 30)
        title = mac.wait("the end card", lambda: mac.text("#session-over-title"), 15)
        history = mac.call("get_history")
        equal(history[0]["goal"], "Runs out by itself", "the newest session in History")
        return {"on the page": title, "saved": history[0]}
    def raised_quietly():
        time.sleep(1)
        equal(mac.front(), "Neutral", "the app in front when the session ran out")
        order = [("Supervisor" if w["pid"] == mac.pid() else w["app"]) for w in mac.windows()
                 if w["app"] == "Neutral" or (w["pid"] == mac.pid() and w["w"] >= MAIN_WIDTH)]
        if order[:1] != ["Supervisor"]:
            raise Failed(f"Supervisor's window did not come up over the neutral app, front to back: {order}")
        return order
    if mac.check("a session runs out and says so", to_the_report):
        mac.check("its window comes up without taking the keyboard", raised_quietly)
    close("Neutral")


def screen_off(mac):
    def nothing_counted(turn_off, ready):
        mac.start_session()
        open_stage(mac)
        time.sleep(6)
        # A touch of the mouse would wake the display.
        mac.present = False
        turn_off()
        try:
            mac.wait("the screen off or locked", ready, 15)
        except Failed as error:
            raise RuntimeError(f"not tested: {error}") from None
        time.sleep(3)
        before = mac.session()["metrics"]["focused_seconds"]
        time.sleep(15)
        after = mac.session()["metrics"]["focused_seconds"]
        if after - before > 2:
            raise Failed(f"{after - before} s of 15 counted as focus with nobody able to see the screen")
        return {"focused before": before, "after": after}
    mac.check("a sleeping display counts for nothing", lambda: nothing_counted(
        lambda: subprocess.run(["pmset", "displaysleepnow"], check=True),
        lambda: all(screen["asleep"] for screen in mac.look("screens"))))
    subprocess.run(["caffeinate", "-u", "-t", "3"])
    mac.present = True
    mac.end_session()
    # Last of all: nothing here can type the runner's password.
    mac.check("a locked screen counts for nothing", lambda: nothing_counted(
        lambda: mac.look("key", 12, "cmd", "ctrl"),
        lambda: mac.look("session")["locked"] in (True, 1)))
    mac.end_session()


def after_sleep(mac):
    """The timer, and the card, where they were once the display has slept and is awake again."""
    def kept(ready):
        def test():
            ready()
            before = mac.wait("its window", mac.timer_window, 5)
            mac.present = False
            try:
                subprocess.run(["pmset", "displaysleepnow"], check=True)
                try:
                    mac.wait("the display asleep", lambda: all(screen["asleep"] for screen in mac.look("screens")), 15)
                except Failed as error:
                    raise RuntimeError(f"not tested: {error}") from None
                time.sleep(5)
            finally:
                subprocess.run(["caffeinate", "-u", "-t", "3"])
                mac.present = True
            mac.wait("the display awake", lambda: not any(screen["asleep"] for screen in mac.look("screens")), 15)
            time.sleep(4)
            after = mac.timer_window()
            if not after:
                raise Failed("its window is gone after the display slept")
            return equal([after[k] for k in "xywh"], [before[k] for k in "xywh"], "its place after the display slept")
        return test

    def card():
        mac.start_session(STAGE)
        open_stage(mac)
        card_up(mac, "Neutral")
    for name, ready in (("the session timer", mac.start_session), ("the reminder card", card)):
        mac.check(f"{name} keeps its place after the display sleeps", kept(ready))
        mac.end_session()
        close("Neutral")


CRASHES = Path.home() / "Library/Logs/DiagnosticReports"


def quits_clean(mac):
    def crashes():
        return {path.name for path in CRASHES.glob("*") if "supervisor" in path.name.lower()}

    def reported(before, seconds):
        return mac.wait("a crash report", lambda: sorted(crashes() - before), seconds)

    def none_left():
        before = crashes()
        mac.start_session()
        mac.wait("the session timer", mac.timer_window, 15)
        mac.end_session()
        bring_forward(mac)
        mac.look("key", 12, "cmd")
        mac.gone(10)
        # Again with a card on the screen, ended by the question's own button.
        mac.start()
        mac.start_session(STAGE)
        open_stage(mac)
        card_up(mac, "Neutral")
        mac.call("automation_tray", id="quit")
        mac.wait("the question", lambda: mac.text("#quit-confirm-title"), 8)
        mac.js("setTimeout(() => document.querySelector('[data-action=\"confirm-quit\"]').click(), 200)")
        mac.gone()
        try:
            found = reported(before, 20)
        except Failed:
            return "none, after two ways of quitting"
        raise Failed(f"quitting left {found}")
    mac.check("quitting leaves no crash report", none_left)
    close("Neutral")
    if not mac.pid():
        mac.start()

    # A crash puts up a question of the system's, over everything that is still to be tested.
    subprocess.run(["defaults", "write", "com.apple.CrashReporter", "DialogType", "none"], check=True)

    def told():
        # The control: a real crash has to be seen here, or none means nothing.
        before = crashes()
        os.kill(mac.pid(), signal.SIGABRT)
        mac.gone()
        return reported(before, 60)
    mac.check("a crash does leave a report here", told)


SCENARIOS = {
    "launch": launch, "first_moments": first_moments, "starts": starts, "permission": permission, "sites": sites, "card_buttons": card_buttons, "double_click": double_click, "card_reached": card_reached, "keyboard_to_the_card": keyboard_to_the_card, "card_grows": card_grows,
    "live_bar": live_bar, "timer_in_use": timer_in_use, "safari_full_screen": safari_full_screen, "comes_along": comes_along, "quick_restart": quick_restart, "timer_switch": timer_switch, "held_clicks": held_clicks, "unseen_site": unseen_site, "card_leaves_all": card_leaves_all,
    "card_over_full_screen": card_over_full_screen, "floats": floats, "card_over_an_app": card_over_an_app,
    "corner_timer": corner_timer, "card_when_hidden": card_when_hidden, "closed_window": closed_window,
    "desktop_clicked": desktop_clicked,
    "quitting": quitting, "main_clicked": main_clicked, "question_stays": question_stays, "history_off": history_off, "permission_changes": permission_changes,
    "recovery": recovery, "one_copy": one_copy, "runs_out": runs_out, "chrome": chrome,
    "after_sleep": after_sleep, "quits_clean": quits_clean, "screen_off": screen_off,
}
# Without the permission only what it changes is worth the time.
MISSING = ("launch", "permission", "sites", "card_over_an_app", "corner_timer", "history_off", "unseen_site", "permission_changes", "chrome")


def serve_stand_ins(mac):
    site = mac.out / "site"
    if site.exists():
        return
    site.mkdir()
    (site / "index.html").write_text("<!doctype html><title>Stand-in page</title><h1>Stand-in page</h1><p>Served by this runner.")
    subprocess.run(["sudo", "sh", "-c", f"printf '127.0.0.1 {DISTRACTION} {WORK}\\n' >> /etc/hosts; dscacheutil -flushcache; killall -HUP mDNSResponder"], check=True)
    # -I keeps Python from importing out of the folder it serves. Bound without looking up its own
    # name: that search makes macOS ask whether Python may find devices on the network.
    serve = ("import functools, http.server as h, socketserver, sys; h.HTTPServer.server_bind = socketserver.TCPServer.server_bind; "
             "h.HTTPServer(('127.0.0.1', 80), functools.partial(h.SimpleHTTPRequestHandler, directory=sys.argv[1])).serve_forever()")
    subprocess.Popen(["sudo", "python3", "-I", "-c", serve, str(site)],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    mac.wait("the stand-in site", lambda: "Stand-in" in subprocess.run(
        ["curl", "-s", f"http://{DISTRACTION}/"], capture_output=True, text=True).stdout, 15)


# What draws the system's own questions. One of them in the middle of the screen spoils the
# pictures and takes the keyboard, so nothing under it is judged.
DIALOGS = ("SecurityAgent", "UserNotificationCenter", "CoreServicesUIAgent", "universalAccessAuthWarn")


def clear(mac):
    # The whole list: a password dialog is above the layer `windows` stops at.
    shown = [(w["app"], w["title"], w["w"], w["h"]) for w in mac.look("windows") if w["app"] in DIALOGS and w["w"] > 100]
    if shown:
        raise RuntimeError(f"not tested: a system dialog is on the screen, {shown}")


def refuse_the_network(mac):
    """A browser asks by itself whether it may look for devices on the network. It may not."""
    for w in mac.look("windows"):
        if w["app"] == "UserNotificationCenter" and w["w"] > 100:
            mac.log("a question of macOS, answered with Don't Allow:", mac.look("press", w["pid"], "Don\u2019t Allow"))
            time.sleep(2)


def run(mac, names):
    for name in names:
        mac.log("=====", name)
        try:
            refuse_the_network(mac)
            clear(mac)
            if not mac.pid():
                mac.start()
            if name != "launch":
                mac.skip_first_run()
                mac.end_session()
            SCENARIOS[name](mac)
            # One that came up on the way makes what was just seen worthless.
            clear(mac)
        except Exception as error:
            mac.record(name, "failed" if isinstance(error, Failed) else "broken", traceback.format_exc(limit=5), mac.step(f"{name} stopped"))
            # A clean start for the next scenario, however this one left things.
            if mac.pid():
                os.kill(mac.pid(), signal.SIGKILL)
                mac.gone()
            close("Neutral", "Safari", "Google Chrome")
    counts = {verdict: sum(r["verdict"] == verdict for r in mac.results) for verdict in ("passed", "failed", "broken", "noted")}
    mac.log("=====", counts)
    return 0 if counts["passed"] and not counts["failed"] and not counts["broken"] else 1


# All of them in two drives of about an hour, so a Mac that is lost costs half.
CUT = list(SCENARIOS).index("held_clicks")
# `starts` is only for the build that prints its times (mac-timed).
HALVES = {"first-half": [name for name in list(SCENARIOS)[:CUT] if name != "starts"], "second-half": list(SCENARIOS)[CUT:]}


def main():
    grant.refuse_unless_disposable()
    app, out, mode, *names = sys.argv[1:]
    if mode not in ("missing", "granted"):
        sys.exit(__doc__)
    mac = Mac(app, out)
    mac.granted = mode == "granted"
    if mac.granted:
        grant.grant(str(mac.app), "Accessibility")
    if len(names) == 1:
        names = HALVES.get(names[0], names)
    code = run(mac, names or (SCENARIOS if mac.granted else MISSING))
    if mac.pid():
        mac.stop()
    return code


if __name__ == "__main__":
    sys.exit(main())
