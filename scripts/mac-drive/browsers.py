"""Testing only: how soon the app tells a website in each browser the Mac has, and what pulls a
window by its title bar does. Same arguments as drive.py, whose parts it uses.

    python3 browsers.py Supervisor.app OUT_DIR missing|granted [scenario ...]

The pages are the real https://example.com/ and https://example.org/, so no browser has a warning
of its own to put over them.
"""

import json
import plistlib
import subprocess
import sys
import time
from pathlib import Path

import drive
from drive import DISTRACTION, SITE, WORK, Failed, close, equal

# The app's name, its process, and how it is started without its own first questions.
PLAIN = ["--no-first-run", "--no-default-browser-check"]
BROWSERS = {
    "Google Chrome": ("Google Chrome", PLAIN),
    "Microsoft Edge": ("Microsoft Edge", PLAIN),
    "Brave Browser": ("Brave Browser", PLAIN),
    "Firefox": ("firefox", []),
}
WAIT = 40
# A new Firefox puts its welcome over the page, with terms to agree to. Nobody here agrees to
# anything: the box is not asked for, and Firefox is told to send Mozilla nothing.
FIREFOX = {"browser.preonboarding.enabled": False, "browser.aboutwelcome.enabled": False, "trailhead.firstrun.didSeeAboutWelcome": True,
           "datareporting.policy.dataSubmissionEnabled": False, "browser.shell.checkDefaultBrowser": False,
           "browser.sessionstore.resume_from_crash": False, "browser.startup.homepage_override.mstone": "ignore"}


def version(browser):
    with open(f"/Applications/{browser}.app/Contents/Info.plist", "rb") as file:
        return plistlib.load(file)["CFBundleShortVersionString"]


def here():
    return [name for name in BROWSERS if Path(f"/Applications/{name}.app").exists()]


def shut(browser):
    process = BROWSERS[browser][0] if browser in BROWSERS else browser
    close(process)
    until = time.time() + 20
    while subprocess.run(["pgrep", "-x", process], capture_output=True).stdout and time.time() < until:
        time.sleep(0.5)


def visit(browser, site=None):
    flags = BROWSERS[browser][1] if browser in BROWSERS else []
    subprocess.run(["open", "-a", browser, *([f"https://{site}/"] if site else []), *(["--args", *flags] if flags else [])],
                   check=True, timeout=90)


def opened(mac, browser):
    """Its first launch is checked by macOS for a minute or more, which is no finding about us."""
    flags = BROWSERS[browser][1]
    subprocess.Popen(["open", "-g", "-a", browser, *(["--args", *flags] if flags else [])])
    until = time.time() + 240
    while time.time() < until:
        if any(w["app"] == browser and w["w"] > 300 for w in mac.windows()):
            time.sleep(5)
            mac.step(f"{browser} at its first launch")
            shut(browser)
            if browser == "Firefox":
                for profile in (Path.home() / "Library/Application Support/Firefox/Profiles").iterdir():
                    (profile / "user.js").write_text("".join(f"user_pref({json.dumps(k)}, {json.dumps(v)});\n" for k, v in FIREFOX.items()))
            return True
        subprocess.run(["osascript", "-e", 'tell application "System Events" to tell process "CoreServicesUIAgent" to '
                        'click (first button of window 1 whose name is "Open")'], check=False, capture_output=True, timeout=30)
        time.sleep(4)
    return False


def in_front(mac, browser):
    mac.wait(f"{browser} in front with a window", lambda: mac.front() == browser and any(
        w["app"] == browser and w["w"] > 300 for w in mac.windows()), 40)
    return time.time()


def told(mac, browser, site, since):
    """Seconds from `since` until the app names `site`, and everything it said on the way. Only the
    address can name it: neither page's title does, and the app knows neither site by title."""
    said, until = [], since + WAIT
    while time.time() < until:
        mac.attend()
        focus = mac.focus()
        now = [(focus.get("activity") or {}).get("key"), (focus.get("sample") or {}).get("app_name")]
        if not said or said[-1][1:] != now:
            said.append([round(time.time() - since, 1), *now])
        if now[0] == site:
            return {"s": said[-1][0], "said": said}
        time.sleep(0.2)
    shown = [(w["title"], w["w"], w["h"]) for w in mac.windows() if w["app"] == browser]
    raise Failed(f"{site} not told in {browser} within {WAIT} s; said {said}; its windows {shown}")


