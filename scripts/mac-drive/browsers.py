"""How soon the app tells a website in each browser the Mac has, and what it says without the
permission. Same arguments as drive.py, whose parts it uses; on a Mac of its own, as drive.py puts
stand-ins in the place of these sites.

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
MENU_LAYER = 101  # NSPopUpMenuWindowLevel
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


def page_menu(mac):
    """The page is never loaded again by a key, and the browser's own menu, which can load it again,
    comes only for text. In this file because the pretend Mac of pretend.py has no such menus."""
    look = mac.look

    def spot(find, page="main"):
        """The middle on the screen of what `find`, in the page, gives."""
        outside = mac.main_window() if page == "main" else mac.timer_window()
        at = mac.js(f"const it = {find}; it.scrollIntoView?.({{ block: 'nearest' }}); const r = it.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2, innerHeight]", page)
        return outside["x"] + at[0], outside["y"] + outside["h"] - at[2] + at[1]

    def typed():
        return mac.js("return document.querySelector('#rule-name')?.value ?? null")

    def key(code, *held):
        look("key", code, *held)
        time.sleep(0.4)

    def half_typed():
        if typed() is not None:
            mac.stop(), mac.start(), mac.skip_first_run()
        drive.bring_forward(mac)
        mac.js("window.driveStays = 1; document.querySelector('[data-tab=\"settings\"]').click();")
        time.sleep(1)
        mac.js("document.querySelector('[data-rule-action=\"add\"]').click()")
        time.sleep(1)
        look("click", *spot("document.querySelector('#rule-name')"))
        for code in (7, 16, 6):
            key(code)
        equal(typed(), "xyz", "the name as typed")

    def kept(*pressed):
        def test():
            half_typed()
            key(*pressed)
            time.sleep(3)
            stays, name = mac.js("return window.driveStays ?? null"), typed()
            if (stays, name) != (1, "xyz"):
                raise Failed(f"the page was loaded again or the text is gone: {stays}, {name!r}")
        return test

    def menu(place, way="right-click", press=()):
        """The items of the menu that a right click brings, or None."""
        look(way, *place)
        time.sleep(1)
        up = [w for w in look("windows", "all") if w["pid"] == mac.pid() and w["layer"] == MENU_LAYER]
        found = look("menu", mac.pid(), up[0]["x"] + 20, up[0]["y"] + 16, *press).get("items", "a menu that can't be read") if up else None
        mac.step(f"after a {way}")
        if not press:
            look("key", 53)
        time.sleep(0.5)
        return found

    def none_at(find, page="main", before=lambda: None, or_for_its_word=False):
        def test():
            seen = {}
            for way in ("right-click", "ctrl-click"):
                before()  # each time: the Escape that closes a menu closes the start screen too
                seen[way] = menu(spot(find, page), way)
            # WebKit selects the word under the pointer by itself, and then its menu has Copy.
            if any(items and not (or_for_its_word and "Copy" in items and not any("reload" in item.lower() for item in items)) for items in seen.values()):
                raise Failed(f"a menu came: {seen}")
            return seen
        return test

    def for_text(find, needs, before=lambda: None):
        def test():
            before()
            items = menu(spot(find))
            if any("reload" in item.lower() for item in items or []) or (needs and needs not in (items or [])):
                raise Failed(f"the menu has {items}")
            return items
        return test

    def pasted():
        half_typed()
        key(0, "cmd"), key(8, "cmd"), key(7)
        equal(typed(), "x", "the name typed over")  # a right click selects the word, so Paste replaces it
        place = spot("document.querySelector('#rule-name')")
        items = menu(place, press=("Paste",))
        name = typed()
        if name != "xyz":
            raise Failed(f"after Paste in the menu {items} the name is {name!r}")
        return items

    def edited():
        half_typed()
        seen = []
        for held in ((0, 8), (124, 9), (0, 7), (6,)):  # all and copy; to the end and paste; all and cut; undo
            for code in held:
                key(code, *(() if code == 124 else ("cmd",)))
            seen.append(typed())
        equal(seen, ["xyz", "xyzxyz", "", "xyzxyz"], "the name after copy, paste, cut and undo")
        where = "return document.activeElement?.id || document.activeElement?.textContent?.trim()"
        before = mac.js(where)
        key(48)
        after_tab = mac.js(where)
        if after_tab == before:
            raise Failed(f"Tab stays on {before}")
        look("click", *spot("document.querySelector('#rule-name')"))
        key(36)
        return {"Tab goes to": after_tab, "after Enter the dialog says": mac.js("return document.querySelector('[data-rule-form]')?.innerText ?? null")}

    def go(tab):
        return lambda: (drive.bring_forward(mac), mac.js(f"document.querySelector('[data-tab=\"{tab}\"]').click()"), time.sleep(1))

    def start_screen():
        go("session")()
        mac.press("open-preflight")
        mac.wait("the start screen", lambda: mac.js("return !!document.querySelector('#preflight-duration')"), 10)

    def selected():
        go("session")()
        mac.js("const it = document.querySelector('.share-hint'), all = document.createRange(); all.selectNodeContents(it); getSelection().removeAllRanges(); getSelection().addRange(all);")

    for name, pressed in (("Cmd-R", (15, "cmd")), ("Cmd-Shift-R", (15, "cmd", "shift")), ("F5", (96,))):
        mac.check(f"{name} keeps the page and the text", kept(*pressed))
    mac.check("the Name field has its menu, and Paste in it works", pasted)
    mac.check("the Name field's menu cannot load the page again", for_text("document.querySelector('#rule-name')", "Paste", half_typed))
    mac.check("copy, paste, cut, undo, Tab and Enter work", edited)
    mac.stop(), mac.start(), mac.skip_first_run()
    mac.check("no menu on empty space", none_at("({ getBoundingClientRect: () => ({ x: innerWidth - 30, y: innerHeight - 30, width: 4, height: 4 }) })", before=go("session")))
    mac.check("no menu on a button, or only one for its word", none_at("document.querySelector('[data-tab=\"session\"]')", before=go("session"), or_for_its_word=True))
    mac.check("selected text has its menu with Copy, without Reload", for_text("document.querySelector('.share-hint')", "Copy", selected))
    mac.check("a word that is not selected has no menu that loads the page again", for_text("document.querySelector('.share-hint')", None, go("session")))
    mac.check("no menu on the minutes slider", none_at("document.querySelector('#preflight-duration')", before=start_screen))
    mac.stop(), mac.start(), mac.skip_first_run()
    mac.start_session()
    time.sleep(3)
    mac.check("no menu on the session timer", none_at("document.querySelector('.overlay-shell')", "overlay"), mac.end_session)


def late_sound(mac):
    """The Session done card waits for its line to sound, and headphones can take seconds to wake. It
    must not come over what the person has started meanwhile, and must come for who waits."""
    def ended(seconds, *twice):
        """A session ended by hand, whose closing line sounds that much later. `twice` is the gap of a double click."""
        mac.stop(), mac.start(), mac.skip_first_run()
        drive.bring_forward(mac)
        mac.start_session(goal="before")
        time.sleep(4)
        mac.js("const play = HTMLMediaElement.prototype.play; HTMLMediaElement.prototype.play = function () "
               f"{{ return new Promise((done) => setTimeout(done, {1000 * seconds})).then(() => play.call(this)); }};")
        mac.wait("End session", lambda: mac.text('[data-action="stop"]'), 5)
        mac.js("window.driveCards = []; setInterval(() => { const up = !!document.querySelector('#session-over-title'), had = window.driveCards; "
               "if (up !== !!had.at(-1)?.[0]) had.push([up, Date.now()]); }, 8);"
               "window.driveClicks = []; addEventListener('click', (e) => window.driveClicks.push([e.detail, Date.now()]), true);")
        if twice:
            mac.click("stop", "main", hold=twice, job="double")
        else:
            mac.click("stop", "main")
        mac.wait("the session over", lambda: not mac.session(), 5)

    def gone_on(seconds):
        def test():
            ended(seconds)
            mac.js("document.querySelector('[data-tab=\"session\"]').click()")  # the report is open
            mac.wait("the home page", lambda: mac.text('[data-action="open-preflight"]'), 5)
            mac.click("open-preflight", "main")
            mac.wait("the goal box", lambda: mac.js("return document.activeElement?.id === 'preflight-goal'"), 5)
            mac.look("key", 0, "cmd")
            for code in (13, 15, 34, 17, 14):  # a real word: macOS corrects the others
                mac.look("key", code)
                time.sleep(0.3)
            over, goal = mac.text("#session-over-title"), mac.js("return document.querySelector('#preflight-goal')?.value ?? null")
            mac.step(f"typed, the sound {seconds} s late")
            mac.click("confirm-start-session", "main")
            time.sleep(seconds + 2)
            session = mac.session()
            # macOS may begin it with a capital by itself.
            seen = {"typed": (goal or "").lower(), "the card over it": over, "the session": session and session["goal"].lower(), "a card after Start": mac.text("#session-over-title")}
            if seen != {"typed": "write", "the card over it": None, "the session": "write", "a card after Start": None}:
                raise Failed(f"{seen}")
            return seen
        return test

    def who_waits():
        ended(2)
        began = time.time()
        mac.wait("the card", lambda: mac.text("#session-over-title"), 8)
        return f"the card came {time.time() - began:.1f} s after the session ended"

    def pressed_twice(seconds, gap):
        def test():
            ended(seconds, gap)
            time.sleep(seconds + 3)
            clicks, cards = mac.js("return [window.driveClicks, window.driveCards]")
            first = clicks[0][1] if clicks else 0
            seen = {"clicks, which of a double click and at ms": [[which, at - first] for which, at in clicks],
                    "the card came or went at ms": [["came" if up else "went", at - first] for up, at in cards]}
            if [which for which, at in clicks] != [1, 2]:
                raise RuntimeError(f"not tested: no double click came, {seen}")
            if [up for up, at in cards] != [True]:
                raise Failed(f"the card did not come and stay: {seen}")
            return seen
        return test

    # Longer than macOS allows by default, and within what a person can set: the second click then
    # falls on the card for certain.
    for seconds, gap in ((0, 0.1), (0, 0.2), (0, 0.35), (2, 0.2), (0, 1), (0, 1.5)):
        mac.check(f"End session pressed twice, {gap} s apart, the closing line {seconds} s late: the card stays", pressed_twice(seconds, gap))
    for seconds in (2, 4):
        mac.check(f"the next session begins as typed, with the closing line {seconds} s late", gone_on(seconds), mac.end_session)
    mac.check("the Session done card still comes, late, for who waits", who_waits)


def round_about(mac):
    """Two distractions, and a switch to the other in the last second before the reminder: it still
    comes, on the one in front. Lost, the wait of 30 s starts over there."""
    other = {"target": "app", "value": "Other"}

    def forward(name):
        bundle = {"Neutral": mac.stage_app, "Other": mac.other_app}.get(name, f"/System/Applications/{name}.app")
        subprocess.run(["open", str(bundle)], check=True, timeout=30)

    def both_open():
        subprocess.run(["open", str(mac.other_app), "--args", "stage", "Other window", "900"], check=True, timeout=30)
        # Still on its way, it would come over the next one.
        mac.wait("Other in front", lambda: mac.front() == "Other", 30)
        drive.open_stage(mac)

    def switched(first, then):
        def test():
            both_open()
            forward(first)
            mac.wait(f"{first} in front", lambda: mac.front() == first, 10)
            mac.start_session(drive.STAGE, other)
            forward(first)
            until = time.time() + 60
            while (waited := mac.focus().get("seconds_on_current_window") or 0) < 29:
                if time.time() > until:
                    raise RuntimeError(f"not tested: {first} never counted up to 29 s, {mac.focus()}")
                time.sleep(0.05)
            if waited > 29 or mac.text(".interrupt-alert h2", "overlay"):
                raise RuntimeError(f"not tested: first seen at {waited} s, too late to switch before the reminder")
            forward(then)
            switch = time.time()
            mac.wait("the card", lambda: mac.text(".interrupt-alert h2", "overlay"), 50)
            after, words = time.time() - switch, mac.text(".interrupt-alert h2", "overlay")
            mac.step(f"{first} to {then}")
            if words == f"You opened {first}.":
                raise RuntimeError(f"not tested: the reminder came before the switch, on {first}")
            if after > 8 or words != f"You opened {then}.":
                raise Failed(f"the card came {after:.1f} s after the switch and says {words!r}")
            return f"{words} {after:.1f} s after the switch"
        return test

    def three_in_turn():
        """Another one every 10 s: the wait of 30 s ends as the fourth look begins."""
        names = ["Neutral", "Other", "Calculator"]
        forward("Calculator")
        both_open()
        mac.start_session(drive.STAGE, other, {"target": "app", "value": "Calculator"})
        forward("Neutral")
        mac.wait("Neutral counted", lambda: mac.focus().get("distracting"), 10)
        began, turns = time.time() - (mac.focus().get("seconds_on_current_window") or 0), 1
        while not (words := mac.text(".interrupt-alert h2", "overlay")):
            if time.time() > began + 100:
                raise Failed("no reminder in 100 s")
            if time.time() > began + 10 * turns - 0.5:  # so the wait ends just after a switch
                forward(names[turns % 3])
                turns += 1
            time.sleep(0.05)
        after = time.time() - began
        mac.step("the first reminder of three in turn")
        if after > 36:
            raise Failed(f"the first reminder came after {after:.1f} s: {words!r}")
        return f"{words} after {after:.1f} s"

    for turn in range(2):
        mac.check(f"three distractions in turn, another every 10 s: the first reminder in time, {turn + 1}", three_in_turn, mac.end_session)
        drive.close("Neutral", "Other", "Calculator")
    for turn in range(3):
        for first, then in (("Neutral", "Other"), ("Other", "Neutral")):
            mac.check(f"a switch from {first} to {then} just before the reminder keeps it, {turn + 1}", switched(first, then), mac.end_session)
            drive.close("Neutral", "Other")


KEYS = dict(zip("asdfhgzxcvbqweryt", (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 13, 14, 15, 16, 17)), o=31, u=32, i=34, p=35, l=37, j=38, k=40, n=45, m=46)
KEYS["."] = 47
# Two words that are no words, and two apps a dictionary has hardly heard of.
NAMES = ("xyzxyz", "teh", "kodi", "plexamp")
MORE_NAMES = (*NAMES, "recieve", "adress", "wich", "dont")


def new_name(mac):
    """Only the name given after a session, with more words, beside the same in plain fields."""
    spelling(mac, only_after=True)


def spelling(mac, only_after=False):
    """macOS corrects what is typed. In a distraction's fields that would be an app nobody catches.
    The goal box is the control: if nothing is corrected there, this Mac corrects nothing."""
    look = mac.look
    names = MORE_NAMES if only_after else NAMES

    def click(find):
        outside = mac.main_window()
        at = mac.js(f"const it = {find}; if (!it) return null; it.scrollIntoView?.({{ block: 'nearest' }}); const r = it.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2, innerHeight]")
        if not at:
            raise RuntimeError(f"not tested: the page has no {find}")
        look("click", outside["x"] + at[0], outside["y"] + outside["h"] - at[2] + at[1])
        time.sleep(0.4)

    def typed(find, text):
        click(find)
        look("key", 0, "cmd")
        for letter in text:
            look("key", KEYS[letter])
            time.sleep(0.1)
        time.sleep(1)  # the correction is offered now
        return mac.js(f"return {find}.value")

    def one(selector):
        return f"document.querySelector({json.dumps(selector)})"

    def fresh(tab):
        mac.stop(), mac.start(), mac.skip_first_run()
        drive.bring_forward(mac)
        mac.js(f"document.querySelector('[data-tab=\"{tab}\"]').click()")
        time.sleep(1)

    def told(name, seen, what="saved"):
        """Changed by more than a capital: that name is not what was typed."""
        changed = {way: words for way, words in seen.items() if not words or any(word.lower() != name for word in words[what])}
        if changed:
            raise Failed(f"typed {name!r}, and it became {changed}")
        return seen

    # The control, and plain fields with the attributes a repair could use. The names of a voice and
    # of an app after a session stand in the page like the first of these.
    kinds = {"no attribute": "", "spellcheck=false": 'spellcheck="false"', "autocorrect=off": 'autocorrect="off"',
             "autocorrect and autocapitalize off": 'autocorrect="off" autocapitalize="off"'}
    if only_after:
        kinds = dict(list(kinds.items())[:2])

    def plain():
        fresh("session")
        mac.js("const box = document.createElement('div'); box.id = 'drive-fields'; box.style.cssText = 'position:fixed;inset:80px 40px auto;z-index:9999;background:white;padding:20px';"
               f"box.innerHTML = {json.dumps(list(kinds.values()))}.map((each, at) => `<input id=\"drive-${{at}}\" maxlength=\"60\" ${{each}} style=\"display:block;margin:8px;width:300px\">`).join('');"
               "document.body.append(box);")
        seen = {}
        for at, kind in enumerate(kinds):
            for name in names:
                for way in ("Tab", "a click"):
                    before = typed(one(f"#drive-{at}"), name)
                    look("key", 48) if way == "Tab" else click("({ getBoundingClientRect: () => ({ x: 60, y: innerHeight - 20, width: 2, height: 2 }) })")
                    time.sleep(0.5)
                    after = mac.js(f"return document.querySelector('#drive-{at}').value")
                    if (before, after) != (name, name):
                        seen.setdefault(kind, {})[f"{name}, left by {way}"] = [before, after]
        return seen

    plain_fields = {}

    def corrected_at_all():
        plain_fields.update(plain())
        if not any(after.lower() != change.split(",")[0] for change, (_, after) in plain_fields.get("no attribute", {}).items()):
            raise RuntimeError(f"not tested: this Mac corrects nothing, {plain_fields}")
        return plain_fields
    mac.check("macOS corrects a name in a plain field", corrected_at_all)

    def goal(name):
        def test():
            seen = {}
            for way in ("Tab", "a click on Start"):
                fresh("session")
                click(one('[data-action="open-preflight"]'))
                mac.wait("the goal box", lambda: mac.js("return !!document.querySelector('#preflight-goal')"), 5)
                typed(one("#preflight-goal"), name)
                look("key", 48) if way == "Tab" else None
                time.sleep(0.5)
                click(one('[data-action="confirm-start-session"]'))
                session = mac.wait("the session", mac.session, 8)
                seen[way] = session["goal"]
                mac.end_session()
            return seen
        return test
    for name in () if only_after else NAMES:
        mac.check(f"the goal {name}, as the session has it, is only written down", goal(name), mac.end_session)

    def rule(field, name):
        """That field of a new distraction, and what is on the list afterwards."""
        text = f"{name}.com" if field == "rule-site" else name

        def test():
            seen = {}
            for way in ("Tab", "Enter", "a click on Save"):
                mac.call("update_rules", rules=[])
                fresh("settings")
                click(one('[data-rule-action="add"]'))
                if field != "rule-name":
                    part = field.removeprefix("rule-")
                    mac.js("const it = document.querySelector('#rule-name'); it.value = 'Test'; it.dispatchEvent(new Event('input', { bubbles: true }));")
                    if mac.js(f"return document.querySelector('#{field}').disabled"):
                        click(one(f'[data-rule-part="{part}"]'))
                typed(one(f"#{field}"), text)
                if way == "Enter":
                    look("key", 36)
                else:
                    look("key", 48) if way == "Tab" else None
                    time.sleep(0.5)
                    click(one('[data-rule-form] button[type="submit"]'))
                time.sleep(1)
                rules = mac.call("get_rules")
                wanted = {"rule-site": "website", "rule-app": "app"}.get(field)
                seen[way] = {"saved": [r["value"] for r in rules if wanted in (None, r["target"])], "all of it": rules}
                if not seen[way]["saved"]:
                    raise RuntimeError(f"not tested: nothing was saved, left by {way}; the form says {mac.text('[data-rule-form]')!r}")
            return told(text, seen)
        return test
    for field in () if only_after else ("rule-app", "rule-name", "rule-site"):
        for name in NAMES:
            mac.check(f"{name} typed in {field} is saved as typed", rule(field, name))
    mac.call("update_rules", rules=[])

    def renamed():
        """An app's new name in the question after a session: one session, every name and way."""
        fresh("session")
        mac.start_session()
        drive.open_stage(mac)
        drive.stay(mac, 130)  # only an app of two minutes or more is asked about
        drive.bring_forward(mac)
        click(one('[data-action="stop"]'))
        mac.wait("Session done.", lambda: mac.text("#session-over-title"), 15)
        click(one('[data-action="close-session-over"]'))
        mac.wait("the question about the apps", lambda: mac.js("return !!document.querySelector('[data-review-rename]')"), 15)
        seen = {}
        for name in names:
            for way in ("Enter", "a click on Save"):
                click(one("[data-review-rename]"))
                typed(one(".review-name"), name)
                look("key", 36) if way == "Enter" else click(one("[data-review-rename]"))
                time.sleep(0.5)
                seen[f"{name}, {way}"] = mac.js("return document.querySelector('.review-toggle span')?.firstChild?.textContent?.trim() ?? null")
        changed = {each: now for each, now in seen.items() if (now or "").lower() != each.split(",")[0]}
        if changed:
            raise Failed(f"became something else: {changed}")
        return seen
    mac.check("an app's new name after a session is kept as typed", renamed, lambda: drive.close("Neutral"))


