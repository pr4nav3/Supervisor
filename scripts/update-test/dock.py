"""Quit from the Dock on a Mac, on top of mac-harness's driver, which is used as it is.

    python3 dock.py Supervisor.app OUT_DIR granted dock_quit
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "mac-drive"))
import drive  # noqa: E402
from drive import IDENTIFIER, Failed, bring_forward, equal, open_stage  # noqa: E402

REPORTS = Path.home() / "Library/Logs/DiagnosticReports"


def osascript_quit(mac):
    began = time.time()
    done = subprocess.run(["osascript", "-e", f'tell application id "{IDENTIFIER}" to quit'], capture_output=True, text=True, timeout=150)
    told = {"exit": done.returncode, "said": (done.stdout + done.stderr).strip(), "seconds": round(time.time() - began, 2)}
    mac.log("osascript", told)
    return told


def dock_menu(mac):
    """Quit in the Dock's own menu, chosen by its name."""
    icon = 'UI element "Supervisor" of list 1 of process "Dock"'
    try:
        mac.script(f'tell application "System Events" to perform action "AXShowMenu" of {icon}')
        time.sleep(1)
        mac.script(f'tell application "System Events" to get name of menu items of menu 1 of {icon}')
    except (Failed, subprocess.SubprocessError) as error:
        mac.log("AXShowMenu did not do it, right-click instead:", error)
        x, y, w, h = map(int, mac.script(f'tell application "System Events" to get {{position, size}} of {icon}').split(", "))
        mac.look("right-click", x + w // 2, y + h // 2)
        time.sleep(1)
    names = mac.script(f'tell application "System Events" to get name of menu items of menu 1 of {icon}')
    mac.step("the Dock's menu")
    mac.script(f'tell application "System Events" to click menu item "Quit" of menu 1 of {icon}')
    return names


def seen(mac, what):
    """The question is up, and the person sees it: Supervisor in front, nothing over its window."""
    mac.wait(f"the question after {what}", lambda: mac.text("#quit-confirm-title") == "End this session and quit?", 8)
    mac.wait("the main window", mac.main_window, 5)
    mac.wait("Supervisor in front", lambda: mac.look("front")["bundle"] == IDENTIFIER, 5)
    time.sleep(1)
    everything, pid = mac.windows(), mac.pid()
    at = next(index for index, w in enumerate(everything) if w["pid"] == pid and w["w"] >= drive.MAIN_WIDTH)
    over = [w["app"] for w in everything[:at] if w["pid"] != pid and drive.overlaps(w, everything[at])]
    equal(over, [], "windows over the question")
    if not mac.session():
        raise Failed("the session was already over")


def cancelled(mac):
    if mac.pid() and mac.text("#quit-confirm-title"):
        mac.press("cancel-quit")


def ready(mac, session=True):
    if not mac.pid():
        mac.start()
        mac.skip_first_run()
    if session and not mac.session():
        mac.start_session()
    if not session:
        mac.end_session()


def dock_quit(mac):
    tool = mac.out / "ask_quit"
    subprocess.run(["clang", "-fobjc-arc", "-framework", "Cocoa", "-framework", "ApplicationServices",
                    "-o", str(tool), str(HERE / "ask_quit.m")], check=True)

    def send(reason, *how):
        done = subprocess.run([str(tool), str(mac.pid()), reason, *how], capture_output=True, text=True, timeout=60)
        mac.log("quit event", reason, *how, done.stdout.strip(), done.stderr.strip())
        return json.loads(done.stdout)

    crashes = set(REPORTS.glob("*upervisor*")) if REPORTS.exists() else set()

    # Proof 1: an event without a reason is ours, not AppKit's.
    ready(mac)
    told = {}

    def asks():
        told.update(osascript_quit(mac))
        seen(mac, "a quit event")
        return told
    if not mac.check("a quit event during a session asks", asks, lambda: cancelled(mac)) and os.environ.get("MUST_ASK"):
        raise Failed("AppKit's own handler answered: nothing after this means anything")
    ready(mac)

    def kept():
        time.sleep(3)
        return equal(bool(mac.pid() and mac.session() and mac.text("#quit-confirm-title") is None), True, "the session goes on after Cancel")
    mac.check("Cancel keeps the session", kept)

    # Proof 2: with a reason the app ends at once, session or not, question up or not.
    for reason in ("logo", "rlgo", "rest", "shut", "quia"):
        def ends():
            ready(mac)
            time.sleep(4)
            began = time.time()
            answer = send(reason)
            mac.wait("the app to exit", lambda: mac.pid() is None, 5)
            took = round(time.time() - began, 1)
            row = mac.last_session()
            equal(row["ended_reason"], "stopped", "how the session was saved")
            return {"exit after s": took, "answer": answer, "session": row}
        mac.check(f"a quit event with the reason {reason} ends the app at once", ends)

    for reason in ("rlgo", "rest", "shut"):
        def ends_too():
            ready(mac)
            time.sleep(4)
            answer = send(reason, "parameter")
            mac.wait("the app to exit", lambda: mac.pid() is None, 5)
            return {"answer": answer, "session": equal(mac.last_session()["ended_reason"], "stopped", "how the session was saved")}
        mac.check(f"the reason {reason} as a parameter ends the app at once", ends_too)
    if os.environ.get("REASONS_ONLY"):
        return

    def ends_over_the_question():
        ready(mac)
        osascript_quit(mac)
        mac.wait("the question", lambda: mac.text("#quit-confirm-title"), 8)
        send("rlgo")
        mac.wait("the app to exit", lambda: mac.pid() is None, 5)
        return equal(mac.last_session()["ended_reason"], "stopped", "how the session was saved")
    mac.check("a log out ends the app while the question is up", ends_over_the_question)

    # The Dock's own menu.
    ready(mac)

    def by_dock():
        names = dock_menu(mac)
        seen(mac, "Quit in the Dock's menu")
        return names
    mac.check("Quit in the Dock's menu asks", by_dock, lambda: cancelled(mac))

    # The question is seen wherever the main window was.
    def visible(on):
        mac.script('tell application "System Events" to set visible of (first process whose bundle identifier is '
                   f'"{IDENTIFIER}") to {str(on).lower()}')

    def minimized():
        mac.script(f'tell application "System Events" to tell (first process whose bundle identifier is "{IDENTIFIER}") '
                   'to set value of attribute "AXMinimized" of (first window whose name is "Supervisor") to true')

    def in_front():
        open_stage(mac)
        mac.wait("the other app in front", lambda: mac.front() == "Neutral", 8)

    def out_of_sight():
        mac.wait("the main window out of sight", lambda: mac.main_window() is None, 8)

    for name, put in (("with another app in front", in_front),
                      ("with Supervisor hidden", lambda: (visible(False), out_of_sight(), in_front())),
                      ("with the main window minimized", lambda: (minimized(), out_of_sight(), in_front()))):
        def shown():
            ready(mac)
            put()
            mac.step(f"before Quit, {name}")
            osascript_quit(mac)
            seen(mac, f"a quit event {name}")
            return "in front"
        mac.check(f"the question is seen {name}", shown, lambda: cancelled(mac))
        drive.close("Neutral")

    def one_question():
        ready(mac)
        osascript_quit(mac)
        mac.wait("the question", lambda: mac.text("#quit-confirm-title"), 8)
        osascript_quit(mac)
        dock_menu(mac)
        bring_forward(mac)
        mac.look("key", 12, "cmd")
        time.sleep(1)
        shown = mac.js("return document.querySelectorAll('#quit-confirm-title').length")
        equal(shown, 1, "questions on the page after four quits")
        mac.press("cancel-quit")
        time.sleep(1)
        return equal(mac.text("#quit-confirm-title"), None, "a question left after one Cancel")
    mac.check("more quits while it asks don't stack questions", one_question, lambda: cancelled(mac))

    # The same time is saved as with Cmd-Q.
    def counted(ask):
        ready(mac, session=False)
        mac.start_session()
        began = time.time()
        time.sleep(15)
        ask()
        mac.wait("the question", lambda: mac.text("#quit-confirm-title"), 8)
        time.sleep(5)
        mac.js("setTimeout(() => document.querySelector('[data-action=\"confirm-quit\"]').click(), 200)")
        mac.gone()
        return round(time.time() - began, 1), mac.last_session()

    def same_time():
        def cmd_q():
            bring_forward(mac)
            mac.look("key", 12, "cmd")
        found = {}
        for name, ask in (("Cmd-Q", cmd_q), ("Dock", lambda: osascript_quit(mac))):
            wall, row = counted(ask)
            equal(row["ended_reason"], "stopped", f"how {name} saved the session")
            found[name] = {"wall": wall, **row}
        for name, row in found.items():
            if abs(row["wall"] - row["span_seconds"]) > 5:
                raise Failed(f"{name}: {row['span_seconds']} s kept of {row['wall']}: {found}")
        return found
    mac.check("the session's time is kept as with Cmd-Q", same_time)

    def at_once():
        ready(mac, session=False)
        told = osascript_quit(mac)
        mac.gone(5)
        return told
    mac.check("a quit event without a session quits at once", at_once)

    def none_crashed():
        time.sleep(10)
        now = set(REPORTS.glob("*upervisor*")) if REPORTS.exists() else set()
        return equal([str(path.name) for path in now - crashes], [], "crash reports")
    ready(mac, session=False)
    mac.check("no crash report from any of it", none_crashed)


drive.SCENARIOS["dock_quit"] = dock_quit

if __name__ == "__main__":
    subprocess.run(["defaults", "write", "com.apple.CrashReporter", "DialogType", "none"], check=True)
    sys.exit(drive.main())