def probe(mac, browser):
    """What the app's own reader gets, from a second copy that only reads, and what a plain reader gets."""
    visit(browser)
    file = mac.out / f"probe-{len(mac.results)}.txt"
    subprocess.run(["open", "-n", "-g", str(mac.app), "--env", f"SUPERVISOR_PROBE={file}"], check=True, timeout=30)
    time.sleep(24)
    pid = mac.look("front")["pid"]
    mac.note(f"what reading {browser} gives", {
        "the app's own reader": file.read_text(encoding="utf-8").splitlines()[-45:] if file.exists() else None,
        "a plain reader": mac.look("read", pid), "the same of the main window": mac.look("read", pid, "main"), "trusted": mac.look("trusted")})


def told_check(mac, name, browser, site, act):
    """`act` brings the page up and returns the moment to count from."""
    if mac.check(f"{browser}: {name}", lambda: told(mac, browser, site, act())):
        return True
    probe(mac, browser)
    return False


def one_browser(mac, browser):
    mac.note(f"{browser} is here", version(browser))
    if not opened(mac, browser):
        return mac.note(f"{browser} not tested, it never opened a window", [(w["app"], w["title"]) for w in mac.look("windows")][:12])

    def app_first():
        visit(browser, DISTRACTION)
        return in_front(mac, browser)

    def browser_first():
        mac.stop()
        visit(browser, DISTRACTION)
        in_front(mac, browser)
        time.sleep(8)
        mac.start()
        mac.skip_first_run()
        mac.start_session(SITE)
        visit(browser)
        return in_front(mac, browser)

    def allowed_later():
        mac.stop()
        drive.grant.revoke(str(mac.app), "Accessibility")
        mac.start()
        mac.skip_first_run()
        equal(mac.call("get_capture_access")["permissions"]["accessibility"], "missing", "the permission before")
        visit(browser, DISTRACTION)
        in_front(mac, browser)
        mac.start_session(SITE)
        visit(browser)
        in_front(mac, browser)
        time.sleep(8)
        equal((mac.focus().get("activity") or {}).get("key"), "other-websites", "what is told without the permission")
        since = time.time()  # writing the row takes two seconds or more of what is counted
        drive.grant.grant(str(mac.app), "Accessibility")
        mac.look("announce", "com.apple.accessibility.api")
        return since

    def keys(*words):
        def act():
            mac.look("key", *words)
            return time.time()
        return act

    def page(site):
        def act():
            visit(browser, site)
            return time.time()
        return act

    for turn in (1, 2):
        shut(browser)
        if not mac.session():
            mac.start_session(SITE)
        good = told_check(mac, f"opened with the app already running, {turn} of 2", browser, DISTRACTION, app_first)
        if good and turn == 1:
            mac.check(f"{browser}: the reminder card comes", lambda: drive.card_up(mac, DISTRACTION))
        mac.end_session()
        shut(browser)
        told_check(mac, f"open before the app, {turn} of 2", browser, DISTRACTION, browser_first)
        mac.end_session()
        shut(browser)
        told_check(mac, f"the permission given while it is open, {turn} of 2", browser, DISTRACTION, allowed_later)
        mac.end_session()
        if mac.call("get_capture_access")["permissions"]["accessibility"] != "granted":
            mac.stop()
            mac.start()
            mac.skip_first_run()

    # Tabs beside each other, then two windows.
    mac.start_session(SITE)
    visit(browser, DISTRACTION)
    in_front(mac, browser)
    told_check(mac, "another tab opened", browser, WORK, page(WORK))
    for turn in (1, 2, 3):
        told_check(mac, f"back to the first tab, {turn} of 3", browser, DISTRACTION, keys(48, "ctrl", "shift"))
        told_check(mac, f"to the second tab, {turn} of 3", browser, WORK, keys(48, "ctrl"))
    mac.look("key", 48, "ctrl", "shift")
    time.sleep(2)
    mac.look("key", 45, "cmd")
    time.sleep(3)
    mac.note(f"{browser}: an empty new window", mac.focus().get("activity"))
    told_check(mac, "a page in a second window", browser, WORK, page(WORK))
    for turn in (1, 2, 3):
        told_check(mac, f"back to the first window, {turn} of 3", browser, DISTRACTION, keys(50, "cmd"))
        told_check(mac, f"to the second window, {turn} of 3", browser, WORK, keys(50, "cmd"))

    def away_and_back():
        drive.open_stage(mac)
        drive.stay(mac, 60)
        visit(browser)
        return in_front(mac, browser)
    told_check(mac, "after a minute in another app", browser, WORK, away_and_back)
    drive.close("Neutral")
    for site in ("en.wikipedia.org/wiki/World_War_II", "www.youtube.com"):
        visit(browser, site)
        time.sleep(12)
        mac.note(f"{browser}: a heavy page, {site}", {"told": mac.focus().get("activity"), "title": (mac.focus().get("sample") or {}).get("window_title")})
    mac.end_session()
    shut(browser)