def dropped_file(mac):
    """A file, a link or text let go over our windows: the app's page has to stay, above all in a
    session, where Quit and the red button ask that page. Text and links go into a text field."""
    folder = mac.out.resolve() / "Drops"
    folder.mkdir(exist_ok=True)
    (folder / "note.txt").write_text("A note.")
    (folder / "site.html").write_text("<title>Another page</title><h1>Another page</h1>")
    # Its bytes only: a screenshot's own file hides its extension in Finder.
    mac.picture(mac.out / "raw.png")
    (folder / "picture.png").write_bytes((mac.out / "raw.png").read_bytes())
    # Pages that are a link, or text, wherever one takes hold of them.
    pages = mac.out.resolve() / "Pages"
    pages.mkdir(exist_ok=True)
    words = "dragged " * 200
    (pages / "a link.html").write_text("<title>A link</title><a href='https://example.com/dragged' "
                                       f"style='position:fixed;inset:0;overflow:hidden;font:60px sans-serif'>{words}</a>")
    (pages / "text.html").write_text(f"<title>Text</title><p style='margin:0;font:60px sans-serif'>{words}</p>")

    def at(find):
        outside = mac.main_window()
        x, y, height = mac.js(f"const r = {find}.getBoundingClientRect(); return [r.x + Math.min(r.width / 2, 60), r.y + r.height / 2, innerHeight]")
        return outside["x"] + x, outside["y"] + outside["h"] - height + y

    def on_home():
        main = mac.main_window()
        return main["x"] + 12, main["y"] + 330

    def on_the_heading():
        return at("document.querySelector('h1.brand')")

    def on_a_paragraph():
        return at("[...document.querySelectorAll('#app p')].find((p) => p.textContent.trim() && p.getBoundingClientRect().width > 80)")

    def on_the_goal():
        mac.press("open-preflight")
        mac.wait("the goal box", lambda: mac.js("return !!document.querySelector('#preflight-goal')"), 5)
        return at("document.querySelector('#preflight-goal')")

    def in_a_session():
        mac.start_session()
        mac.wait("End session", lambda: mac.text('[data-action="stop"]'), 5)
        return on_home()

    def in_the_middle(window):
        return window["x"] + window["w"] / 2, window["y"] + window["h"] / 2

    def on_the_timer():
        mac.start_session()
        return in_the_middle(mac.wait("the session timer", mac.timer_window, 10))

    def on_the_card():
        """Finder itself is the distraction, so its window can stay in front."""
        mac.start_session({"target": "app", "value": "Finder"})
        subprocess.run(["open", str(folder)], check=True, timeout=30)
        try:
            return in_the_middle(drive.card_up(mac, "Finder")["window"])
        except Failed as error:
            raise RuntimeError(f"not tested: no card over Finder, {error}") from None

    def put(process, x, y, width, height):
        mac.script(f'tell application "System Events" to tell process "{process}"\nset position of window 1 to {{{x}, {y}}}\n'
                   f'set size of window 1 to {{{width}, {height}}}\nend tell')
        time.sleep(1)

    def taken_from(what):
        """Where to take hold of it: a file in Finder, a link or text in Safari, at the lower right."""
        if what in ("a link", "text"):
            subprocess.run(["open", "-a", "Safari", str(pages / f"{what}.html")], check=True, timeout=30)
            mac.wait("Safari in front", lambda: mac.front() == "Safari", 30)
            time.sleep(3)
            put("Safari", 440, 440, 580, 320)
            window = next(w for w in mac.windows() if w["app"] == "Safari" and w["w"] > 300)
            place = window["x"] + window["w"] - 150, window["y"] + window["h"] - 90
            if what == "text":
                mac.look("double", *place, 0.1)  # a word, selected
                time.sleep(1)
            return window, place
        subprocess.run(["open", str(folder)], check=True, timeout=30)
        mac.wait("Finder in front", lambda: mac.front() == "Finder", 15)
        time.sleep(2)
        put("Finder", 560, 420, 390, 290)
        window = next((w for w in mac.windows() if w["app"] == "Finder"), None)
        icon = window and mac.look("item", window["pid"], what)
        if not icon:
            raise RuntimeError(f"not tested: {what} not found in Finder's window")
        return window, (icon["x"], icon["y"])

    # Hears the drag before the app's page does, and with `off` keeps it from the page: then the
    # browser does what it does by itself, which is the control.
    def listen(page, off=False):
        mac.js("window.driveStays = 1; window.driveDrag = {}; window.driveErrors = []; "
               "addEventListener('error', (e) => window.driveErrors.push(e.message)); "
               "for (const kind of ['dragenter', 'dragover', 'drop']) addEventListener(kind, (e) => { "
               "window.driveDrag[kind] = { types: [...e.dataTransfer.types], over: e.target.nodeName, 'kind of node': e.target.nodeType }; "
               f"{'e.stopImmediatePropagation();' if off else ''} }}, true);", page)

    def asked(way, act):
        act()
        try:
            return mac.wait("Quit's question", lambda: mac.text("#quit-confirm-title"), 8)
        except Failed as error:
            raise Failed(f"{way} asks nothing: {error}") from None
        finally:
            mac.js("document.querySelector('[data-action=\"cancel-quit\"]')?.click()")
            time.sleep(0.5)

    def by_quit():
        subprocess.run(["osascript", "-e", f'tell application id "{drive.IDENTIFIER}" to quit'], capture_output=True, timeout=30)

    def by_red_button():
        drive.bring_forward(mac)
        mac.script(f'tell application "System Events" to tell (first process whose bundle identifier is "{drive.IDENTIFIER}") '
                   'to click (first button of (first window whose name is "Supervisor") whose subrole is "AXCloseButton")')

    def let_go(what, where, page="main", off=False):
        def test():
            mac.stop(), mac.start(), mac.skip_first_run()
            drive.bring_forward(mac)
            to = where()
            listen(page, off)
            window, source = taken_from(what)
            if window["x"] <= to[0] <= window["x"] + window["w"] and window["y"] <= to[1] <= window["y"] + window["h"]:
                raise RuntimeError(f"not tested: {to} is under the window {what} comes from")
            mac.step(f"before {what}")
            mac.look("drop", *source, *to)
            time.sleep(3)
            try:
                left = mac.js("return { stays: window.driveStays ?? null, at: location.href, 'the drag seen': window.driveDrag ?? null, "
                              "errors: window.driveErrors ?? null, goal: document.querySelector('#preflight-goal')?.value ?? null }", page)
            except Failed as error:
                left = {"stays": None, "says": str(error)}
            seen = {"let go at": [round(v) for v in to], "page": left}
            if left["stays"] != 1:
                raise Failed(f"the app's page is gone: {seen}")
            if left["errors"]:
                raise Failed(f"the page broke on it: {seen}")
            if page != "main":
                # This window leaves the drag to Tauri, so its page may hear nothing of it.
                return seen
            types = [kind for heard in left["the drag seen"].values() for kind in heard["types"]]
            if ("Files" if what not in ("a link", "text") else "text/uri-list" if what == "a link" else "text/plain") not in types:
                raise RuntimeError(f"not tested: {what} never came over the page, {seen}")
            if where is on_the_goal:
                goes_in = {"a link": "example.com/dragged", "text": "dragged"}.get(what, "")
                if (goes_in not in left["goal"]) if goes_in else left["goal"]:
                    raise Failed(f"the goal box has {left['goal']!r}: {seen}")
            if where is in_a_session:
                seen["Quit asks"] = asked("Quit", by_quit)
                seen["the red button asks"] = asked("the red button", by_red_button)
                equal(bool(mac.session()), True, "the session still runs")
            return seen

        def after():
            mac.script('tell application "Finder" to close every window')
            drive.close("Safari")
            # A replaced page answers nothing, so nothing can be asked of it.
            mac.stop(), mac.start(), mac.skip_first_run()
            mac.end_session()
        return test, after

    files = ("note.txt", "picture.png", "site.html")
    for name, where, all_of_it in (
            ("a session's page", in_a_session, files), ("empty space on Home", on_home, (*files, "a link", "text")), ("the goal box", on_the_goal, (*files, "a link", "text")),
            ("the heading", on_the_heading, ("a link", "text")), ("a paragraph", on_a_paragraph, ("a link", "text"))):
        for what in all_of_it:
            mac.check(f"{what} dropped on {name} leaves the app's page", *let_go(what, where))
    mac.check("note.txt dropped on the session timer leaves its page", *let_go("note.txt", on_the_timer, "overlay"))
    mac.check("note.txt dropped on a reminder card leaves its page", *let_go("note.txt", on_the_card, "overlay"))
    for what, name, where in (("a link", "the heading", on_the_heading), ("site.html", "empty space on Home", on_home)):
        test, after = let_go(what, where, off=True)
        mac.control(f"{what} dropped on {name} with the page's refusal taken away", test, "the app's page is gone")
        after()