def browsers(mac):
    for browser in here():
        one_browser(mac, browser)


def chrome_only(mac):
    one_browser(mac, "Google Chrome")


def firefox_only(mac):
    one_browser(mac, "Firefox")


def not_chrome(mac):
    for browser in here():
        if browser != "Google Chrome":
            one_browser(mac, browser)


def own_warning(mac):
    """What the app says while Chrome's own warning about http is the window in front, as in run
    52851353315. A real site that has no https, so Chrome asks."""
    browser = "Google Chrome"
    shut(browser)
    mac.start_session(SITE)
    subprocess.run(["open", "-a", browser, "http://neverssl.com/", "--args", *PLAIN], check=True, timeout=90)
    in_front(mac, browser)
    time.sleep(12)
    mac.note("under Chrome's own warning", {
        "told": mac.focus().get("activity"), "a plain reader": mac.look("read", mac.look("front")["pid"]),
        "the same of the main window": mac.look("read", mac.look("front")["pid"], "main"),
        "windows": [(w["title"], w["w"], w["h"]) for w in mac.windows() if w["app"] == browser]})
    mac.look("key", 53)  # Escape, which puts the warning away
    time.sleep(8)
    mac.note("and after Escape", {"told": mac.focus().get("activity"), "windows": [(w["title"], w["w"], w["h"]) for w in mac.windows() if w["app"] == browser]})
    mac.end_session()
    shut(browser)


def notice(mac):
    """Without the permission: what the timer and the main window say with each browser in front."""
    if mac.granted:
        mac.stop()
        drive.grant.revoke(str(mac.app), "Accessibility")
        mac.start()
        mac.skip_first_run()
        mac.check("the permission is gone", lambda: equal(
            mac.call("get_capture_access")["permissions"]["accessibility"], "missing", "the permission"))
    for browser in ["Safari", *here()]:
        if browser != "Safari" and not opened(mac, browser):
            mac.note(f"{browser} not tested, it never opened a window", None)
            continue
        # Started again: the last session's "Session done." stays over a page that didn't start the next one.
        mac.stop()
        mac.start()
        mac.skip_first_run()
        mac.start_session(SITE)
        visit(browser, DISTRACTION)
        in_front(mac, browser)
        time.sleep(8)
        mac.check(f"{browser}: the site is not told without the permission", lambda: equal(
            (mac.focus().get("activity") or {}).get("key"), "other-websites", "told"))
        mac.note(f"{browser}: what the timer says", mac.text(".overlay-shell", "overlay"))
        drive.bring_forward(mac)
        mac.check(f"{browser}: the main window says why", lambda: mac.wait(
            "the Accessibility notice", lambda: "Accessibility" in (mac.text(".notice-access") or "") and mac.text(".notice-access"), 10))
        mac.end_session()
        shut(browser)
    if mac.granted:
        mac.stop()
        drive.grant.grant(str(mac.app), "Accessibility")
        mac.start()


def pulls(mac):
    """The same pull, 300 to the left and 200 down, for the timer, our main window and another app's
    window, from the same place: first with the top edge level with another window's, as the timer
    starts out on a small screen, then with that window well away."""
    def put(process, title, x, y, size=None):
        words = f'set position of window "{title}" to {{{x}, {y}}}'
        if size:
            words += f'\nset size of window "{title}" to {{{size[0]}, {size[1]}}}'
        mac.script(f'tell application "System Events" to tell (first process whose {process})\n{words}\nend tell')
        time.sleep(0.5)

    ours, theirs = f'bundle identifier is "{drive.IDENTIFIER}"', 'name is "Neutral"'
    stage = lambda: next(w for w in mac.windows() if w["app"] == "Neutral")
    mac.start_session()
    mac.wait("the session timer", mac.timer_window, 15)
    mac.note("the screens", mac.look("screens"))
    drive.open_stage(mac)
    corner, main = mac.timer_window(), mac.main_window()
    x, top, away = corner["x"], corner["y"], corner["y"] + 330
    size = (corner["w"], corner["h"])

    def pull(window):
        before = window()
        at = before["x"] + before["w"] / 2, before["y"] + 12
        pointer = mac.look("drag", *at, at[0] - 300, at[1] + 200)
        time.sleep(2)
        after = window()
        return {"from": [before["x"], before["y"]], "pointer": [round(pointer["to"][i] - pointer["from"][i]) for i in (0, 1)],
                "moved": [after["x"] - before["x"], after["y"] - before["y"]]}

    for turn in (1, 2):
        put(theirs, "Neutral window", 60, away + 60)
        put(ours, "Supervisor", main["x"], top)
        put(ours, "Session timer", x, top)
        mac.note(f"the timer, level with our main window, {turn}", pull(mac.timer_window))
        put(ours, "Supervisor", main["x"], away)
        put(ours, "Session timer", x, top)
        mac.note(f"the timer, no window level with it, {turn}", pull(mac.timer_window))
        # Another app's window of the same size in the timer's place, the timer out of the way.
        put(ours, "Session timer", 0, away + 100)
        put(theirs, "Neutral window", x, top, size)
        mac.note(f"another app's window, no window level with it, {turn}", pull(stage))
        put(ours, "Supervisor", main["x"], top)
        put(theirs, "Neutral window", x, top, size)
        mac.note(f"another app's window, level with our main window, {turn}", pull(stage))
        put(theirs, "Neutral window", 60, away + 60, (400, 200))
        put(ours, "Supervisor", 320, top)
        drive.bring_forward(mac)
        mac.note(f"our main window, no window level with it, {turn}", pull(mac.main_window))
        put(theirs, "Neutral window", 60, top, (400, 200))
        put(ours, "Supervisor", 320, top)
        drive.bring_forward(mac)
        mac.note(f"our main window, level with another app's, {turn}", pull(mac.main_window))
        subprocess.run(["open", str(mac.stage_app)], check=True, timeout=30)
        time.sleep(1)
    # As in runs 52877669549 and 52886096260, where the timer went half as far down as it was pulled:
    # our main window and a big window of another app where they stood. Then a second window of that
    # other app in the timer's place.
    put(theirs, "Neutral window", 230, 40, (760, 508))
    put(ours, "Supervisor", main["x"], top)
    subprocess.run(["open", "-n", str(mac.stage_app), "--args", "stage", "Second window", "600", "corner", str(mac.out / "second.txt")], check=True, timeout=30)
    time.sleep(3)
    second = theirs + ' and name of window 1 is "Second window"'
    small = lambda: next(w for w in mac.windows() if w["title"] == "Second window")
    for turn in (1, 2):
        put(second, "Second window", 20, away + 120, size)
        put(ours, "Session timer", x, top)
        mac.note(f"the timer, as in the old runs, {turn}", pull(mac.timer_window))
        put(ours, "Session timer", 0, away + 150)
        put(second, "Second window", x, top, size)
        mac.note(f"another app's window in its place, as in the old runs, {turn}", pull(small))
    put(ours, "Supervisor", main["x"], main["y"])
    mac.check("the pulls were made", lambda: equal(bool(mac.timer_window()), True, "the timer still there"))
    mac.end_session()
    close("Neutral")


drive.SCENARIOS.update(browsers=browsers, chrome_only=chrome_only, firefox_only=firefox_only, not_chrome=not_chrome, own_warning=own_warning, notice=notice, pulls=pulls)

if __name__ == "__main__":
    sys.exit(drive.main())