def spoken_line(mac):
    """The reminder's line can be read while the voice says it, from the first session to the third
    in one run of the app. The sound is the app's own file, played by the app's own page."""
    sound = subprocess.run(["system_profiler", "SPAudioDataType"], capture_output=True, text=True, timeout=60).stdout
    mac.note("the sound devices of this Mac", [line.strip() for line in sound.splitlines() if line.strip()])
    # What the main window's page plays: when it sounds and when it ends, by the media's own events.
    mac.js("""
        window.driveSound = [];
        const play = HTMLMediaElement.prototype.play;
        HTMLMediaElement.prototype.play = function () {
          const tell = (e) => window.driveSound.push({ what: e.type, at: Date.now(), 'at second': this.currentTime, 'of seconds': this.duration, file: decodeURIComponent(this.src).split('/').pop() });
          for (const kind of ['playing', 'ended', 'pause', 'error']) this.addEventListener(kind, tell, { once: true });
          return play.call(this);
        };""")
    # What the card's page shows, at every change of it. A page out of view has slow timers, so
    # the changes themselves are heard too.
    mac.js("""
        window.driveRows = [];
        let last = '';
        const look = () => {
          const row = document.querySelector('.interrupt-voice'), line = row?.querySelector('.interrupt-voice-line');
          const seen = { card: !!document.querySelector('.interrupt-alert'), who: row?.querySelector('.interrupt-voice-who')?.textContent ?? null,
            'words to read': line && line.offsetHeight && getComputedStyle(line).visibility === 'visible' ? line.textContent : null };
          if (JSON.stringify(seen) !== last) { last = JSON.stringify(seen); window.driveRows.push({ at: Date.now(), ...seen }); }
        };
        new MutationObserver(look).observe(document, { childList: true, subtree: true, attributes: true, characterData: true });
        setInterval(look, 8);""", "overlay")

    def reminder(number):
        def test():
            drive.bring_forward(mac)
            mac.start_session(drive.STAGE)
            mac.wait("the session timer", mac.timer_window, 10)
            time.sleep(3)
            mac.js("window.driveSound = []")
            mac.js("window.driveRows = []", "overlay")
            drive.open_stage(mac)
            shown, picture, until = None, None, time.time() + drive.CARD_WAIT + 20
            while time.time() < until:
                mac.attend()
                if not shown:
                    window = mac.timer_window()
                    if window and abs(window["w"] - drive.CARD_WIDTH) <= 3:
                        shown = time.time() * 1000
                    else:
                        continue
                heard = {told["what"]: told for told in mac.js("return window.driveSound")}
                if "playing" in heard and not picture:
                    began = time.time() * 1000
                    name = f"speaking-{number}.png"
                    mac.picture(mac.steps / name)
                    picture = [name, began, time.time() * 1000]
                if "ended" in heard or "error" in heard:
                    break
            time.sleep(1)
            rows = mac.js("return window.driveRows", "overlay")
            if not shown or "playing" not in heard or "ended" not in heard:
                raise RuntimeError(f"not tested: no card with a line spoken to its end, {shown}, {heard}, {rows}")
            began, ended = heard["playing"]["at"], heard["ended"]["at"]
            after = lambda at: None if at is None else round((at - shown) / 1000, 2)
            # Of the card now up: what it says from the last time there was none.
            first = max((i for i, row in enumerate(rows) if not row["card"]), default=-1) + 1
            words = next((row["at"] for row in rows[first:] if row["words to read"]), None)
            seen = {"seconds from the card's window on the screen": {"the voice begins": after(began), "the words can be read": after(words), "the voice ends": after(ended),
                                                                     "the picture, from and to": [after(at) for at in picture[1:]]},
                    "the sound": heard, "the card's voice row": [{**row, "at": after(row["at"])} for row in rows], "the picture": picture[0]}
            card = drive.card_up(mac, "Neutral")
            seen["buttons"] = mac.js("return [...document.querySelectorAll('.overlay-shell button')].map((b) => b.textContent.trim()).filter(Boolean)", "overlay")
            seen["card"] = card["window"]["w"], card["window"]["h"]
            if words is None or words > max(began, shown) + 500:
                raise Failed(f"the words can't be read while they are spoken: {seen}")
            if not picture[1] < ended - 300:
                raise RuntimeError(f"not tested: the picture came too late, {seen}")
            return seen

        def after():
            mac.end_session()
            close("Neutral")
            time.sleep(6)  # the closing line
        mac.check(f"reminder {number} in a row: its words can be read while they are spoken", test, after)

    for number in (1, 2, 3):
        reminder(number)


drive.SCENARIOS.update(browsers=browsers, notice=notice, page_menu=page_menu, late_sound=late_sound, round_about=round_about, spelling=spelling, new_name=new_name, dropped_file=dropped_file, spoken_line=spoken_line)

if __name__ == "__main__":
    sys.exit(drive.main())
