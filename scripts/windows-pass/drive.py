"""TESTING BRANCH ONLY.   python drive.py JOB OUT BUILT"""
import random, shutil
from person import *

BUILT = pathlib.Path(sys.argv[3]).resolve()
JOB = sys.argv[1]


def install(version):
    subprocess.run([str(BUILT / f"setup-{version}.exe"), "/S"], check=True, timeout=180)
    wait("the program", lambda: EXE.exists(), 60)
    log("installed", version, "->", shell(f"(Get-Item '{EXE}').VersionInfo.ProductVersion"))


def big_screen():
    """A hosted machine's screen is 1024 x 768, smaller than the app's own window."""
    class Mode(ctypes.Structure):
        _fields_ = [("name", w.WCHAR * 32), ("spec", w.WORD), ("driver", w.WORD), ("size", w.WORD), ("extra", w.WORD), ("fields", w.DWORD),
                    ("a", w.BYTE * 16), ("b", w.SHORT * 5), ("form", w.WCHAR * 32), ("logpixels", w.WORD), ("bits", w.DWORD),
                    ("width", w.DWORD), ("height", w.DWORD), ("flags", w.DWORD), ("hz", w.DWORD), ("rest", w.DWORD * 8)]
    mode = Mode(size=ctypes.sizeof(Mode))
    u.EnumDisplaySettingsW(None, -1, ctypes.byref(mode))
    before = (mode.width, mode.height)
    mode.width, mode.height, mode.fields = 1920, 1080, 0x180000
    answer = u.ChangeDisplaySettingsW(ctypes.byref(mode), 0)
    log("screen", before, "->", (u.GetSystemMetrics(0), u.GetSystemMetrics(1)), "answer", answer)


others = {}


def notepad():
    """Notepad in front (one window kept for the whole run)."""
    hwnd = others.get("notepad")
    if not hwnd or not u.IsWindowVisible(hwnd):
        process = subprocess.Popen(["notepad.exe"])
        hwnd = wait("Notepad", lambda: next((h for h in windows() if u.IsWindowVisible(h) and program(owner(h)).lower().endswith("notepad.exe") and title(h)), None), 20)
        others["notepad"] = hwnd
        u.SetWindowPos(hwnd, None, 60, 560, 620, 420, 4)
    bring(hwnd)
    return hwnd


def work():
    """A window that is work: a plain Explorer window."""
    hwnd = others.get("work")
    if not hwnd or not u.IsWindowVisible(hwnd):
        subprocess.Popen(["explorer.exe", "C:\\Windows\\Fonts\\..\\Media"])
        hwnd = wait("Explorer", lambda: next((h for h in windows() if u.IsWindowVisible(h) and "Media" in title(h)), None), 25)
        others["work"] = hwnd
        u.SetWindowPos(hwnd, None, 60, 60, 620, 420, 4)
    bring(hwnd)
    return hwnd


def tab(name):
    click(f'[data-tab="{name}"]')
    time.sleep(0.3)


def skip_first_run():
    if wait("Getting started", lambda: there('[data-action="first-run-skip"]'), 6):
        picture("getting-started")
        click('[data-action="first-run-skip"]')
        time.sleep(0.4)
        check("Getting started skipped", not there('[data-action="first-run-skip"]'))


def strict():
    tab("settings")
    click("#default-strictness")
    time.sleep(0.5)
    key("end")
    key("enter")
    time.sleep(0.6)
    check("Strictness set to strict with the keyboard", now()["settings"]["default_strictness"] == "strict", now()["settings"]["default_strictness"])


def add_app(name, double=False):
    tab("settings")
    click('[data-rule-action="add"]')
    time.sleep(0.3)
    type_text(name)
    click('form.rule-editor button[type="submit"]', times=2 if double else 1)
    ok = wait(f"{name} on the list", lambda: [rule for rule in call("get_rules") if rule["value"].lower() == name.lower()], 5)
    check(f"{name} added to the distractions once", ok and len(ok) == 1 and not there("form.rule-editor"), ok)


def begin(goal, how="click", times=1, minutes=None):
    """From wherever the app is to a running session, by hand. Answers when it was asked for."""
    if there('[data-action="close-session-over"]'):
        click('[data-action="close-session-over"]')
        time.sleep(0.5)
    if there('[data-action="review-later"]'):
        click('[data-action="review-later"]')
        time.sleep(0.3)
    if not there('[data-action="open-preflight"]'):
        tab("session")
    click('[data-action="open-preflight"]')
    wait("the goal box", lambda: there("#preflight-goal"), 5)
    key("ctrl", "a")
    type_text(goal)
    if minutes:
        click("#preflight-duration")
        key("home")
        for _ in range((minutes - 15) // 5):
            key("up")
    at = time.time()
    if how == "enter":
        for _ in range(times):
            key("enter")
    else:
        click('[data-action="confirm-start-session"]', times=times)
    session = wait("the session", current, 8)
    check(f"the session began: {goal}", session and session["goal"] == goal, session and session["goal"])
    return at


def timer_up(seconds=4):
    return wait("the timer window", lambda: seen(window(TIMER)), seconds, 0.05)


def card(seconds, moment=False):
    """The reminder card in the middle of the screen; answers with its words."""
    kind = ".moment-title" if moment else ".interrupt-alert h2"
    def up():
        hwnd = window(TIMER)
        return seen(hwnd) and there(kind, timer=True) and text(timer=True)
    return wait("the card", up, seconds, 0.2)


def card_gone(seconds=3):
    return wait("the card to go", lambda: not there(".overlay-interrupt", timer=True), seconds, 0.1)


def end_from(where="main", times=1):
    if where == "timer":
        click('[data-action="stop"]', timer=True, times=times)
    else:
        tab("session")
        click('[data-action="stop"]', times=times)
    at = time.time()
    ended = wait("the session to end", lambda: current() is None, 6)
    check(f"the session ended from the {where}", ended)
    return at


SOUNDS = """window.__sounds = [];
 if (!window.__listens) { window.__listens = true; const play = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function () { window.__sounds.push([this.currentSrc || this.src, this.volume, this.muted]); return play.call(this); }; }
 return true"""


def report_of(goal, wall=None, nudges=None):
    """The report opens by itself; its words on the page against its numbers."""
    opened = wait("the report", lambda: there('[data-action="ask-delete-session"]') or there('[data-action="close-session-over"]'), 10)
    time.sleep(0.6)
    if there('[data-action="close-session-over"]'):
        picture("session-done")
        check(f"the Session done card names it: {goal}", goal in text(".session-over-card"), text(".session-over-card")[:200])
        click('[data-action="close-session-over"]')
        time.sleep(0.8)
    check(f"the report opened by itself: {goal}", opened and there('[data-action="ask-delete-session"]'))
    if there('[data-action="review-later"]'):
        picture("review")
        log("the review asks about:", text(".review-panel").replace("\n", " / ")[:400])
        click('[data-action="review-later"]')
        time.sleep(0.4)
    newest = call("get_history")[0]
    check(f"the newest in History is it: {goal}", newest["goal"] == goal, newest["goal"])
    picture("report")
    log("the report's page:", text("main, .app-shell").replace("\n", " / ")[:700])
    adds_up(call("get_session_report", id=newest["id"]), goal, wall, nudges)
    return newest["id"]


def whole_history(where):
    """Week, month and days against the sessions themselves."""
    sessions = call("get_history")
    copy = stored()
    rows = [dict(row) for row in copy.execute("SELECT * FROM session ORDER BY id")]
    open_ones = [row["id"] for row in rows if not row.get("ended_at")]
    check(f"no session left open in History: {where}", not open_ones, open_ones)
    trends = call("get_trends")
    days, listed = sum(day["focus_seconds"] for day in trends["daily_focus"]), sum(item["focus_seconds"] for item in sessions)
    check(f"the days add up to the sessions: {where}", abs(days - listed) <= len(sessions), f"{days} and {listed} over {len(sessions)}")
    week = sum(item["focus_seconds"] for item in trends["weeks"])
    check(f"the weeks add up to the sessions: {where}", abs(week - listed) <= len(sessions), f"{week} and {listed}")


# --- jobs ------------------------------------------------------------------------------------
@step
def card_across_redraws(rounds):
    """The card's button held down while the page redraws under it, at ten different moments of the
    one-second poll, then double clicks, then dragged off."""
    seen_cards = 0
    missed = []
    for turn in range(rounds):
        notepad()
        words = card(45 if turn == 0 else 100)
        if not words:
            check(f"card {turn + 1} came", False)
            picture("no-card")
            work()
            time.sleep(2)
            continue
        seen_cards += 1
        if turn < 2:
            picture(f"card-{turn + 1}")
            log("card says:", words.replace("\n", " / "))
        way = ["held 1.6 s", "quick", "double", "held 0.4 s", "held 3 s", "dragged off, then pressed"][turn % 6]
        spot = place('[data-action="dismiss-distraction"]', timer=True)
        cover = uncovered(spot[0], spot[1], spot[3])
        check(f"card {turn + 1} is on top", not cover, cover)
        time.sleep(turn * 0.13 % 1)
        if way == "dragged off, then pressed":
            move(spot[0], spot[1]); button(True); time.sleep(0.5); move(spot[0], spot[1] - 150); time.sleep(0.7); button(False); time.sleep(0.4)
            check("dragged off the button, the card stays", there(".overlay-interrupt", timer=True))
            click_at(spot[0], spot[1])
        else:
            click_at(spot[0], spot[1], times=2 if way == "double" else 1, hold={"held 1.6 s": 1.6, "held 0.4 s": 0.4, "held 3 s": 3}.get(way, 0.05))
        gone = card_gone(2.5)
        if not gone:
            missed.append((turn + 1, way))
            picture(f"card-stayed-{turn + 1}")
            click('[data-action="dismiss-distraction"]', timer=True)
        kept = front()
        check(f"card {turn + 1}, {way}: closed", gone)
        log(f"card {turn + 1}, {way}: in front after it:", kept, "| session", current()["status"])
        time.sleep(0.6)
        check(f"card {turn + 1}: the timer is back in its corner", seen(window(TIMER)) and there(".overlay-actions", timer=True), rect(window(TIMER)))
        work()
        time.sleep(3)
    log("cards seen", seen_cards, "not answered at the first press:", missed)
    return seen_cards


@step
def timer_buttons(rounds):
    """Pause, Resume, More on the timer: held across redraws, doubled, at random moments."""
    random.seed(4)
    wrong = []
    for turn in range(rounds):
        want = "paused" if current()["status"] != "paused" else "active"
        hold = random.choice([0.03, 0.05, 0.3, 1.2, 1.7])
        time.sleep(random.random())
        click('[data-action="pause"], [data-action="resume"]', timer=True, hold=hold)
        if not wait(want, lambda: current()["status"] == want, 2, 0.1, quiet=True):
            wrong.append((turn, want, hold))
    check(f"Pause and Resume answered every press, {rounds} times", not wrong, wrong)
    if current()["status"] == "paused":
        click('[data-action="resume"]', timer=True)
    before = current()["status"]
    click('[data-action="pause"], [data-action="resume"]', timer=True, times=2, gap=0.12)
    time.sleep(1)
    log("a double click on Pause leaves it", current()["status"], "from", before)
    check("the page agrees with the session after a double click on Pause",
          (current()["status"] == "paused") == there('[data-action="resume"]', timer=True), current()["status"])
    if current()["status"] == "paused":
        click('[data-action="resume"]', timer=True)
    for _ in range(6):
        click('[data-action="toggle-overlay-more"]', timer=True, hold=random.choice([0.05, 1.3]))
        time.sleep(0.25)
    check("More pressed six times is closed again", not there(".overlay-more-body", timer=True))
    click('[data-action="toggle-overlay-more"]', timer=True)
    time.sleep(0.5)
    picture("timer-more")
    height = rect(window(TIMER))
    shell_height = js("return document.querySelector('.overlay-shell').getBoundingClientRect().height * devicePixelRatio", timer=True)
    check("the timer window holds all of its menu", height[3] - height[1] >= shell_height, f"{height} for {shell_height}")


def job_sessions():
    open_app()
    skip_first_run()
    strict()
    add_app("Notepad", double=True)
    work()
    at = begin("Write the first page", "enter", times=2)
    check("the timer window came", timer_up())
    picture("first-session")
    time.sleep(3)
    timer_buttons(12)
    card_across_redraws(12)
    nudged = current()["metrics"]["nudges"]
    notepad()
    check("a card is up", card(100))
    end_from_card(nudged)
    session_after_session()
    odd_orders()
    whole_history("after all sessions")
    quit_app("sessions")


@step
def end_from_card(_):
    """End session in the main window while a card is up, then start another at once."""
    nudged = current()["metrics"]["nudges"]
    end_from("main", times=2)
    time.sleep(0.5)
    check("the card went with the session", not seen(window(TIMER)))
    report_of("Write the first page", nudges=nudged)


@step
def session_after_session():
    """Four sessions back to back; each has its own card, clock and live bar."""
    for turn in range(4):
        goal = f"Session number {turn + 2}"
        at = begin(goal, "click" if turn % 2 else "enter", times=2 if turn > 1 else 1)
        check(f"the timer window is up: {goal}", timer_up())
        time.sleep(1)
        session = current()
        check(f"starts from nothing: {goal}", session["elapsed_seconds"] <= 4 and session["metrics"] == {"focused_seconds": session["metrics"]["focused_seconds"], "nudges": 0} and session["metrics"]["focused_seconds"] <= 4, [session["elapsed_seconds"], session["metrics"]])
        shown = text(timer=True)
        check(f"the timer names it: {goal}", goal in shown, shown.replace("\n", " / "))
        check(f"no card or menu left from before: {goal}", not there(".overlay-interrupt", timer=True) and not there(".overlay-more-body", timer=True))
        notepad()
        words = card(45)
        check(f"its own card came: {goal}", words and goal in words, (words or "").replace("\n", " / "))
        picture(f"card-of-session-{turn + 2}")
        if turn == 0:
            click('[data-action="dismiss-distraction"]', timer=True)
            card_gone()
            click('[data-action="toggle-overlay-more"]', timer=True)  # left open on purpose
        elif turn == 1:
            click('[data-action="allow-session"]', timer=True, times=2)
            card_gone()
            check("Notepad is allowed for this session once", len(current()["exceptions"]) == 1, current()["exceptions"])
        # The others end with their card up.
        nudged = current()["metrics"]["nudges"]
        end = end_from("timer" if turn < 2 else "main", times=2 if turn == 1 else 1)
        report_of(goal, end - at, nudged)


@step
def odd_orders():
    """Things done in an odd order: Cancel after typing, an empty goal, Escape, Start twice, End while paused, End while muted."""
    tab("session")
    click('[data-action="open-preflight"]')
    time.sleep(0.3)
    key("ctrl", "a"); key("del")
    click('[data-action="confirm-start-session"]')
    time.sleep(0.5)
    check("an empty goal starts nothing", current() is None and there("#preflight-goal"))
    picture("empty-goal")
    key("esc")
    time.sleep(0.4)
    check("Escape closes the start screen", not there("#preflight-goal"))
    at = begin("Ended while paused")
    time.sleep(6)
    click('[data-action="pause"]', timer=True)
    held = time.time()
    time.sleep(5)
    check("paused means the clock stands still", current()["status"] == "paused" and current()["elapsed_seconds"] <= 10, current()["elapsed_seconds"])
    js(SOUNDS)
    end_from("timer")
    report_of("Ended while paused", held - at, 0)
    spoken = js("return window.__sounds")
    check("the last line is heard: Ended while paused", len(spoken) == 1, spoken)
    at = begin("Ended while muted")
    time.sleep(2)
    click('[data-action="toggle-overlay-more"]', timer=True)
    time.sleep(0.3)
    click(".overlay-mute .toggle-field", timer=True)
    time.sleep(0.8)
    check("muted from the timer", current()["status"] == "snoozed", current()["status"])
    notepad()
    check("no card while muted", not wait("no card", lambda: there(".overlay-interrupt", timer=True), 36, quiet=True))
    js(SOUNDS)
    end = end_from("timer")
    came = wait("a Session done card", lambda: there('[data-action="close-session-over"]'), 6, quiet=True)
    picture("ended-while-muted")
    check("no Session done card after a session that ended muted", not came, came and text(".session-over-card")[:200])
    spoken = js("return window.__sounds")
    check("no voice is heard after a session that ended muted", spoken == [], spoken)
    report_of("Ended while muted", end - at, 0)
    at = begin("Over in a second")
    click('[data-action="stop"]', timer=True) if timer_up() else None
    wait("it to end", lambda: current() is None, 5)
    time.sleep(2)
    picture("over-in-a-second")
    log("after a session of a second the page shows:", text().replace("\n", " / ")[:400])
    check("no session runs", current() is None)
    # Quit asked, then changed one's mind, twice.
    begin("Nearly quit")
    bring(window(MAIN))
    for turn in range(2):
        key("alt", "f4")
        check("closing the window in a session asks first", wait("the question", lambda: there('[data-action="cancel-quit"]'), 4))
        if turn == 0:
            picture("quit-question")
        key("esc") if turn else click('[data-action="cancel-quit"]')
        time.sleep(0.5)
        check("the session goes on after Cancel", current() is not None and not there('[data-action="cancel-quit"]'))
    end_from("main")
    time.sleep(1)


def job_timer():
    open_app()
    skip_first_run()
    strict()
    add_app("Notepad")
    work()
    timer_off_on()
    in_the_way()
    second_copy()
    whole_history("after the timer job")
    quit_app("timer")


def toggle_timer(want):
    tab("settings")
    click('.toggle-field:has(#status-window-enabled)', seconds=3)
    ok = wait(f"the timer setting {want}", lambda: now()["settings"]["status_window_enabled"] == want, 3)
    check(f"the timer is turned {'on' if want else 'off'} in Settings", ok)


@step
def timer_off_on():
    at = begin("Timer off and on")
    check("the timer is up", timer_up())
    for turn in range(3):
        toggle_timer(False)
        check(f"turned off, it goes at once ({turn + 1})", wait("it to go", lambda: not seen(window(TIMER)), 3, 0.05))
        toggle_timer(True)
        check(f"turned on, it comes back ({turn + 1})", timer_up(4))
        check(f"it holds the session ({turn + 1})", "Timer off and on" in text(timer=True))
    picture("timer-back-on")
    # Off: a card still comes, and goes, and the corner timer does not come after it.
    toggle_timer(False)
    notepad()
    words = card(45)
    check("with the timer off the card still comes", words)
    picture("card-timer-off")
    click('[data-action="dismiss-distraction"]', timer=True)
    check("and after it no timer stays", wait("nothing to stay", lambda: not seen(window(TIMER)), 3))
    # On again while the distraction just dismissed is still in front: it stays dismissed.
    bring(window(MAIN))
    toggle_timer(True)
    time.sleep(1.5)
    check("turned on, what was closed stays closed", seen(window(TIMER)) and there(".overlay-actions", timer=True), text(timer=True).replace("\n", " / "))
    work(); time.sleep(3)
    # Off while a card is up.
    notepad()
    check("another card", card(45))
    toggle_timer(False)
    time.sleep(1)
    picture("off-while-card-up")
    log("turned off while a card is up: window in view", seen(window(TIMER)), "| page:", text(timer=True).replace("\n", " / ")[:200])
    toggle_timer(True)
    time.sleep(1.5)
    picture("on-while-card-up")
    log("and on again:", seen(window(TIMER)), "| page:", text(timer=True).replace("\n", " / ")[:200])
    check("on again there is a timer or its card", seen(window(TIMER)))
    if there('[data-action="dismiss-distraction"]', timer=True):
        click('[data-action="dismiss-distraction"]', timer=True)
        card_gone()
    # Pressed quickly, on-off-on-off.
    tab("settings")
    click('.toggle-field:has(#status-window-enabled)', times=6, gap=0.09)
    time.sleep(2)
    want = now()["settings"]["status_window_enabled"]
    check("after six quick presses the window does what the switch says", seen(window(TIMER)) == want and js("return document.querySelector('#status-window-enabled').checked") == want, want)
    if not want:
        toggle_timer(True)
    nudged = current()["metrics"]["nudges"]
    end = end_from("main")
    report_of("Timer off and on", end - at, nudged)
    # Off before a session, turned on during it.
    toggle_timer(False)
    begin("Began without a timer")
    time.sleep(3)
    check("off, a new session brings no timer", not seen(window(TIMER)))
    toggle_timer(True)
    check("turned on in the session, it comes", timer_up(4))
    end_from("timer")
    report_of("Began without a timer")


@step
def in_the_way():
    """Windows that lie over the timer and the card, a full screen window, unpinned."""
    begin("Things in the way")
    check("the timer is up", timer_up())
    pad = notepad()
    u.ShowWindow(pad, 3)
    time.sleep(1)
    left, top, right, bottom = rect(window(TIMER))
    check("the timer lies over a full size window", not uncovered((left + right) / 2, top + 60, window(TIMER)))
    words = card(45)
    check("the card lies over a full size window", words)
    picture("card-over-full-size")
    # The main window brought in front while the card is up, then the card pressed.
    bring(window(MAIN))
    time.sleep(1.5)
    picture("main-in-front-of-card")
    spot = place('[data-action="dismiss-distraction"]', timer=True)
    log("with Supervisor itself in front the card is", "there" if spot else "gone", spot and uncovered(spot[0], spot[1], spot[3]))
    if spot:
        click('[data-action="dismiss-distraction"]', timer=True)
        check("the card answers with Supervisor in front", card_gone())
    # Unpinned, other windows cover it; pinned, it is over them again.
    work()
    time.sleep(2)
    click('[data-action="toggle-overlay-more"]', timer=True)
    click('[data-action="unpin-window"]', timer=True)
    time.sleep(1)
    check("unpinned", not on_top(window(TIMER)) and not now()["settings"]["status_window_on_top"])
    notepad()
    time.sleep(1)
    left, top, right, bottom = rect(window(TIMER))
    log("unpinned, over it lies:", uncovered((left + right) / 2, top + 60, window(TIMER)) or "nothing")
    words = card(45)
    spot = place('[data-action="dismiss-distraction"]', timer=True)
    check("unpinned, the card still comes over the window in front", words and spot and not uncovered(spot[0], spot[1], spot[3]), spot and uncovered(spot[0], spot[1], spot[3]))
    picture("unpinned-card")
    if spot:
        click('[data-action="dismiss-distraction"]', timer=True)
        card_gone()
    u.ShowWindow(pad, 9)
    u.SetWindowPos(pad, None, 60, 560, 620, 420, 4)
    work()
    time.sleep(1)
    if not there('[data-action="pin-window"]', timer=True):
        click('[data-action="toggle-overlay-more"]', timer=True)
    click('[data-action="pin-window"]', timer=True)
    time.sleep(0.8)
    check("pinned again", on_top(window(TIMER)))
    # The main window out of the way, and the end of a session brings it back.
    u.ShowWindow(window(MAIN), 6)
    time.sleep(1)
    click('[data-action="stop"]', timer=True)
    check("ending from the timer brings the main window back", wait("the main window", lambda: seen(window(MAIN)), 5), front())
    report_of("Things in the way")


@step
def second_copy():
    """The app opened again while it runs: from the desk, in a session, minimised, twice at once, at the quit question."""
    def again(where, copies=1):
        before = [row for row in running() if "supervisor.exe" in row]
        extra = [start() for _ in range(copies)]
        ended = wait("the second copy to end", lambda: all(one.poll() is not None for one in extra), 15)
        time.sleep(1)
        after = [row for row in running() if "supervisor.exe" in row]
        check(f"a second copy ends and the first stays: {where}", ended and before == after, f"{before} -> {after}")
        check(f"and the window comes in front: {where}", front().startswith("supervisor.exe: Supervisor"), front())
    notepad(); again("nothing running")
    u.ShowWindow(window(MAIN), 6); time.sleep(0.6); again("minimised")
    begin("One is enough")
    before = current()
    notepad(); again("in a session")
    check("the session is the same one", current() and current()["id"] == before["id"])
    u.ShowWindow(window(MAIN), 6); notepad(); again("in a session, three at once", 3)
    key("alt", "f4")
    wait("the question", lambda: there('[data-action="cancel-quit"]'), 4)
    notepad(); again("at the quit question")
    check("the quit question is still there", there('[data-action="cancel-quit"]'))
    key("esc")
    time.sleep(0.4)
    check("one window of each", len([h for h in windows() if u.IsWindowVisible(h) and program(owner(h)).lower() == str(EXE).lower() and title(h) in (MAIN, TIMER)]) == 2)
    end_from("main")
    report_of("One is enough")


def job_quit():
    open_app()
    skip_first_run()
    strict()
    add_app("Notepad")
    work()
    quit_in_session()
    killed()
    after_an_update()
    whole_history("after the quit job")
    delete_all()
    quit_app("quit job")


@step
def quit_in_session():
    """Quit in the middle: with the question, from the card, paused, and what the next start says."""
    for turn, how in enumerate(["question", "enter", "paused", "card up", "--quit"]):
        goal = f"Quit with {how}"
        at = begin(goal)
        timer_up()
        if how == "card up":
            notepad()
            card(45)
        else:
            time.sleep(8)
        if how == "paused":
            click('[data-action="pause"]', timer=True)
        end = time.time()
        nudged = current()["metrics"]["nudges"]
        page_errors(goal)
        if how == "--quit":
            start("--quit")
        else:
            bring(window(MAIN))
            key("alt", "f4")
            wait("the question", lambda: there('[data-action="confirm-quit"]'), 4)
            end = time.time() if how != "paused" else end
            log("focus is on:", js("return document.activeElement?.dataset?.action ?? document.activeElement?.tagName"))
            if how == "card up":
                spot = place('[data-action="confirm-quit"]')
                hidden = uncovered(spot[0], spot[1], spot[3])
                check("the quit question can be seen while a card is up", not hidden, hidden)
                if hidden:
                    click('[data-action="dismiss-distraction"]', timer=True)
                    card_gone()
                time.sleep(0.5)
                picture("quit-question-after-the-card")
                end = time.time()
            click('[data-action="confirm-quit"]', times=2 if turn else 1)
        left_over(goal)
        new_log(goal)
        open_app()
        time.sleep(1.5)
        picture("start-after-" + how.replace(" ", "-"))
        log("the next start shows:", text().replace("\n", " / ")[:300])
        check(f"the next start says nothing went wrong: {goal}", not there("#last-error") and not there(".notice-storage"), text("#last-error"))
        check(f"no session runs after the start: {goal}", current() is None)
        report_of(goal, end - at, nudged)


@step
def killed():
    """The program stopped from outside (as by Task Manager or a power cut), then started."""
    for turn in range(2):
        goal = f"Killed {turn + 1}"
        at = begin(goal)
        time.sleep(22)
        main = [int(row.split()[0]) for row in running() if "supervisor.exe" in row]
        for pid in main:
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
        end = time.time()
        left_over(goal)
        open_app()
        time.sleep(1.5)
        picture("start-after-kill")
        log("the next start shows:", text().replace("\n", " / ")[:300])
        check(f"no session runs after the start: {goal}", current() is None)
        newest = call("get_history")[0]
        check(f"the killed session is in History: {goal}", newest["goal"] == goal, newest)
        report = call("get_session_report", id=newest["id"])
        check(f"and lost at most its last 16 seconds: {goal}", 0 <= (end - at) - report["duration_seconds"] <= 17, f"{report['duration_seconds']} of {end - at:.0f}")
        report_of(goal)
    new_log("after being killed")


@step
def after_an_update():
    """The next version installed over it; the first start, and the one after, each with another window in front."""
    quit_app("before the update")
    install("1.1.1")
    for turn in ("first", "second", "third"):
        notepad()
        time.sleep(0.5)
        open_app()
        time.sleep(2)
        hwnd = window(MAIN)
        left, top, right, bottom = rect(hwnd)
        over = uncovered((left + right) / 2, (top + bottom) / 2, hwnd)
        log(turn, "start after the update: version", js("return await inv('app_version')"), "| in front:", front(), "| over its middle:", over or "nothing")
        picture(f"{turn}-start-after-update")
        check(f"the {turn} start after an update is in view", seen(hwnd) and not over, over)
        check(f"nothing is said on the {turn} start", not there("#last-error") and not there(".modal-panel"), text(".modal-panel")[:200])
        check(f"settings and list are kept on the {turn} start", now()["settings"]["default_strictness"] == "strict" and any(rule["value"].lower() == "notepad" for rule in call("get_rules")))
        if turn != "third":
            quit_app(f"{turn} start after the update")


@step
def delete_all():
    tab("settings")
    click('[data-action="ask-delete-all"]')
    time.sleep(0.6)
    picture("delete-all")
    log("it asks:", text(".confirm-panel").replace("\n", " / "))
    click(".confirm-panel button.danger", times=2)
    check("Delete all history empties it", wait("nothing", lambda: call("get_history") == [], 6))
    begin("First after deleting")
    time.sleep(4)
    end = end_from("main")
    report_of("First after deleting")


def job_lines():
    open_app()
    skip_first_run()
    rewording()
    saved_wrong()
    quit_app("lines", expect=["phrase", "unreadable"])


def voice_page():
    tab("settings")
    if there('[data-action="back-settings"]'):
        return
    click('[data-action="open-voice-settings"]')
    time.sleep(1)


def edit_line(old, new, double=False):
    spot = js("const row = [...document.querySelectorAll('[data-action=\"open-phrase-editor\"]')].map((b) => [b.dataset.phraseId, b.closest('.line-row').querySelector('.line-text').innerText]); return row")
    ident = next((ident for ident, words in spot if old in words), None)
    if not ident:
        raise RuntimeError(f"no line {old!r} among {spot[:4]}")
    click(f'[data-action="open-phrase-editor"][data-phrase-id="{ident}"]', times=2 if double else 1)
    wait("the editor", lambda: there("#phrase-editor-text"), 4)
    click("#phrase-editor-text")
    key("ctrl", "a")
    type_text(new)
    return ident


@step
def rewording():
    """Reworded and kept only, twice over, with a restart after each; then an own line; then deleted."""
    voice_page()
    picture("voice-page")
    lines = js("return [...document.querySelectorAll('[data-action=\"open-phrase-editor\"]')].map((b) => b.closest('.line-row').querySelector('.line-text').innerText)")
    log("lines on the page:", len(lines), lines[:5])
    first = lines[0]
    words = ["Enough of that, back to the page you were writing.", "“Quotes”, <b>tags</b> & an émigré’s ünïcode 🙂 line."]
    old = first
    for turn, new in enumerate(words):
        ident = edit_line(old, new, double=bool(turn))
        picture(f"line-editor-{turn + 1}")
        click('[data-action="save-line"]', times=2)
        time.sleep(1)
        check(f"the popup closed after Save only ({turn + 1})", not there("#phrase-editor-text"), text(".feedback-toast"))
        library = call("get_phrase_library")
        kept = [line for line in library["phrase_overrides"] + library["custom_phrases"] if line["id"] == ident]
        check(f"the new words are saved once ({turn + 1})", len(kept) == 1 and kept[0]["text"] == new, kept)
        check(f"and on the page ({turn + 1})", new in text(), "")
        quit_app(f"a line reworded ({turn + 1})")
        open_app()
        voice_page()
        check(f"after a restart the line still has its new words ({turn + 1})", new in text(), text("#app")[:300] if new not in text() else "")
        picture(f"line-after-restart-{turn + 1}")
        old = new
    # The words it has now go into a session: the card shows a line, and it is one of the voice's.
    click('[data-action="add-line"]')
    wait("the editor", lambda: there("#phrase-editor-text"), 4)
    type_text("My own line, kept without a sound.")
    click('[data-action="save-line"]')
    time.sleep(1)
    check("an own line is added", "My own line, kept without a sound." in text())
    # Typed, then Escape: nothing kept.
    ident = edit_line("My own line", "Never mind this.")
    key("esc")
    time.sleep(0.5)
    check("Escape drops the change", "Never mind this." not in text() and not there("#phrase-editor-text"))
    edit_line("My own line", "My own line, kept without a sound")
    click('[data-action="delete-phrase"]', times=2)
    time.sleep(0.6)
    check("a double click on Delete only asks", there('[data-action="keep-phrase"]') or there("#phrase-editor-text"))
    picture("line-delete-asks")
    click('[data-action="delete-phrase"]', last=True)
    time.sleep(0.8)
    check("then it is gone", "My own line" not in text())


@step
def saved_wrong():
    """Lines saved by something that broke them: said once, set aside, and editing works again."""
    quit_app("before breaking the saved lines")
    copy = stored()
    keys = [row["key"] for row in copy.execute("SELECT key FROM setting")]
    log("saved settings:", keys)
    name = "voice.phrase_library"
    live = sqlite3.connect(DATA / "sessions.db")
    live.execute("UPDATE setting SET value = substr(value, 1, 20) WHERE key = ?", [name])
    live.commit(); live.close()
    open_app()
    time.sleep(1)
    said = text("#last-error")
    picture("lines-unreadable")
    check("a start with unreadable lines says so", said, said)
    quit_app("lines unreadable", expect=["phrase", "couldn't be read", "unreadable", "set aside"])
    open_app()
    time.sleep(1)
    check("the start after it says nothing", not there("#last-error"), text("#last-error"))
    voice_page()
    lines = js("return [...document.querySelectorAll('[data-action=\"open-phrase-editor\"]')].length")
    check("and the lines can be edited again", lines and not js("return document.querySelector('[data-action=\"open-phrase-editor\"]').disabled"), lines)


def history_off():
    """The place where History is kept can't be opened: a folder has its name."""
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / "sessions.db").mkdir()


def pomodoro_round(number, rounds, seconds):
    """Waits out a round and looks for its card."""
    words = card(seconds, moment=True)
    ok = words and f"Round {number} done" in words
    check(f"Round {number} done shows", ok, (words or "nothing").replace("\n", " / "))
    picture(f"round-{number}-done")
    return ok


def job_pomodoro():
    """History off, as a user would do it: two rounds of 25 with a break of 5, then again."""
    history_off()
    open_app()
    time.sleep(1)
    picture("history-off")
    check("the start says History is off", there(".notice-storage"), text(".notice-storage"))
    if there('[data-action="first-run-skip"]'):
        check("Getting started stays shut with History off", False)
        click('[data-action="first-run-skip"]')
    work()
    for turn in range(2):
        tab("session")
        click('[data-action="open-preflight"]')
        wait("the goal box", lambda: there("#preflight-goal"), 5)
        key("ctrl", "a")
        type_text(f"Two rounds, time {turn + 1}")
        if not there('[data-action="pomodoro-rhythm"]'):
            click('[data-mode="pomodoro"]')
        for _ in range(9):
            rounds = js("return +document.querySelector('.pomodoro-rounds b').innerText")
            if rounds == 2:
                break
            click(f'[data-action="pomodoro-rounds"][data-step="{-1 if rounds > 2 else 1}"]')
        picture("pomodoro-start")
        click('[data-action="confirm-start-session"]')
        at = time.time()
        session = wait("the session", current, 8)
        log("began:", session and [session["id"], session["duration_seconds"], session["pomodoro"]])
        check("the timer is up", timer_up())
        work()
        alive = time.time() + 25 * 60 - 20
        while time.time() < alive:
            time.sleep(20)
            move(random.randint(300, 500), random.randint(200, 400))
        pomodoro_round(1, 2, 60)
        log("after", round(time.time() - at), "s; focused per round", current()["pomodoro"]["rounds_focused_seconds"])
        if turn == 0:
            click('[data-action="dismiss-moment"]', timer=True, times=2)
            check("Got it closes it", card_gone())
        # On the second time the card is left alone until the break is over.
        while current()["pomodoro"]["phase"] == "break" and time.time() < at + 32 * 60:
            time.sleep(5)
            move(random.randint(300, 500), random.randint(200, 400))
        words = wait("Break over", lambda: "Break over" in text(timer=True) and text(timer=True), 20)
        picture("break-over")
        check("Break over shows", words, (words or "").replace("\n", " / "))
        time.sleep(1)
        click('[data-action="resume"]', timer=True, hold=1.5)
        check("round 2 starts from the card", wait("round 2", lambda: current()["pomodoro"]["phase"] == "work" and current()["pomodoro"]["round"] == 2, 4))
        if turn == 1:
            time.sleep(60)
            end_from("timer")
            break
        while current() and time.time() < at + 57 * 60:
            time.sleep(5)
            move(random.randint(300, 500), random.randint(200, 400))
        check("the session ends by itself after round 2", current() is None, round(time.time() - at))
        time.sleep(1.5)
        picture("pomodoro-ended")
        log("the page then:", text().replace("\n", " / ")[:400])
        if there('[data-action="close-session-over"]'):
            click('[data-action="close-session-over"]')
            time.sleep(1)
            picture("after-see-how-it-went")
    quit_app("Pomodoro with History off", expect=["storage"])


def job_rounds():
    """Short rounds (5 minutes and 1, which the start screen doesn't offer), with History off and then on:
    sessions right after each other, and Round 1 done each time."""
    for off in (True, False):
        if off:
            history_off()
        else:
            (DATA / "sessions.db").rmdir()
        open_app()
        time.sleep(1)
        if there('[data-action="first-run-skip"]'):
            click('[data-action="first-run-skip"]')
        work()
        for turn in range(3):
            goal = f"Short rounds {turn + 1}"
            call("start_session", input={"source": "start screen", "goal": goal, "duration_minutes": 25, "strictness": "normal", "exceptions": [],
                                         "pomodoro": {"work_minutes": 5, "break_minutes": 1, "rounds": 3}})
            at = time.time()
            check(f"the timer is up, History {'off' if off else 'on'}, {goal}", timer_up())
            time.sleep(280)
            pomodoro_round(1, 3, 40)
            if turn == 0:
                click('[data-action="dismiss-moment"]', timer=True, times=2, gap=0.2)
                card_gone()
                time.sleep(1)
                check("a double click on Got it does only that", current()["status"] == "active" and current()["pomodoro"]["phase"] == "break", [current()["status"], current()["pomodoro"]["phase"]])
                check("Break over comes", wait("Break over", lambda: "Break over" in text(timer=True), 80))
                click('[data-action="resume"]', timer=True, times=2)
                time.sleep(2)
                check("round 2 began, and a double press did not pause it", current()["status"] == "active" and current()["pomodoro"]["round"] == 2, [current()["status"], current()["pomodoro"]["round"]])
            # The first ends in round 2, the second with its card up, the third with its card closed.
            if turn == 2:
                click('[data-action="dismiss-moment"]', timer=True)
                card_gone()
            bring(window(MAIN))
            time.sleep(1.2)
            picture("main-window-in-pomodoro")
            end_from("main")
            time.sleep(1.5)
            if not off:
                report_of(goal)
            elif there('[data-action="close-session-over"]'):
                click('[data-action="close-session-over"]')
                time.sleep(0.5)
        quit_app(f"short rounds, History {'off' if off else 'on'}", expect=["storage"] if off else ())


def frozen(seconds=4):
    """Whether both of the app's windows stand still: their pictures, and the hook that reads the page."""
    from PIL import ImageGrab
    boxes = [rect(window(TIMER)), rect(window(MAIN))]
    before = [ImageGrab.grab(box, all_screens=True).tobytes() for box in boxes]
    time.sleep(seconds)
    after = [ImageGrab.grab(box, all_screens=True).tobytes() for box in boxes]
    try:
        js("return 1", timeout=3)
        answers = True
    except TimeoutError:
        answers = False
    return before[0] == after[0], before[1] == after[1], answers


@step
def alt_alone():
    """Alt (or F10) pressed by itself with Supervisor in front, as when changing the keyboard's language."""
    begin("Alt by itself")
    time.sleep(2)
    log("nothing pressed: timer still, main still, page answers:", frozen())
    ways = {"Alt": lambda: key("alt"), "Alt and Shift": lambda: key("alt", "shift"), "F10": lambda: send_f10(), "Alt and F": lambda: key("alt", "f"),
            "Alt after a click on the page": lambda: (click(".active-goal"), key("alt"))}
    ends = {"a click on the page": lambda: click_at(*[(a + b) // 2 for a, b in [(rect(window(MAIN))[0], rect(window(MAIN))[2]), (rect(window(MAIN))[1] + 640, rect(window(MAIN))[3])]]),
            "Escape": lambda: key("esc"), "Alt again": lambda: key("alt"), "another window": lambda: notepad()}
    for turn, (name, press) in enumerate(ways.items()):
        for end_name, stop in list(ends.items())[turn:turn + 1] + list(ends.items())[(turn + 2) % 4:(turn + 2) % 4 + 1]:
            bring(window(MAIN))
            time.sleep(1.2)
            press()
            time.sleep(0.7)
            still = frozen(5)
            picture(f"after-{name}".replace(" ", "-"))
            check(f"{name} by itself leaves the app running", not still[0] and still[2], f"timer still {still[0]}, main still {still[1]}, page answers {still[2]}")
            stop()
            time.sleep(0.8)
            log(f"   ended by {end_name}: timer still, main still, page answers:", frozen())
    end_from("main")
    time.sleep(1)


def send_f10():
    for flags in (0, 2):
        send(Input(1, Either(key=Key(vk=0x79, flags=flags))))
        time.sleep(0.04)


@step
def round_ends_after_alt():
    """Alt pressed in Supervisor, then hands off: does the round's end still show?"""
    work()
    for pressed in (False, True):
        call("start_session", input={"source": "start screen", "goal": f"Round with Alt {pressed}", "duration_minutes": 25, "strictness": "normal", "exceptions": [],
                                     "pomodoro": {"work_minutes": 5, "break_minutes": 1, "rounds": 2}})
        at = time.time()
        time.sleep(280)
        bring(window(MAIN))
        time.sleep(1)
        if pressed:
            key("alt")
        time.sleep(max(0, at + 312 - time.time()))
        picture(f"round-over-alt-{pressed}")
        hwnd = window(TIMER)
        left, top, right, bottom = rect(hwnd)
        check(f"12 s after the round's end its card is up, Alt pressed before it: {pressed}", left < 1200, rect(hwnd))
        time.sleep(20)
        picture(f"later-alt-{pressed}")
        key("esc")
        time.sleep(3)
        picture(f"after-escape-alt-{pressed}")
        words = text(timer=True)
        log("after Escape the timer window shows:", words.replace("\n", " / ")[:200])
        if there('[data-action="dismiss-moment"]', timer=True):
            click('[data-action="dismiss-moment"]', timer=True)
        end_from("main")
        time.sleep(1.5)
        if there('[data-action="close-session-over"]'):
            click('[data-action="close-session-over"]')
            time.sleep(0.5)


@step
def alt_tab():
    """The everyday ways to the window that hold Alt: Alt+Tab, Alt+Esc, Alt+Space and Escape, and Alt+F4 cancelled."""
    begin("Alt and Tab")
    work()
    held = []
    for turn in range(10):
        bring(window(MAIN))
        time.sleep(0.4)
        notepad()
        time.sleep(0.4)
        how = "tab" if turn < 8 else "esc"
        send(Input(1, Either(key=Key(vk=18)))); time.sleep(0.05)
        key(how, hold=[0.03, 0.3][turn % 2])
        time.sleep([0.05, 0.4][turn // 2 % 2])
        send(Input(1, Either(key=Key(vk=18, flags=2)))); time.sleep(0.9)
        there_now = front()
        still = frozen(3)
        held.append((how, there_now, still))
        if still[0] and "Supervisor" in there_now:
            picture(f"still-after-alt-{how}-{turn}")
            key("esc")
    log("Alt+Tab and Alt+Esc (in front after it; timer still, main still, page answers):", held)
    check("Alt+Tab and Alt+Esc to Supervisor leave it running", all(not (still[0] and still[1]) for _, _, still in held), held)
    bring(window(MAIN))
    time.sleep(0.5)
    key("alt", "space"); time.sleep(0.6)
    picture("alt-space")
    check("Alt+Space opens the window's own menu", u.FindWindowW("#32768", None) and u.IsWindowVisible(u.FindWindowW("#32768", None)))
    log("the window's own menu open:", frozen(3))
    key("esc"); time.sleep(0.6)
    still = frozen(3)
    log("the menu closed with Escape:", still)
    if still[0]:
        key("esc")
    end_from("main")
    report_of("Alt and Tab")


@step
def stands_still_for_long():
    """Two minutes after Alt by itself, with a distraction list and nothing else touched: does it end by itself, and does the session add up?"""
    at = begin("Two minutes still")
    time.sleep(3)
    bring(window(MAIN))
    key("alt")
    time.sleep(120)
    still = frozen(3)
    check("two minutes later the app runs again by itself", not still[0], still)
    picture("two-minutes-after-alt")
    key("esc")
    time.sleep(2)
    picture("two-minutes-after-escape")
    end = end_from("main")
    report_of("Two minutes still", end - at)


def job_alt():
    open_app()
    skip_first_run()
    alt_alone()
    alt_tab()
    round_ends_after_alt()
    stands_still_for_long()
    quit_app("Alt")


@step
def double_on_the_card():
    """A double click on each of the card's buttons, with Supervisor's own window behind, where it opens by itself."""
    begin("Double clicks")
    kept = []
    turns = [(button_name, gap) for button_name in ("dismiss-distraction", "allow-session") for gap in (0.1, 0.2, 0.35, 0.15, 0.25, 0.4)]
    for turn, (name, gap) in enumerate(turns):
        bring(window(MAIN))  # behind the card, as after starting a session
        time.sleep(0.5)
        notepad()
        if not card(45):
            check("a card came", False)
            continue
        time.sleep(0.5)
        picture(f"before-double-{name}-{turn}")
        click(f'[data-action="{name}"]', timer=True, times=2, gap=gap)
        time.sleep(1.2)
        after = current()
        kept.append((name, gap, after["status"], front()))
        picture(f"after-double-{name}-{turn}")
        check(f"a double click on {name} ({gap} s apart) does only that", after["status"] == "active", f"session is {after['status']}, in front {front()}")
        check(f"the keyboard stays where it was: {name}, {gap} s", "notepad" in front().lower(), front())
        if after["status"] != "active":
            click('[data-action="resume"], [data-action="toggle-mute"]')
            time.sleep(0.4)
        if after["exceptions"]:
            call("set_session_exception", rule=after["exceptions"][0], allowed=False)
        work()
        time.sleep(2)
    log("double clicks:", kept)
    end_from("main")
    report_of("Double clicks")


@step
def clicks_after_a_card():
    """One click on the card, then an ordinary one on the main window behind: what it reaches, and when."""
    begin("After a card")
    for turn in range(3):
        bring(window(MAIN))
        time.sleep(0.5)
        notepad()
        if not card(45):
            check("a card came", False)
            continue
        time.sleep(0.5)
        x, y = click('[data-action="dismiss-distraction"]', timer=True, gap=0)
        at, main, under = time.time(), window(MAIN), []
        while time.time() < at + 1:
            under.append((round(time.time() - at, 2), uncovered(x, y, main), uncovered(x, y - 120, main)))
            time.sleep(0.03)
        here = next((when for when, cover, _ in under if not cover), None)
        beside = next((when for when, _, cover in under if not cover), None)
        check("0.7 s after the card the spot under the pointer is the main window's again", here is not None and here < 0.7, here)
        check("beside the pointer it is at once", beside is not None and beside < 0.3, beside)
        log("under the pointer, and beside it:", under[:3], "... free after", here, beside)
        work()
        time.sleep(2)
    end_from("main")
    report_of("After a card")


@step
def under_the_card():
    """What else in the main window a card can lie over."""
    begin("Under the card")
    time.sleep(1)
    notepad()
    card(45)
    click('[data-action="open-session-rules"]')
    time.sleep(0.7)
    picture("edit-distractions-under-card")
    log("Edit distractions with a card up; its Done is under:", uncovered(*[place('[data-action="close-session-rules"]')[i] for i in (0, 1, 3)]) or "nothing")
    click('[data-action="dismiss-distraction"]', timer=True)
    time.sleep(0.5)
    click('[data-action="close-session-rules"]')
    end_from("main")
    report_of("Under the card")


def job_double():
    open_app()
    skip_first_run()
    strict()
    add_app("Notepad")
    double_on_the_card()
    clicks_after_a_card()
    under_the_card()
    quit_app("double")


@step
def locked():
    """Something else (a backup) holds the history file while settings, a distraction, a line and a session are saved."""
    hold = sqlite3.connect(DATA / "sessions.db", timeout=5, isolation_level=None)
    hold.execute("BEGIN IMMEDIATE")
    try:
        tab("settings")
        t = time.time()
        click("#default-strictness"); time.sleep(0.4); key("home"); key("enter")
        wait("something said", lambda: there("#last-error"), 12)
        picture("strictness-locked")
        log("Strictness while locked:", round(time.time() - t, 1), "s;", text("#last-error"), "| the page:", js("return document.querySelector('#default-strictness').value"), "| the app:", now()["settings"]["default_strictness"])
        check("Strictness that could not be saved says so and goes back", there("#last-error") and js("return document.querySelector('#default-strictness').value") == now()["settings"]["default_strictness"])
        t = time.time()
        click(".toggle-field:has(#status-window-enabled)")
        time.sleep(8)
        picture("timer-setting-locked")
        log("Session timer while locked:", text("#last-error"), "| the page:", js("return document.querySelector('#status-window-enabled').checked"), "| the app:", now()["settings"]["status_window_enabled"])
        click('[data-rule-action="add"]')
        time.sleep(0.4)
        type_text("Paint")
        click('form.rule-editor button[type="submit"]')
        time.sleep(8)
        picture("distraction-locked")
        log("a distraction while locked:", text(".rule-editor-error") or text(".feedback-toast"), "| on the list:", [rule for rule in call("get_rules") if rule["value"].lower() == "paint"])
        check("a distraction that could not be saved keeps the editor open", there("form.rule-editor"))
        key("esc")
    finally:
        hold.execute("ROLLBACK")
    time.sleep(1)
    tab("settings")
    strict()
    goal = "Started while locked"
    hold.execute("BEGIN IMMEDIATE")
    at = begin(goal)
    time.sleep(20)
    picture("session-locked")
    log("a session while locked:", text(".notice-storage"), "|", text("#last-error"), "| id", current()["id"])
    hold.execute("ROLLBACK")
    hold.close()
    time.sleep(20)
    end = end_from("main")
    report_of(goal, end - at)
    check("once it is saved in full, nothing says it may be missing from History", not there(".notice-storage"), text(".notice-storage"))


@step
def quit_under_a_card():
    """Quit asked three times while a card is up, cancelled, and the card that comes after."""
    begin("Quit under a card")
    for turn, way in enumerate(["Alt+F4", "the X", "Alt+F4 again"]):
        notepad()
        if not card(100):
            check("a card came", False)
            continue
        bring(window(MAIN))
        time.sleep(0.3)
        if way == "the X":
            left, top, right, _ = rect(window(MAIN))
            click_at(right - 30, top + 16)
        else:
            key("alt", "f4")
        asked = wait("the question", lambda: place('[data-action="confirm-quit"]'), 4)
        time.sleep(0.6)
        picture(f"quit-asked-{turn}")
        spot = place('[data-action="confirm-quit"]')
        check(f"the question can be seen with a card up: {way}", spot and not uncovered(spot[0], spot[1], spot[3]), spot and uncovered(spot[0], spot[1], spot[3]))
        key("esc")
        time.sleep(0.6)
        check(f"cancelled, the session goes on: {way}", current() and not there('[data-action="confirm-quit"]'))
        check(f"and its card, still not answered, is there again: {way}", card(4))
        if there('[data-action="dismiss-distraction"]', timer=True):
            click('[data-action="dismiss-distraction"]', timer=True)
            card_gone()
            time.sleep(0.5)
        check(f"the timer is back in its corner: {way}", seen(window(TIMER)) and there(".overlay-actions", timer=True))
        work()
        time.sleep(2)
    end_from("main")
    report_of("Quit under a card")


@step
def allowed_in_the_main_window():
    """The chip pressed while its card is up, and pressed again."""
    call("update_rules", rules=[rule for rule in call("get_rules") if rule["value"] == "Notepad"])  # the page shows only the first few chips
    begin("Allowed by its chip")
    u.SetWindowPos(window(MAIN), None, 980, 121, 0, 0, 5)  # its chips out from under the card
    for turn in range(2):
        notepad()
        if not card(100):
            check("a card came", False)
            continue
        names = js("return [...document.querySelectorAll('.session-rule-chips .rule-chip')].map((c) => c.innerText.toLowerCase())")
        index = next(i for i, name in enumerate(names) if "notepad" in name)
        click(f'.session-rule-chips [data-rule-index="{index}"]')
        gone = card_gone(3)
        picture(f"chip-pressed-{turn}")
        check("its card goes when it is allowed in the main window", gone)
        notepad()
        check("and doesn't come back while it is allowed", not wait("no card", lambda: there(".overlay-interrupt", timer=True), 20, quiet=True))
        click(f'.session-rule-chips [data-rule-index="{index}"]')
        time.sleep(1)
        log("counted again; a card at once:", there(".overlay-interrupt", timer=True))
        work()
        time.sleep(2)
    notepad()
    check("counted again, it has its card again", card(100))
    click('[data-action="dismiss-distraction"]', timer=True)
    card_gone()
    time.sleep(0.5)
    u.SetWindowPos(window(MAIN), None, 500, 121, 0, 0, 5)  # its state button out from under the timer
    end_from("main")
    report_of("Allowed by its chip")


@step
def quit_under_a_round():
    """The same under Round 1 done."""
    call("start_session", input={"source": "start screen", "goal": "Quit under a round", "duration_minutes": 25, "strictness": "normal", "exceptions": [],
                                 "pomodoro": {"work_minutes": 5, "break_minutes": 1, "rounds": 2}})
    work()
    time.sleep(285)
    check("Round 1 done shows", card(40, moment=True))
    bring(window(MAIN))
    key("alt", "f4")
    time.sleep(1.5)
    picture("quit-asked-under-a-round")
    spot = place('[data-action="confirm-quit"]')
    check("the question can be seen under Round 1 done", spot and not uncovered(spot[0], spot[1], spot[3]), spot and uncovered(spot[0], spot[1], spot[3]))
    key("esc")
    check("cancelled, Round 1 done is there again", card(4, moment=True))
    check("Break over still comes", wait("Break over", lambda: "Break over" in text(timer=True), 90))
    click('[data-action="resume"]', timer=True)
    time.sleep(1)
    check("and round 2 starts from it", current()["pomodoro"]["round"] == 2 and current()["status"] == "active")
    end_from("main")


def job_cards():
    open_app()
    skip_first_run()
    strict()
    add_app("Notepad")
    quit_under_a_card()
    allowed_in_the_main_window()
    quit_app("cards")


def question_seen():
    spot = place('[data-action="confirm-quit"]')
    return bool(spot) and not uncovered(spot[0], spot[1], spot[3])


@step
def round_ends_under_the_question():
    """Quit asked first, and the round ends while the question is open."""
    call("start_session", input={"source": "start screen", "goal": "The question stays", "duration_minutes": 25, "strictness": "normal", "exceptions": [],
                                 "pomodoro": {"work_minutes": 5, "break_minutes": 5, "rounds": 2}})
    at = time.time()
    work()
    time.sleep(280)
    bring(window(MAIN))
    key("alt", "f4")
    time.sleep(1.5)
    check("the question is asked before the round ends", question_seen() and current()["pomodoro"]["phase"] == "work", current()["pomodoro"]["phase"])
    wait("the round's end", lambda: current()["pomodoro"]["phase"] == "break", 40)
    time.sleep(4)
    picture("round-over-question-open")
    check("the round ended under the open question, which can still be seen", question_seen(), rect(window(TIMER)))
    work()
    check("left open behind another window, it holds no card back", card(5, moment=True))
    time.sleep(1)
    picture("question-left-behind")
    bring(window(MAIN))
    time.sleep(1.5)
    picture("question-in-front-again")
    check("back at the question, it can be seen again", question_seen(), rect(window(TIMER)))
    key("esc")
    check("cancelled, Round 1 done comes", card(5, moment=True))
    time.sleep(1)
    picture("round-over-after-cancel")
    log("the card says:", text(timer=True).replace("\n", " / "))
    click('[data-action="dismiss-moment"]', timer=True)
    check("Got it closes it", card_gone())
    end_from("main")


@step
def next_at_once():
    """A session ended and the next one started as fast as a mouse can, the timer setting on as it comes."""
    check("the timer setting is on, as it comes", now()["settings"]["status_window_enabled"])
    begin("The first of a row")
    check("the first has its timer", timer_up())
    time.sleep(6)
    for turn, where in enumerate(["main", "timer", "main", "timer"]):
        name = f"start {turn + 1}, the one before ended in the {where} window"
        bring(window(MAIN))
        before = current()["started_at"] if "started_at" in current() else None
        click('[data-action="stop"]', timer=where == "timer")
        ended = time.time()
        # Session done is clicked away beside its card; the report gives way to the Session page;
        # then Start focus session, then Start.
        pressed = []
        # One question to the page per press: what is on top of it to press next.
        while time.time() < ended + 15:
            spot = js("""const top = ['.session-over-backdrop', '[data-action="confirm-start-session"]', '[data-action="ask-delete-session"]', '[data-action="open-preflight"]']
                .find((name) => document.querySelector(name));
              if (!top) return null;
              const name = { '.session-over-backdrop': 'beside Session done', '[data-action="confirm-start-session"]': 'Start', '[data-action="ask-delete-session"]': 'Session', '[data-action="open-preflight"]': 'Start focus session' }[top];
              const r = document.querySelector(name === 'Session' ? '[data-tab="session"]' : top).getBoundingClientRect();
              return [name, name.startsWith('beside') ? 40 : r.x + r.width / 2, name.startsWith('beside') ? innerHeight - 40 : r.y + r.height / 2];""")
            if spot:
                corner = w.POINT(0, 0)
                u.ClientToScreen(window(MAIN), ctypes.byref(corner))
                click_at(corner.x + spot[1], corner.y + spot[2], gap=0.02)
                pressed.append(f"{spot[0]} {time.time() - ended:.1f}")
                if spot[0] == "Start":
                    break
        began = time.time()
        log(f"{name}: {began - ended:.1f} s from the press on End to the press on Start; before it:", ", ".join(pressed))
        check(f"within about two seconds: {name}", began - ended < 2.6, round(began - ended, 2))
        check(f"a new session runs: {name}", wait("the session", current, 5) and current()["elapsed_seconds"] <= 4, before)
        check(f"its timer window comes: {name}", timer_up(5))
        time.sleep(3)
        picture(f"next-at-once-{turn + 1}")
        check(f"and stays, with its buttons: {name}", seen(window(TIMER)) and there(".overlay-actions", timer=True), rect(window(TIMER)))
    end_from("main")


def job_next():
    open_app()
    skip_first_run()
    next_at_once()
    time.sleep(1)
    if there('[data-action="close-session-over"]'):
        click('[data-action="close-session-over"]')
    quit_app("next at once")


def job_qopen():
    open_app()
    skip_first_run()
    round_ends_under_the_question()
    time.sleep(1)
    if there('[data-action="close-session-over"]'):
        click('[data-action="close-session-over"]')
    quit_app("the question stays")


@step
def saved_after_its_end():
    """Something else holds the history file while a session ends; it lets go, and the app saves the session by itself."""
    goal = "Saved after its end"
    begin(goal)
    time.sleep(20)
    today = lambda: js("return document.querySelector('.cal-day.is-today')?.getAttribute('aria-label') ?? ''")
    hold = sqlite3.connect(DATA / "sessions.db", timeout=5, isolation_level=None)
    hold.execute("BEGIN IMMEDIATE")
    try:
        click('[data-action="stop"]')
        check("the notice comes", wait("the notice", lambda: there(".notice-storage"), 60), text(".notice-storage") if there(".notice-storage") else "")
        time.sleep(2)
        if there('[data-action="close-session-over"]'):
            left, _, _, bottom = rect(window(MAIN))
            click_at(left + 40, bottom - 40)
            time.sleep(0.5)
        picture("not-saved-yet")
        log("not saved yet; today is", today(), "| sessions:", [item["goal"] for item in call("get_history")])
        check("today has no focus yet", "no focus" in today(), today())
    finally:
        hold.execute("ROLLBACK")
        hold.close()
    at = time.time()
    saved = wait("the late save", lambda: now()["storage_notice"] is None and [item for item in call("get_history") if item["goal"] == goal], 60)
    check("the app saves it by itself", saved, round(time.time() - at, 1))
    time.sleep(3)
    picture("saved-late")
    check("the notice goes from the page", not there(".notice-storage"), text(".notice-storage") if there(".notice-storage") else "")
    check("today counts it", "focused" in today(), today())
    time.sleep(6)
    check("no report opened by itself", not there('[data-action="ask-delete-session"]') and there(".cal-day.is-today"))
    log("Home says:", text().replace("\n", " / ")[:600])
    tab("history")
    time.sleep(1)
    picture("history-after-late-save")
    check("History has it", goal in text(), text().replace("\n", " / ")[:400])
    # The session after it is offered as always.
    begin("After the late one")
    time.sleep(8)
    end_from("main")
    report_of("After the late one")
    check("History has both", [item["goal"] for item in call("get_history")][:2] == ["After the late one", goal])


def job_late():
    open_app()
    skip_first_run()
    saved_after_its_end()
    quit_app("late", expect=["locked", "busy"])


def reloaded(way):
    """Presses `way`; whether the page was loaded again."""
    js("window.__before = true; return true")
    bring(window(MAIN))
    way()
    gone = wait("the page loaded again", lambda: js("return !window.__before && !!document.querySelector('[data-tab]')"), 6, quiet=True)
    time.sleep(1.5)
    return bool(gone)


@step
def reload_under_the_question():
    """F5 while the Quit question is open, then a distraction: its card must still come."""
    begin("Loaded again")
    check("the timer is up", timer_up())
    bring(window(MAIN))
    key("alt", "f4")
    check("the question is asked", wait("the question", question_seen, 4))
    f5 = reloaded(lambda: key("f5"))
    log("F5 loads the page again:", f5)
    picture("after-f5-under-the-question")
    log("the question is", "still there" if there('[data-action="confirm-quit"]') else "gone")
    check("the session goes on", current())
    if there('[data-action="confirm-quit"]'):
        key("esc")
    notepad()
    check("after that a distraction still brings its card", card(100))
    picture("card-after-reload")
    if there('[data-action="dismiss-distraction"]', timer=True):
        click('[data-action="dismiss-distraction"]', timer=True)
        card_gone()
    work()


@step
def what_a_reload_loses():
    """Only to be told: the other ways to load the page again, and what is gone after."""
    log("Ctrl+R loads the page again:", reloaded(lambda: key("ctrl", "r")))
    left, top, right, bottom = rect(window(MAIN))
    move(left + 300, bottom - 60)
    for flags in (8, 16):
        send(Input(0, Either(mouse=Mouse(flags=flags))))
        time.sleep(0.05)
    time.sleep(1)
    picture("right-click")
    log("with the right-click menu open, R:", reloaded(lambda: key("r")))
    key("esc")
    tab("settings")
    log("F5 on Settings:", reloaded(lambda: key("f5")), "| the page:", text().replace("\n", " / ")[:160])
    picture("f5-on-settings")
    click('[data-tab="settings"]')
    click('[data-rule-action="add"]')
    time.sleep(0.3)
    type_text("Half typed")
    log("F5 in a half typed distraction:", reloaded(lambda: key("f5")), "| the form is", "there" if there("form.rule-editor") else "gone")
    nudged = current()["metrics"]["nudges"]
    notepad()
    log("a card after all that:", bool(card(100)))
    time.sleep(1)
    log("its words:", text(timer=True).replace("\n", " / "))
    picture("card-after-reloads")
    if there('[data-action="dismiss-distraction"]', timer=True):
        click('[data-action="dismiss-distraction"]', timer=True)
        card_gone()
    work()
    time.sleep(1)
    end_from("main")
    time.sleep(0.4)
    log("Session done is", "there" if there(".session-over-card") else "not there")
    report_of("Loaded again")
    # The end right after a reload, and a reload on the Session done card.
    begin("Ended at once after F5")
    time.sleep(6)
    log("F5:", reloaded(lambda: key("f5")))
    click('[data-action="stop"]')
    log("Session done after that:", bool(wait("Session done", lambda: there(".session-over-card"), 5)))
    log("F5 on Session done:", reloaded(lambda: key("f5")), "| Session done is", "there" if there(".session-over-card") else "gone", "| the report is", "open" if there('[data-action="ask-delete-session"]') else "not open")
    picture("f5-on-session-done")
    time.sleep(1)
    tab("session")
    click('[data-action="open-preflight"]')
    time.sleep(0.4)
    key("ctrl", "a")
    type_text("Half a goal")
    log("F5 on the start screen:", reloaded(lambda: key("f5")), "| the start screen is", "there" if there("#preflight-goal") else "gone")


def job_reload():
    open_app()
    skip_first_run()
    strict()
    add_app("Notepad")
    reload_under_the_question()
    what_a_reload_loses()
    quit_app("reload")


GAPS = (0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.4)


def cancel_twice(what, still, gap, over=None):
    """Asks to quit and presses Cancel twice; `still` says whether the card under it was left alone.
    With `over`, the main window lies where Cancel is over that button of the card."""
    button_at = over and place(over, timer=True)
    js("""if (!window.__presses) { window.__presses = []; for (const name of ['mousedown', 'click', 'dblclick']) addEventListener(name, (e) => __presses.push(name + ' ' + e.detail), true); }
          window.__presses.length = 0; return true""", timer=True)
    bring(window(MAIN))
    time.sleep(0.3)
    key("alt", "f4")
    if not wait("the question", question_seen, 4):
        check(f"the question is asked: {what}, {gap} s", False)
        return None
    time.sleep(0.5)
    spot = place('[data-action="cancel-quit"]')
    if button_at:
        left, top, _, _ = rect(window(MAIN))
        u.SetWindowPos(window(MAIN), None, int(left + button_at[0] - spot[0]), int(top + button_at[1] - spot[1]), 0, 0, 5)
        time.sleep(0.5)
        spot = place('[data-action="cancel-quit"]')
    click('[data-action="cancel-quit"]', times=2, gap=gap)
    time.sleep(1.5)
    alone = bool(still())
    picture(f"{what}-after-two-presses-{gap}")
    log("what the card's page was given, with its counts:", js("return window.__presses", timer=True))
    over = uncovered(spot[0], spot[1], spot[3])
    check(f"two presses on Cancel, {gap} s apart, leave the card alone: {what}", alone, [current()["status"], current()["exceptions"], current()["pomodoro"] and current()["pomodoro"]["phase"], "Cancel's place is under " + (over or "nothing")])
    return alone


def buttons_of_the_card():
    return js("return [...document.querySelectorAll('.overlay-interrupt button')].map((b) => { const r = b.getBoundingClientRect(); return [b.innerText.replaceAll('\\n', ' '), Math.round(r.x + screenX), Math.round(r.y), Math.round(r.right + screenX), Math.round(r.bottom)]; })", timer=True)


@step
def cancel_twice_over_a_distraction():
    begin("Cancel twice")
    for over in (None, '[data-action="allow-session"]', '[data-action="dismiss-distraction"]'):
        for gap in (0.08, 0.15, 0.25, 0.4):
            if not there(".interrupt-alert h2", timer=True):
                work()
                time.sleep(2)
                bring(window(MAIN))
                notepad()
                if not card(100):
                    check("a card came", False)
                    continue
                time.sleep(0.5)
                log("the card at", rect(window(TIMER)), "its buttons:", buttons_of_the_card())
            still = lambda: there(".interrupt-alert h2", timer=True) and not current()["exceptions"] and current()["status"] == "active"
            cancel_twice("a distraction" + (", over " + over[14:-2] if over else ""), still, gap, over)
            for rule in current()["exceptions"]:
                call("set_session_exception", rule=rule, allowed=False)
    end_from("main")


@step
def cancel_twice_over_a_round():
    call("start_session", input={"source": "start screen", "goal": "Cancel twice at a round", "duration_minutes": 25, "strictness": "normal", "exceptions": [],
                                 "pomodoro": {"work_minutes": 5, "break_minutes": 2, "rounds": 2}})
    work()
    time.sleep(285)
    check("Round 1 done shows", card(40, moment=True))
    time.sleep(1)
    log("the card at", rect(window(TIMER)), "its buttons:", buttons_of_the_card())
    for over, gap in [(None, gap) for gap in (0.08, 0.2, 0.4)] + [('[data-action="dismiss-moment"]', gap) for gap in (0.08, 0.15, 0.25, 0.4)]:
        if not there(".moment-round-over", timer=True):
            break
        cancel_twice("Round 1 done" + (", over Got it" if over else ""), lambda: there(".moment-round-over", timer=True), gap, over)
    u.SetWindowPos(window(MAIN), None, 500, 121, 0, 0, 5)
    check("Break over shows", wait("Break over", lambda: there(".moment-break-over", timer=True), 150))
    time.sleep(1)
    log("the card at", rect(window(TIMER)), "its buttons:", buttons_of_the_card())
    for gap in GAPS:
        if not there(".moment-break-over", timer=True):
            break
        cancel_twice("Break over", lambda: there(".moment-break-over", timer=True) and current()["pomodoro"]["round"] == 1, gap)
    end_from("main")


def job_twicecard():
    open_app()
    skip_first_run()
    strict()
    add_app("Notepad")
    cancel_twice_over_a_distraction()
    quit_app("cancel twice, a distraction")


def job_twiceround():
    open_app()
    skip_first_run()
    cancel_twice_over_a_round()
    quit_app("cancel twice, a round")


def popups():
    """Windows in view that a right click or a key can bring: every one but the known ones."""
    return {hwnd for hwnd in windows() if seen(hwnd) and rect(hwnd)[2] - rect(hwnd)[0] > 20 and rect(hwnd)[3] - rect(hwnd)[1] > 20}


def right_click(x, y):
    """Right click; the size of the menu that came, or None."""
    before = popups()
    move(x, y)
    time.sleep(0.05)
    for flags in (8, 16):
        send(Input(0, Either(mouse=Mouse(flags=flags))))
        time.sleep(0.05)
    menu = wait("a menu", lambda: popups() - before, 1.5, 0.05, quiet=True)
    time.sleep(0.4)
    return rect(next(iter(menu))) if menu else None


def same_page(timer=False):
    return js("return window.__before === true", timer=timer)


def clipboard():
    return shell("Get-Clipboard -Raw")


@step
def half_typed():
    """Every key that loads the page again, with a distraction half typed."""
    tab("settings")
    click('[data-rule-action="add"]')
    time.sleep(0.4)
    type_text("Half typed")
    for names in (("f5",), ("ctrl", "f5"), ("shift", "f5"), ("ctrl", "r"), ("ctrl", "shift", "r"), ("pagerefresh",)):
        way = "+".join(names)
        js("window.__before = true; return true")
        key(*names)
        time.sleep(2.5)
        wait("the page", lambda: js("return !!document.querySelector('[data-tab]')"), 8)
        kept = there("#rule-name") and js("return document.querySelector('#rule-name').value")
        check(f"{way} keeps what was typed", same_page() and kept == "Half typed", kept)
        if not there("#rule-name"):
            tab("settings")
            click('[data-rule-action="add"]')
            time.sleep(0.4)
            type_text("Half typed")
    picture("half-typed")


@step
def fields_as_before():
    """Copy, paste, undo, Tab and Enter, and the menu in a field."""
    def value():
        return js("return document.querySelector('#rule-name').value")
    click("#rule-name")
    key("ctrl", "a")
    key("ctrl", "c")
    time.sleep(0.3)
    check("Ctrl+C copies", clipboard() == value(), clipboard())
    key("end")
    key("ctrl", "v")
    time.sleep(0.2)
    check("Ctrl+V pastes", value() == "Half typedHalf typed", value())
    key("ctrl", "z")
    time.sleep(0.2)
    check("Ctrl+Z takes it back", value() == "Half typed", value())
    key("ctrl", "a")
    key("ctrl", "x")
    time.sleep(0.2)
    check("Ctrl+X cuts", value() == "", value())
    spot = place("#rule-name")
    menu = right_click(spot[0], spot[1])
    picture("menu-in-a-field")
    check("a right click in a field gives a menu", menu, menu)
    if menu:
        for _ in range(12):  # down to Paste: pressed until the field has it, never past the end of the menu
            key("down")
        key("esc")
        right_click(spot[0], spot[1])
        key("p")
        time.sleep(0.3)
        if not value():
            key("enter")
        time.sleep(0.5)
        check("its Paste pastes", value() == "Half typed", value())
    key("esc") if value() == "" else None
    key("ctrl", "a")
    type_text("Mspaint")
    at = [js("const e = document.activeElement; return [[...document.querySelectorAll('*')].indexOf(e), e.tagName + ' ' + (e.id || e.name || e.textContent.trim().slice(0, 20))]")]
    for _ in range(3):
        key("tab")
        time.sleep(0.15)
        at.append(js("const e = document.activeElement; return [[...document.querySelectorAll('*')].indexOf(e), e.tagName + ' ' + (e.id || e.name || e.textContent.trim().slice(0, 20))]"))
    check("Tab goes from one to the next", len({spot[0] for spot in at}) == 4 and at[0][1] == 'INPUT rule-name', at)
    click("#rule-name")
    key("enter")
    check("Enter adds it", wait("it on the list", lambda: [rule for rule in call("get_rules") if rule["value"].lower() == "mspaint"], 5))


@step
def right_clicks():
    """The menu on empty space, a button, a slider, a dead button, a heading, selected text."""
    tab("session")
    js("window.__before = true; return true")
    left, top, right, bottom = rect(window(MAIN))
    def none(what, x, y, timer=False):
        menu = right_click(x, y)
        picture("right-click-" + what.replace(" ", "-"))
        check(f"a right click gives no menu: {what}", not menu, menu)
        if menu:
            key("esc")
            time.sleep(0.3)
    none("empty space", left + 14, bottom - 30)
    spot = place('[data-action="open-preflight"]')
    none("a button", spot[0], spot[1])
    spot = place(".brand")
    none("the name", spot[0], spot[1])
    click('[data-action="open-preflight"]')
    time.sleep(0.5)
    spot = place("#preflight-duration")
    none("a slider", spot[0], spot[1])
    key("esc")
    time.sleep(0.5)
    # Selected text, by three quick presses on a sentence.
    quote = js("const e = [...document.querySelectorAll('.home-ready p, .home-ready blockquote, .home-ready span')].find((e) => e.children.length === 0 && e.textContent.trim().length > 25 && e.getClientRects().length); if (!e) return null; e.dataset.probe = '1'; return e.textContent.trim()")
    log("the sentence:", quote)
    if quote:
        spot = place("[data-probe]")
        click_at(spot[0], spot[1], times=3, gap=0.08)
        time.sleep(0.4)
        log("selected:", js("return String(getSelection())"))
        menu = right_click(spot[0], spot[1])
        picture("right-click-selected-text")
        check("a right click on selected text gives a menu", menu, menu)
        key("esc")
        time.sleep(0.3)
        none("beside the selected text", left + 14, bottom - 30)
        click_at(spot[0], spot[1], times=3, gap=0.08)
        key("ctrl", "c")
        time.sleep(0.3)
        check("Ctrl+C copies selected text", (clipboard() or "x").strip() in quote or quote in clipboard(), clipboard())
    begin("Right clicks")
    check("the timer is up", timer_up())
    time.sleep(1)
    l, t, r, b = rect(window(TIMER))
    none("the timer window", (l + r) / 2, t + 70)
    js("window.__before = true; return true", timer=True)
    click('[data-action="toggle-overlay-more"]', timer=True)
    time.sleep(0.4)
    u.SetForegroundWindow(window(TIMER))
    time.sleep(0.4)
    log("in front:", front())
    key("f5")
    time.sleep(2)
    check("F5 on the timer window leaves it", same_page(timer=True) and there(".overlay-more-body", timer=True))
    end_from("main")
    report_of("Right clicks")


@step
def what_else_the_browser_answers():
    """Told, not judged: what each of a browser's other keys does here."""
    tab("session")
    click('[data-tab="settings"]')
    click('[data-rule-action="add"]')
    time.sleep(0.4)
    type_text("Still here")
    for names in (("ctrl", "f"), ("f3",), ("ctrl", "g"), ("ctrl", "s"), ("ctrl", "o"), ("ctrl", "u"), ("ctrl", "j"), ("ctrl", "h"), ("ctrl", "n"), ("ctrl", "t"), ("ctrl", "l"),
                  ("ctrl", "shift", "i"), ("f12",), ("f7",), ("f11",), ("alt", "left"), ("alt", "right"), ("pageback",), ("ctrl", "w"), ("ctrl", "p")):
        bring(window(MAIN))
        js("window.__before = true; return true")
        before, scale = popups(), js("return [devicePixelRatio, innerWidth, location.href]")
        key(*names)
        time.sleep(1.8)
        came = [(title(hwnd) or "no title", rect(hwnd)) for hwnd in popups() - before]
        picture("key-" + "-".join(names))
        try:
            after = js("return [devicePixelRatio, innerWidth, location.href]", timeout=6)
            log("+".join(names), "| windows that came:", came or "none", "| the page", "the same" if same_page() else "LOADED AGAIN", "" if after == scale else f"{scale} -> {after}", "| typed:", there("#rule-name") and js("return document.querySelector('#rule-name').value"))
        except (RuntimeError, TimeoutError) as error:
            log("+".join(names), "| windows that came:", came or "none", "| the page does not answer:", error)
        for hwnd in popups() - before:
            u.PostMessageW(hwnd, 0x10, 0, 0)
        # Its own things close with Escape; then a fresh form, with nothing over it.
        for _ in range(3):
            key("esc")
            time.sleep(0.5)
        picture("after-esc-" + "-".join(names))
        tab("settings")
        if there("#rule-name"):
            click("#rule-name")
            key("esc")
            time.sleep(0.3)
        click('[data-rule-action="add"]')
        time.sleep(0.4)
        type_text("Still here")
    spot = place("#rule-name")
    for name, flags, data in (("the mouse's back button", (0x80, 0x100), 1), ("its forward button", (0x80, 0x100), 2)):
        move(spot[0], spot[1] + 200)
        for flag in flags:
            send(Input(0, Either(mouse=Mouse(data=data, flags=flag))))
            time.sleep(0.05)
        time.sleep(1.5)
        log(name, "| the page", "the same" if same_page() else "LOADED AGAIN", "| typed:", there("#rule-name") and js("return document.querySelector('#rule-name').value"))
    send(Input(1, Either(key=Key(vk=17))))
    for _ in range(3):
        send(Input(0, Either(mouse=Mouse(data=120, flags=0x800))))
        time.sleep(0.1)
    send(Input(1, Either(key=Key(vk=17, flags=2))))
    time.sleep(0.5)
    log("Ctrl+wheel: the page's scale is", js("return [devicePixelRatio, innerWidth]"))
    picture("ctrl-wheel")


@step
def a_dropped_file():
    """A file let go over the window by accident."""
    folder = pathlib.Path("C:/dropped")
    folder.mkdir(exist_ok=True)
    (folder / "a page.html").write_text("<h1>Somewhere else</h1>")
    subprocess.Popen(["explorer.exe", str(folder).replace("/", "\\")])
    hwnd = wait("the folder", lambda: next((h for h in windows() if u.IsWindowVisible(h) and "dropped" in title(h)), None), 25)
    u.SetWindowPos(hwnd, None, 60, 60, 430, 420, 4)
    bring(window(MAIN))
    if not there("#rule-name"):
        tab("settings")
        click('[data-rule-action="add"]')
        time.sleep(0.4)
        type_text("Still here")
    js("window.__before = true; return true")
    bring(hwnd)
    time.sleep(1.5)
    picture("before-the-drop")
    left, top, right, bottom = rect(window(MAIN))
    for what, x, y in (("a field", left + 400, top + 560), ("empty space", left + 13, top + 600), ("the name at the top", left + 250, top + 60)):
        move(265, 236)
        button(True)
        time.sleep(0.3)
        for part in range(1, 26):
            u.SetCursorPos(int(265 + (x - 265) * part / 25), int(236 + (y - 236) * part / 25))
            send(Input(0, Either(mouse=Mouse(flags=1))))
            time.sleep(0.04)
        time.sleep(0.5)
        picture("over-" + what.replace(" ", "-"))
        button(False)
        time.sleep(3)
        picture("dropped-on-" + what.replace(" ", "-"))
        try:
            same = js("return window.__before === true && document.querySelector('#rule-name')?.value", timeout=8)
        except (RuntimeError, TimeoutError) as error:
            same = f"the page does not answer: {error}"
        check(f"a file dropped on {what} leaves the app where it was", same and "Still here" in str(same), same)
        bring(hwnd)
        time.sleep(0.5)


def job_keys():
    open_app()
    skip_first_run()
    half_typed()
    fields_as_before()
    right_clicks()
    quit_app("keys")


def job_otherkeys():
    open_app()
    skip_first_run()
    what_else_the_browser_answers()
    a_dropped_file()


def job_qround():
    open_app()
    skip_first_run()
    quit_under_a_round()
    time.sleep(1)
    if there('[data-action="close-session-over"]'):
        click('[data-action="close-session-over"]')
    quit_app("quit under a round")


def menu_up():
    u.FindWindowW.restype = w.HWND
    hwnd = u.FindWindowW("#32768", None)
    return bool(hwnd and u.IsWindowVisible(hwnd))


@step
def timer_keyboard():
    """Whether the timer window ever has the keyboard, and what Alt and F10 do there."""
    begin("The timer's keyboard")
    time.sleep(1)
    timer = window(TIMER)
    log("the timer window's styles:", hex(u.GetWindowLongW(timer, -16) & 0xFFFFFFFF), hex(u.GetWindowLongW(timer, -20) & 0xFFFFFFFF))
    left, top, right, bottom = rect(timer)

    def try_keys(how):
        mine = u.GetForegroundWindow() == timer
        log(f"{how}: in front is", front(), "| the timer has the keyboard:", mine)
        if mine:
            for name, press in {"Alt": lambda: key("alt"), "F10": send_f10}.items():
                press()
                time.sleep(0.6)
                still = frozen(4)
                picture(f"timer-{name}")
                check(f"{name} with the timer in front leaves the app running ({how})", not still[0] and still[2], still)
                key("esc")
                time.sleep(0.5)
        return mine

    got = []
    notepad()
    click_at((left + right) // 2, top + 14)
    time.sleep(0.5)
    got.append(("a click on its title bar", try_keys("a click on its title bar")))
    notepad()
    click_at((left + right) // 2, top + 60)
    time.sleep(0.5)
    got.append(("a click on its page", try_keys("a click on its page")))
    notepad()
    click('[data-action="toggle-overlay-more"]', timer=True)
    time.sleep(0.5)
    got.append(("a click on More", try_keys("a click on More")))
    notepad()
    move((left + right) // 2, top + 14); button(True); time.sleep(0.2)
    move((left + right) // 2 - 80, top + 60); time.sleep(0.2); button(False); time.sleep(0.5)
    got.append(("dragged by its title bar", try_keys("dragged by its title bar")))
    # Alt+Tab, going one further each time, and a picture of what it offers.
    for steps in range(1, 6):
        notepad()
        send(Input(1, Either(key=Key(vk=18)))); time.sleep(0.05)
        for _ in range(steps):
            key("tab"); time.sleep(0.15)
        if steps == 1:
            time.sleep(0.6)
            picture("alt-tab-offers")
        send(Input(1, Either(key=Key(vk=18, flags=2)))); time.sleep(0.8)
        got.append((f"Alt+Tab {steps}", try_keys(f"Alt+Tab {steps}")))
    u.SetForegroundWindow(timer)
    bring(timer)
    time.sleep(0.5)
    got.append(("put in front by another program", try_keys("put in front by another program")))
    log("the timer had the keyboard after:", [how for how, mine in got if mine])
    end_from("main")
    report_of("The timer's keyboard")


@step
def window_menu(way):
    """Alt+Space opened `way`: does the app go on while the menu is open, and after Escape? Does it still work?"""
    begin(f"Alt+Space {way}")
    time.sleep(1)
    for turn in range(2):
        bring(window(MAIN))
        time.sleep(0.5)
        key("alt", "space"); time.sleep(0.7)
        picture(f"menu-{way}-{turn}")
        up, still = menu_up(), frozen(4)
        key("esc"); time.sleep(0.6)
        after, gone = frozen(4), not menu_up()
        log(f"RESULT {way} {turn}: menu up {up}; while open (timer still, main still, page answers) {still}; Escape closed it {gone}; after it {after}")
        check(f"the window's menu opens, and the app goes on beside it ({turn})", up and not still[0] and not still[1] and still[2], (up, still))
        check(f"one Escape closes it, and the app goes on ({turn})", gone and not after[0] and after[2], (gone, after))
        if after[0]:
            key("esc"); time.sleep(0.4)
    key("alt", "space"); time.sleep(0.6)
    key("n"); time.sleep(0.8)
    check("Alt+Space and N minimises", bool(u.IsIconic(window(MAIN))))
    bring(window(MAIN)); time.sleep(0.6)
    key("alt", "space"); time.sleep(0.6)
    key("x"); time.sleep(0.8)
    check("Alt+Space and X makes it full size", bool(u.IsZoomed(window(MAIN))))
    key("alt", "space"); time.sleep(0.6)
    picture(f"menu-{way}-full-size")
    key("r"); time.sleep(0.8)
    check("Alt+Space and R brings its size back", not u.IsZoomed(window(MAIN)))
    key("esc")
    end_from("main")
    report_of(f"Alt+Space {way}")


def job_menu():
    open_app()
    skip_first_run()
    window_menu("menu")
    quit_app("the window's menu")


def job_locked():
    open_app()
    skip_first_run()
    locked()
    whole_history("after the file was held")
    quit_app("locked", expect=["locked", "busy"])


def job_browser():
    """A real browser at a real address on the list, and Getting started's practice with it."""
    edge = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    profile = str(OUT.parent / "edge-profile")
    subprocess.Popen([edge, f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check", "--disable-sync", "--window-position=60,60",
                      "--window-size=1000,760", "https://example.com"])
    def is_edge(h):
        return u.IsWindowVisible(h) and program(owner(h)).lower() == edge.lower() and "Edge" in title(h)
    browser = wait("Edge", lambda: next((h for h in windows() if is_edge(h)), None), 40)
    time.sleep(4)

    def go(address):
        bring(browser)
        key("ctrl", "l")
        type_text(address)
        key("enter")
        time.sleep(3)
        left, top, right, bottom = rect(browser)
        click_at(left + 14, bottom - 60)
        log("the browser is at:", title(browser))

    open_app()
    getting_started(go, browser)
    strict()
    in_the_browser(go, browser)
    whole_history("after the browser job")
    quit_app("browser")


@step
def getting_started(go, browser):
    wait("Getting started", lambda: there('[data-action="first-run-next"]'), 8)
    click('[data-action="first-run-next"]', times=2)
    time.sleep(0.6)
    log("after two quick presses of Next:", text("#first-run-title"))
    while not there('[data-action="first-run-practice"]'):
        click('[data-action="first-run-next"]' if "distractions" in text("#first-run-title").lower() or "remind" in text("#first-run-title").lower() else '[data-action="first-run-back"]')
        time.sleep(0.6)
    picture("practice")
    said = text(".first-run-copy")
    log(said)
    click('[data-action="first-run-practice"]', times=2)
    wait("the practice", current, 5)
    target = re.search(r"open (.+?) and leave", said).group(1)
    address = next((rule["value"] for rule in call("get_rules") if rule["target"] == "website" and rule["value"].split(".")[0].lower() == target.lower().split(".")[0].replace(" ", "")), "youtube.com")
    go(address)
    words = card(50)
    check("the practice's card came", words, (words or "").replace("\n", " / "))
    picture("practice-card")
    click('[data-action="dismiss-distraction"]', timer=True, times=2, gap=0.2)
    check("it brings Getting started to its last step", wait("the last step", lambda: there('[data-action="first-run-close"]'), 8), text("#first-run-title"))
    time.sleep(1)
    check("and a double click on the card leaves it there", there('[data-action="first-run-close"]'))
    picture("practice-done")
    if there('[data-action="first-run-close"]'):
        click('[data-action="first-run-close"]')
    time.sleep(1)
    check("the practice is not in History", call("get_history") == [])


@step
def in_the_browser(go, browser):
    go("example.com")
    at = begin("Read the docs")
    bring(browser)
    time.sleep(6)
    check("example.com is work", current()["focus"] and not current()["focus"]["distracting"], current()["focus"] and current()["focus"]["activity"])
    click('[data-action="toggle-overlay-more"]', timer=True)
    time.sleep(0.4)
    picture("more-in-browser")
    go("reddit.com")
    words = card(50)
    check("Reddit is caught", words and "eddit" in words, (words or "").replace("\n", " / "))
    picture("reddit-card")
    click('[data-action="dismiss-distraction"]', timer=True)
    check("Back to my task closes it", card_gone())
    go("youtube.com")
    words = card(50)
    check("YouTube right after it is caught too", words and "ouTube" in words, (words or "").replace("\n", " / "))
    click('[data-action="allow-session"]', timer=True)
    card_gone()
    check("no card for YouTube once it is allowed", not wait("no card", lambda: there(".overlay-interrupt", timer=True), 38, quiet=True))
    go("reddit.com")
    check("Reddit still is", card(50))
    # Allow it from the main window while its card is up, then count it again.
    tab("session")
    names = js("return [...document.querySelectorAll('.session-rule-chips .rule-chip')].map((c) => [c.innerText, c.getAttribute('aria-pressed')])")
    log("the live card's chips:", names)
    index = next((i for i, (name, _) in enumerate(names) if "reddit" in name.lower()), None)
    if index is not None:
        click(f'.session-rule-chips [data-rule-index="{index}"]', times=1)
        time.sleep(1.2)
        picture("allowed-while-card-up")
        log("allowed in the main window while its card is up; the timer window shows:", text(timer=True).replace("\n", " / ")[:200])
        time.sleep(18)
        still_up = there(".overlay-interrupt", timer=True)
        check("20 s after allowing it in the main window its card is gone", not still_up)
        bring(browser)
        log("back in the browser, the card is gone after:", wait("the card to go", lambda: not there(".overlay-interrupt", timer=True) and round(time.time()), 15) and "a moment")
        check("back in the browser the card goes", not there(".overlay-interrupt", timer=True))
        click(f'.session-rule-chips [data-rule-index="{index}"]')
    if there('[data-action="dismiss-distraction"]', timer=True):
        click('[data-action="dismiss-distraction"]', timer=True)
    # Marked from the timer: example.com becomes a distraction for good.
    go("example.com")
    time.sleep(2)
    if not there('[data-action="mark-distracting"]', timer=True):
        click('[data-action="toggle-overlay-more"]', timer=True)
        time.sleep(0.4)
    click('[data-action="mark-distracting"]', timer=True, times=2)
    time.sleep(1)
    check("Add to distractions adds it once", len([rule for rule in call("get_rules") if rule["value"] == "example.com"]) == 1, call("get_rules")[-3:])
    nudged = current()["metrics"]["nudges"]
    end = end_from("timer")
    docs = report_of("Read the docs", end - at)
    marked = [event for event in call("get_session_report", id=docs)["events"] if event["kind"] == "marked_distracting"]
    check("the report says once that example.com was added", len(marked) == 1, marked)
    begin("Edge closed under the card")
    go("reddit.com")
    check("a card", card(50))
    u.PostMessageW(browser, 0x10, 0, 0)
    time.sleep(3)
    picture("browser-closed-under-card")
    log("the browser closed under its card:", text(timer=True).replace("\n", " / ")[:200], "| in front:", front())
    if there('[data-action="dismiss-distraction"]', timer=True):
        click('[data-action="dismiss-distraction"]', timer=True)
        check("the card still answers", card_gone())
    end_from("main")
    report_of("Edge closed under the card")


# --- webcam and "Run on GPU" on, and no usable graphics card ----------------------------------
LISTEN = """if (!window.__frames) { window.__frames = []; await inv('plugin:event|listen', { event: 'webcam-frame', target: { kind: 'Any' },
 handler: window.__TAURI_INTERNALS__.transformCallback((e) => window.__frames.push([Date.now() / 1000, e.payload.error ?? null, e.payload.detected !== false])) }); }
 window.__frames.length = 0; return true"""
SAYS = """const t = (s) => { const e = document.querySelector(s); return e && !e.hidden && e.getClientRects().length ? e.textContent.replace(/\\s+/g, ' ').trim() : ''; };
 const s = await inv('get_session_snapshot');
 return { toast: t('.feedback-toast'), notice: t('.notice-access'), title: t('#webcam-title'), copy: t('#webcam-copy'), waiting: t('#webcam-waiting'), error: t('#webcam-live-error'),
  note: t('#webcam-gpu-note'), readings: t('.webcam-metrics'), gpu: document.querySelector('#webcam-gpu')?.checked ?? null, cameras: t('#webcam-camera'), live: s.current?.camera?.live ?? null }"""


def watch(name, seconds, shots=(4, 12, 36)):
    """What runs and what both windows say, second by second. Answers when detection first ran."""
    import psutil, threading
    log("---- watching:", name, seconds, "s")
    js(LISTEN)
    began, over, workers, shots = time.time(), threading.Event(), {}, list(shots)

    def processes():
        while not over.is_set():
            seen_now = set()
            for process in psutil.process_iter(["pid", "name", "cmdline", "create_time"]):
                if process.info["name"] == "supervisor-webcam-worker.exe" and process.info["cmdline"]:
                    words, pid = process.info["cmdline"], process.info["pid"]
                    seen_now.add(pid)
                    workers.setdefault(pid, [round(process.info["create_time"] - began, 1), None, words[words.index("--device") + 1], "preview" if "--preview" in words else "session"])
            for pid, row in workers.items():
                if pid not in seen_now and row[1] is None:
                    row[1] = round(time.time() - began, 1)
            time.sleep(0.15)
    thread = threading.Thread(target=processes)
    thread.start()
    last = {}
    try:
        while time.time() - began < seconds:
            try:
                says = js(SAYS, timeout=6)
                says["timer"] = "No camera" if "no camera" in text(timer=True).lower() else ""
            except (RuntimeError, TimeoutError) as error:
                says = {"no answer": str(error)[:200]}
            changed = {k: v for k, v in says.items() if last.get(k, "") != v}
            if changed:
                log(f"  {time.time() - began:5.1f} s:", json.dumps(changed, ensure_ascii=False))
                last = {**last, **says}
            if shots and time.time() - began > shots[0]:
                picture(f"{name}-{shots.pop(0)}s".replace(" ", "-"))
            time.sleep(0.25)
    finally:
        over.set()
        thread.join()
    picture(f"{name}-end".replace(" ", "-"))
    frames = js("return window.__frames") or []
    good = [f[0] - began for f in frames if f[2] and not f[1]]
    errors = {}
    for at, error, _ in frames:
        if error:
            errors.setdefault(error, []).append(round(at - began, 1))
    log("  workers [started, ended, device, for]:", list(workers.values()))
    log("  errors sent to the page:", json.dumps(errors, ensure_ascii=False))
    log(f"  detections: {len(good)}, the first after", round(good[0], 1) if good else None, "s, the last after", round(good[-1], 1) if good else None, "s")
    check(f"the camera check runs: {name}", good and good[-1] > seconds - 6)
    return list(workers.values())


def webcam_page():
    tab("settings")
    click('[data-action="open-webcam-settings"]')


def gpu_refusals():
    """Starts on the graphics card that failed so far: each leaves its error in log.txt. The worker itself can be gone within a tenth of a second."""
    told = (DATA / "log.txt").read_text(encoding="utf-8", errors="replace") if (DATA / "log.txt").exists() else ""
    return sum(("DmlExecutionProvider" in line or "DmlGraphFusionHelper" in line) and not line.startswith("Camera tracking") for line in told.splitlines())


def gpu_off_and_on(name):
    for want in (False, True):
        before, at = gpu_refusals(), time.time()
        click(".toggle-field:has(#webcam-gpu)")
        tried = want and wait("a new try on the graphics card", lambda: gpu_refusals() > before and round(time.time() - at, 1), 8)
        check(f"Run on GPU {'on' if want else 'off'} by hand", wait("the setting", lambda: now()["settings"]["webcam_gpu"] == want, 4))
        rows = watch(f"{name}, GPU {'on again' if want else 'off'}", 45 if want else 12)
        if want:
            check(f"{name}: switched on again, the graphics card is tried anew", tried or any(row[2] == "gpu" for row in rows), f"failed tries {before} -> {gpu_refusals()}, the first new one {tried} s after the press; {rows}")


def stays(name, rows):
    check(f"it stays on the processor: {name}", rows and all(row[2] == "cpu" for row in rows), rows)


@step
def session_first():
    call("update_settings", update={"webcam_enabled": True, "webcam_gpu": True})
    begin("First session")
    watch("first session", 100, (4, 12, 36, 70))
    end_from("main")
    report_of("First session")
    begin("Second session")
    stays("second session", watch("second session", 45))
    end_from("main")
    report_of("Second session")
    webcam_page()
    stays("the webcam page after a session", watch("page after a session", 25))
    gpu_off_and_on("page")


@step
def page_first():
    webcam_page()
    watch("webcam page first", 100, (1, 4, 12, 36, 70))
    begin("After the page")
    stays("a session after the page", watch("session after the page", 45))
    webcam_page()
    gpu_off_and_on("page during a session")
    tab("session")
    stays("back in the session", watch("back in the session", 15))
    end_from("main")
    report_of("After the page")


def gpu(worker, refuse=""):
    shutil.rmtree(FOLDER / "webcam")
    shutil.copytree(BUILT.parent / "workers" / worker, FOLDER / "webcam")
    os.environ["TEST_REFUSE"] = refuse
    log("graphics:", shell("Get-CimInstance Win32_VideoController | % { $_.Name }"), "| the worker of:", worker, "| refused:", refuse or "nothing")
    open_app()
    skip_first_run()
    session_first()
    quit_app("session first", expect=(".*",))
    open_app()
    page_first()
    quit_app("page first", expect=(".*",))


def job_ownmain(): gpu("main")
def job_ownbranch(): gpu("branch")
def job_failmain(): gpu("main", "detector")
def job_failbranch(): gpu("branch", "detector")
def job_checkmain(): gpu("main", "check")
def job_checkbranch(): gpu("branch", "check")


# --- three repairs the release note names, main against 1.0 -----------------------------------
BROWSERS = {"edge": (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", "Edge"),
            "chrome": (r"C:\Program Files\Google\Chrome\Application\chrome.exe", "Chrome"),
            "firefox": (r"C:\Program Files\Mozilla Firefox\firefox.exe", "Firefox")}


def browser_at(name, *addresses):
    exe, word = BROWSERS[name]
    folder = OUT.parent / f"{name}-profile"
    if name == "firefox":
        folder.mkdir()
        (folder / "user.js").write_text('user_pref("browser.aboutwelcome.enabled", false);\nuser_pref("datareporting.policy.dataSubmissionPolicyBypassNotification", true);\n'
                                        'user_pref("browser.shell.checkDefaultBrowser", false);\nuser_pref("termsofuse.bypassNotification", true);\n')
        subprocess.Popen([exe, "-no-remote", "-profile", str(folder), *addresses])
    else:
        subprocess.Popen([exe, f"--user-data-dir={folder}", "--no-first-run", "--no-default-browser-check", "--disable-sync", *addresses])
    hwnd = wait(word, lambda: next((h for h in windows() if u.IsWindowVisible(h) and program(owner(h)).lower() == exe.lower() and word in title(h)), None), 60)
    time.sleep(8)
    u.SetWindowPos(hwnd, None, 40, 40, 1100, 820, 4)
    return hwnd


def place_now():
    """What the app says is in front, and whether it counts against the session."""
    session = current() or {}
    focus = session.get("focus") or {}
    activity = focus.get("activity") or {}
    return [activity.get("label") or activity.get("key"), bool(focus.get("distracting")), session.get("metrics", {}).get("nudges")]


def card_up():
    return there(".interrupt-alert h2", timer=True) and text(".interrupt-alert", timer=True).replace("\n", " / ")


def close_card():
    click('[data-action="dismiss-distraction"]', timer=True)
    card_gone()


def begin_normal(goal):
    call("update_settings", update={"default_strictness": "normal"})
    return begin(goal)


@step
def round_about(goal, browser, tabs, seconds, each=10):
    """From one distraction to the next with Ctrl and a number, never back to work."""
    bring(browser)
    key("ctrl", "1")
    begin_normal(goal)
    bring(browser)
    time.sleep(4)
    began, turn, cards, last = time.time(), 0, [], None
    while time.time() - began < seconds:
        bring(browser)
        key("ctrl", str(tabs[turn % len(tabs)]))
        turn += 1
        until = began + turn * each
        while time.time() < until:
            words = card_up()
            if words:
                cards.append(round(time.time() - began, 1))
                picture(f"{goal}-card")
                log(f"  {cards[-1]} s: a reminder:", words[:150])
                close_card()
                bring(browser)
            now_at = place_now()
            if now_at != last:
                log(f"  {time.time() - began:.1f} s in front, a distraction, reminders:", now_at)
                last = now_at
            time.sleep(0.5)
    log(goal, "| every", each, "s another of", len(tabs), "| reminders after", cards, "s of", seconds)
    check(f"a reminder came while going round: {goal}", cards, cards)
    end_from("main")
    time.sleep(1)


def around(version):
    browser = browser_at("edge", "https://example.com", "https://www.youtube.com", "https://www.reddit.com", "https://x.com")
    open_app()
    skip_first_run()
    picture("tabs")
    round_about("three of them", browser, [2, 3, 4], 200)
    round_about("two of them", browser, [2, 3], 130)
    quit_app("round about", expect=(".*",))


def site(browser, address):
    bring(browser)
    key("esc")
    key("ctrl", "l")
    type_text(address)
    key("enter")
    time.sleep(5)
    left, top, right, bottom = rect(browser)
    click_at(left + 14, bottom - 60)


@step
def words_left(browser, address, named, draft, seconds, distraction):
    """The address bar holds words nobody entered, and the cursor stays in it."""
    what = f"{draft!r} left over {address}"
    site(browser, address)
    before = wait(f"{named} in front", lambda: (lambda p: p[0] and named in str(p[0]).lower() and p)(place_now()), 12) or place_now()
    log("the site opened:", title(browser), "| the app says:", before)
    bring(browser)
    key("ctrl", "l")
    key("del") if not draft else type_text(draft)
    began, said, came = time.time(), [], None
    while time.time() - began < seconds:
        spot = place_now()
        if not said or said[-1][1:] != spot[:2]:
            said.append([round(time.time() - began, 1), *spot[:2]])
        if card_up():
            came = round(time.time() - began, 1)
            picture("card over " + address)
            break
        time.sleep(0.4)
    picture("draft over " + address)
    log(what, "| [s, in front, a distraction]:", said, "| a reminder after", came, "| the window:", title(browser))
    check(f"it stays {named}: {what}", all(named in str(row[1]).lower() and row[2] == distraction for row in said), said)
    if distraction and seconds > 40:
        check(f"and its reminder comes: {what}", came, came)
    if came:
        close_card()


def words_in_bar(name):
    if not pathlib.Path(BROWSERS[name][0]).exists():
        return log(name, "is not on this machine")
    browser = browser_at(name, "https://example.com")
    open_app()
    skip_first_run()
    add_app("example.org")
    strict()
    begin("words in the bar")
    words_left(browser, "example.org", "example.org", "holiday ideas for june", 70, True)
    words_left(browser, "x.com", "x", "holiday ideas for june", 70, True)
    words_left(browser, "www.youtube.com", "youtube", "holiday ideas", 70, True)
    words_left(browser, "example.org", "example.org", "", 30, True)
    words_left(browser, "example.com", "example.com", "x", 30, False)
    bring(browser)
    key("esc")
    end_from("main")
    time.sleep(1)
    quit_app("words in the bar", expect=(".*",))


def sounds():
    """Every audio file the test app has for its voices."""
    found = {}
    for root in (LOCAL / IDENTIFIER, ROAMING / IDENTIFIER):
        for file in (root / "voice").rglob("*.wav"):
            found[str(file.relative_to(root)).replace("\\", "/")] = file
    return found


def what_went(what, before, wanted):
    now_there = sounds()
    gone = sorted(set(before) - set(now_there))
    log(what, "| audio files before:", len(before), "after:", len(now_there), "| gone:", gone, "| new:", sorted(set(now_there) - set(before)))
    check(f"{what}: its audio is gone in every voice, and nothing else", gone == sorted(wanted), {"gone": gone, "should be": sorted(wanted)})
    return now_there


def own_line(words):
    click('[data-action="add-line"]')
    wait("the editor", lambda: there("#phrase-editor-text"), 4)
    type_text(words)
    click('[data-action="save-line"]')
    time.sleep(1)
    line = next((line for line in call("get_phrase_library")["custom_phrases"] if line["text"] == words), None)
    check(f"the line is added: {words}", line, line)
    return line["id"]


def delete_line(ident):
    click(f'[data-action="open-phrase-editor"][data-phrase-id="{ident}"]')
    wait("the editor", lambda: there("#phrase-editor-text"), 4)
    click('[data-action="delete-phrase"]')
    time.sleep(0.6)
    picture("delete-line-asks")
    if there('[data-action="delete-phrase"]'):
        click('[data-action="delete-phrase"]', last=True)
    time.sleep(1.5)
    check("the line is gone from the page", not there(f'[data-phrase-id="{ident}"]'), text(".feedback-toast"))


@step
def deleted_audio():
    """The voice engine is not here: after the lines are made by hand, files named as it names them are put beside the app's own."""
    voice_page()
    mine, near = own_line("Tea first, then the page."), own_line("Tea first, then the page. Again.")
    click('[data-action="new-tone"]')
    wait("the popup", lambda: there("#new-tone-input"), 4)
    type_text("Coach")
    click("#new-tone-from")
    key("end")
    key("enter")
    click('#new-tone button[type="submit"]')
    time.sleep(1)
    picture("new-personality")
    coach = [own_line("Up and at it."), own_line("One more push.")]
    log("the library:", call("get_phrase_library")["custom_phrases"])
    quit_app("lines made", expect=(".*",))
    clips = sorted({file.parent for name, file in sounds().items() if "/clips/" in name})
    log("voices with audio:", [str(folder) for folder in clips])
    sample = next(iter(sorted(clips[0].glob("*.wav"))))
    recorded = clips[0].parents[1] / "nan"
    (recorded / "clips").mkdir(parents=True)
    shutil.copy(sample, recorded / "reference.wav")
    clips.append(recorded / "clips")
    for folder in clips:
        for ident in [mine, near, *coach]:
            shutil.copy(sample, folder / f"01_{ident}.wav")
    open_app()
    voice_page()
    picture("lines-with-audio")
    at = {name: name for name in sounds()}
    files = lambda ident: [name for name in at if name.endswith(f"/01_{ident}.wav")]
    log("put there for the line:", files(mine))
    check("the app sees the audio: lines of Coach can be played", js("return [...document.querySelectorAll('[data-action=\"play-clip\"]')].filter((b) => /up_and_at_it/.test(b.dataset.clipPath)).length"))
    tone = next(line["tone"] for line in call("get_phrase_library")["custom_phrases"] if line["id"] == mine)
    click(f'[data-action="use-tone"][data-tone="{tone}"]')
    time.sleep(1)
    picture("first-personality")
    before = sounds()
    delete_line(mine)
    before = what_went("a line deleted", before, files(mine))
    click('[data-action="use-tone"][data-tone="Coach" i]')
    time.sleep(1)
    click('[data-action="toggle-tone-menu"]')
    click('[data-action="arm-delete-tone"]')
    time.sleep(0.5)
    picture("delete-personality-asks")
    click('[data-action="delete-tone"]')
    time.sleep(1.5)
    check("the personality is gone from the page", not there('[data-action="use-tone"][data-tone="Coach" i]'), text(".feedback-toast"))
    picture("personality-deleted")
    before = what_went("a personality deleted", before, files(coach[0]) + files(coach[1]))
    quit_app("audio deleted", expect=(".*",))
    open_app()
    voice_page()
    what_went("after a restart", before, [])


def audio():
    open_app()
    skip_first_run()
    deleted_audio()
    quit_app("audio", expect=(".*",))


def job_aroundnew(): around("new")
def job_aroundfast():
    browser = browser_at("edge", "https://example.com", "https://www.youtube.com", "https://www.reddit.com", "https://x.com")
    open_app()
    skip_first_run()
    for each in (4, 3, 5):
        round_about(f"another every {each} s", browser, [2, 3, 4], 90, each)
    quit_app("round about", expect=(".*",))
def job_aroundold(): around("old")
def job_edgenew(): words_in_bar("edge")
def job_edgeold(): words_in_bar("edge")
def job_chromenew(): words_in_bar("chrome")
def job_chromeold(): words_in_bar("chrome")
def job_firefoxnew(): words_in_bar("firefox")
def job_firefoxold(): words_in_bar("firefox")
def job_audionew(): audio()
def job_audioold(): audio()


# --- once of 18 a second session did not begin: what the page heard of the hand ---------------
TRACE = """if (!window.__trace) { window.__trace = []; const now = () => Math.round(performance.now());
 const say = (...a) => window.__trace.push([now(), ...a]);
 const who = (e) => e?.dataset?.action || e?.id || e?.className || e?.tagName || String(e);
 for (const kind of ['pointerdown', 'click', 'keydown', 'focusin', 'blur', 'focus']) addEventListener(kind, (e) => say(kind, e.key ?? '', who(e.target)), true);
 let card = false, start = false;
 new MutationObserver(() => { const c = !!document.querySelector('.session-over-card'), s = !!document.querySelector('#preflight-goal');
  if (c !== card) say(c ? 'CARD UP' : 'CARD GONE'); if (s !== start) say(s ? 'START SCREEN UP' : 'START SCREEN GONE'); card = c; start = s; }).observe(document.body, { childList: true, subtree: true });
 const play = HTMLMediaElement.prototype.play; HTMLMediaElement.prototype.play = function () { say('play asked'); const p = play.call(this); p.then(() => say('play began'), (e) => say('play failed ' + e.name)); return p; }; }
 window.__trace.length = 0; return true"""


@step
def again(rounds):
    missed, late = 0, 0
    for turn in range(rounds):
        js(TRACE)
        goal = f"Round {turn + 1} of them"
        at = begin(goal)
        began = (current() or {}).get("goal") == goal
        time.sleep(1)
        story = js("return window.__trace")
        if not began:
            missed += 1
            picture(f"missed-{turn + 1}")
            log("the page heard:", json.dumps(story))
            log("the page says:", text("body")[:600].replace("\n", " / "))
            key("esc")
            continue
        time.sleep(4)
        js(TRACE)
        end_from("main")
        time.sleep(random.choice([0.3, 0.8, 1.5]))
        first = there('[data-action="close-session-over"]')
        if not first:
            late += 1
            log("no Session done card yet when the next was asked for:", json.dumps(js("return window.__trace"))[-900:])
    log("rounds", rounds, "| did not begin:", missed, "| the card was not up yet:", late)
    check("every session began", not missed, missed)


def job_again():
    shutil.rmtree(FOLDER / "webcam")
    shutil.copytree(BUILT.parent / "workers" / "branch", FOLDER / "webcam")
    open_app()
    skip_first_run()
    call("update_settings", update={"webcam_enabled": True})
    again(30)
    quit_app("again", expect=(".*",))


job_againb = job_againc = job_againd = job_again


@step
def sound_comes_late(seconds):
    """Headphones that take a while to wake: play() answers that much later. The next session is started meanwhile."""
    for turn, next_goal in enumerate(["write", "write the report"]):
        js(TRACE)
        begin(f"Before {seconds} {turn}")
        time.sleep(3)
        js("window.__late = %d; if (!window.__slow) { window.__slow = true; const play = HTMLMediaElement.prototype.play;"
           "HTMLMediaElement.prototype.play = function () { return new Promise((d) => setTimeout(d, window.__late)).then(() => play.call(this)); }; } return true" % (seconds * 1000))
        js(TRACE)
        end_from("main")
        time.sleep(0.3)
        click('[data-tab="session"]')
        click('[data-action="open-preflight"]')
        wait("the goal box", lambda: there("#preflight-goal"), 5)
        key("ctrl", "a")
        for letter in next_goal:  # as fast as a person types
            type_text(letter)
        time.sleep(0.3)
        picture(f"typed-{seconds}s-{turn}")
        typed = js("return document.querySelector('#preflight-goal')?.value ?? null")
        over = there('[data-action="close-session-over"]')
        spot = place('[data-action="confirm-start-session"]')
        if spot:
            click_at(spot[0], spot[1])
        time.sleep(2)
        picture(f"started-{seconds}s-{turn}")
        session = current()
        js("window.__late = 0; return true")
        log(f"sound {seconds} s late, typed {next_goal!r}: in the box {typed!r}, the Session done card over it: {over}, session: {session and session['goal']!r}, tab:", text(".tabs .is-active, .tabs [aria-selected=true]"))
        log("  the page heard:", json.dumps(js("return window.__trace.filter((row) => row[1] !== 'focus' && row[1] !== 'blur')"))[:2500])
        check(f"the next session begins as typed: sound {seconds} s late, {next_goal!r}", session and session["goal"] == next_goal, session and session["goal"])
        time.sleep(seconds + 1)
        picture(f"later-{seconds}s-{turn}")
        check(f"and no Session done card lies over it: sound {seconds} s late, {next_goal!r}", not there('[data-action="close-session-over"]'))
        if there('[data-action="close-session-over"]'):
            click('[data-action="close-session-over"]')
        for _ in range(3):
            if there("#preflight-goal"):
                key("esc")
                time.sleep(0.5)
        if current():
            end_from("main")
            time.sleep(1.5)
        if there('[data-action="close-session-over"]'):
            click('[data-action="close-session-over"]')
            time.sleep(1)


@step
def card_for_who_waits(seconds, times):
    """Nothing pressed after End session, pressed once or twice: the card comes, late or not."""
    begin(f"Waits {seconds} {times}")
    time.sleep(3)
    js(f"window.__late = {seconds * 1000}; return true")
    end_from("main", times=times)
    came = wait("the card", lambda: there('[data-action="close-session-over"]'), seconds + 4)
    picture(f"waited-{seconds}s-{times}")
    check(f"the Session done card comes for who waits: sound {seconds} s late, End session pressed {times}x", came)
    js("window.__late = 0; return true")
    if came:
        click('[data-action="close-session-over"]')
        time.sleep(1)


# --- a graphics card whose start hangs --------------------------------------------------------
def hangs(rows):
    """Each worker: from, to, where."""
    return [[row[0], row[1], row[2], row[3]] for row in rows]


def over_to_processor(name, rows):
    cpu = [row for row in rows if row[2] == "cpu"]
    check(f"after one hanging start it goes over to the processor: {name}", cpu and sum(row[2] == "gpu" for row in rows) <= 1, hangs(rows))


def hang_app():
    shutil.rmtree(FOLDER / "webcam")
    shutil.copytree(BUILT.parent / "workers" / "branch", FOLDER / "webcam")
    os.environ["TEST_REFUSE"] = "hang"
    open_app()
    skip_first_run()
    call("update_settings", update={"webcam_enabled": True, "webcam_gpu": True})


def job_hangsession():
    hang_app()
    begin("The card hangs")
    over_to_processor("in a session", watch("session", 160, (20, 40, 63, 75, 130)))
    end_from("main")
    report_of("The card hangs")
    begin("Second session")
    stays("the next session", watch("the next session", 30))
    webcam_page()
    for want in (False, True):
        click(".toggle-field:has(#webcam-gpu)")
        rows = watch(f"in a session, GPU {'on again' if want else 'off'}", 100 if want else 12, (10, 58, 66, 90))
        if want:
            check("switched on again, the graphics card is tried anew, in a session", any(row[2] == "gpu" for row in rows), hangs(rows))
            over_to_processor("switched on again in a session", rows)
    tab("session")
    stays("back in the session", watch("back in the session", 15))
    end_from("main")
    quit_app("the card hangs, session", expect=(".*",))


def job_hangpage():
    hang_app()
    quit_app("so that the page knows the settings", expect=(".*",))
    open_app()
    webcam_page()
    over_to_processor("on the webcam page, no session", watch("webcam page", 160, (10, 30, 58, 63, 75, 130)))
    for want in (False, True):
        click(".toggle-field:has(#webcam-gpu)")
        rows = watch(f"page, GPU {'on again' if want else 'off'}", 100 if want else 12, (10, 66, 90))
        if want:
            check("switched on again, the graphics card is tried anew, on the page", any(row[2] == "gpu" for row in rows), hangs(rows))
            over_to_processor("switched on again on the page", rows)
    tab("session")
    begin("After the page")
    stays("a session after the page", watch("a session after the page", 30))
    end_from("main")
    quit_app("the card hangs, page", expect=(".*",))


# --- down to a suggestion under the address bar, and staying there ----------------------------
def bar_says(hwnd, name):
    """What the app's own question to the bar would hear, and what has the keyboard."""
    import comtypes.client
    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient as U
    it = comtypes.client.CreateObject(U.CUIAutomation8, interface=U.IUIAutomation2)
    it.ConnectionTimeout = it.TransactionTimeout = 1000
    which = it.CreatePropertyCondition(U.UIA_AutomationIdPropertyId, "urlbar-input") if name == "firefox" else it.CreatePropertyCondition(U.UIA_ClassNamePropertyId, "OmniboxViewViews")
    try:
        bar = it.ElementFromHandle(hwnd).FindFirst(U.TreeScope_Descendants, which)
        value = bar.GetCurrentPattern(U.UIA_ValuePatternId).QueryInterface(U.IUIAutomationValuePattern).CurrentValue
        focused = it.GetFocusedElement()
        return {"bar": value, "bar has the keyboard": bool(bar.CurrentHasKeyboardFocus), "the keyboard is on": [focused.CurrentControlType, focused.CurrentAutomationId, focused.CurrentName[:80]]}
    except Exception as error:
        return {"error": repr(error)[:150]}


@step
def down_to(browser, name, typed, wanted, most=10):
    """example.com is open. A few letters, then down with the arrow until the bar holds `wanted`, and stay there."""
    site(browser, "example.com")
    check(f"example.com is in front before {typed!r}", wait("example.com", lambda: "example.com" in str(place_now()[0]), 10), place_now())
    bring(browser)
    key("ctrl", "l")
    time.sleep(0.5)
    type_text(typed)
    time.sleep(3)
    log("  typed:", bar_says(browser, name), "| the app says:", place_now())
    seen_names, held = [], False
    for press in range(most):
        key("down")
        time.sleep(1.5)
        says_now, names = bar_says(browser, name), place_now()
        seen_names.append([says_now.get("bar"), names[0]])
        log(f"  down {press + 1}:", json.dumps(says_now, ensure_ascii=False), "| the app says:", names)
        if wanted in str(says_now.get("bar")).lower():
            held = True
            break
    picture(f"{name}-{typed}-on-the-suggestion")
    check(f"{name}: a suggestion for {wanted} was reached with the arrow keys", held, seen_names)
    reminded, until = None, time.time() + 35
    began = time.time()
    while time.time() < until:
        seen_names.append([None, place_now()[0]])
        if card_up():
            reminded = round(time.time() - began, 1)
            picture(f"{name}-{typed}-reminder")
            break
        time.sleep(1)
    log(f"  stayed on it: the app named", sorted({str(row[1]) for row in seen_names}), "| a reminder after", reminded, "|", bar_says(browser, name), "| window:", title(browser))
    check(f"{name}: example.com stays in front while {wanted} is only a suggestion", all("example.com" in str(row[1]) for row in seen_names), seen_names[:14])
    check(f"{name}: and no reminder comes for the suggestion", reminded is None, reminded)
    if reminded:
        close_card()
    bring(browser)
    key("esc")
    key("esc")


def chain(hwnd, name):
    """What has the keyboard, and everything it lies in, up to the window; how the bar says that its list is open; the time it takes to ask."""
    import comtypes.client
    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient as U
    it = comtypes.client.CreateObject(U.CUIAutomation8, interface=U.IUIAutomation2)
    it.ConnectionTimeout = it.TransactionTimeout = 1000
    which = it.CreatePropertyCondition(U.UIA_AutomationIdPropertyId, "urlbar-input") if name == "firefox" else it.CreatePropertyCondition(U.UIA_ClassNamePropertyId, "OmniboxViewViews")
    try:
        bar = it.ElementFromHandle(hwnd).FindFirst(U.TreeScope_Descendants, which)
        for label, prop in (("expanded", U.UIA_ExpandCollapseExpandCollapseStatePropertyId), ("controls", U.UIA_ControllerForPropertyId), ("aria", U.UIA_AriaPropertiesPropertyId)):
            try:
                value = bar.GetCurrentPropertyValue(prop)
                log("   the bar,", label + ":", repr(value)[:200])
            except Exception as error:
                log("   the bar,", label + ":", repr(error)[:100])
        spent = []
        for _ in range(5):
            at = time.perf_counter()
            one = it.GetFocusedElement()
            one.CurrentControlType
            spent.append(round(1000 * (time.perf_counter() - at), 1))
        log("   asking what has the keyboard:", spent, "ms")
        for depth in range(20):
            log("   ", "  " * depth, [one.CurrentControlType, one.CurrentClassName, one.CurrentAutomationId, (one.CurrentName or "")[:50], one.CurrentFrameworkId, one.CurrentProcessId, one.CurrentNativeWindowHandle])
            one = it.ControlViewWalker.GetParentElement(one)
            if not one:
                break
    except Exception as error:
        log("   stopped:", repr(error)[:200])


@step
def probe(name):
    serve()
    browser = browser_at(name, "https://example.com")
    site(browser, "www.youtube.com")
    time.sleep(3)
    site(browser, "example.com")
    log("-- in the page"); chain(browser, name)
    key("ctrl", "l"); time.sleep(1)
    log("-- in the bar"); chain(browser, name)
    type_text("youtub"); time.sleep(3)
    log("-- typing"); chain(browser, name)
    key("down"); time.sleep(1.5)
    log("-- on the first suggestion"); chain(browser, name)
    for _ in range(9):
        if "youtube.com" in str(bar_says(browser, name).get("bar")):
            break
        key("down"); time.sleep(1)
    log("-- on the youtube suggestion"); chain(browser, name)
    picture(f"probe-{name}")
    key("tab"); time.sleep(1)
    log("-- one tab further", bar_says(browser, name)); chain(browser, name)
    key("esc"); key("esc")
    site(browser, "localhost:8123/heavy.html"); time.sleep(10)
    log("-- a heavy page", bar_says(browser, name)); chain(browser, name)
    key("tab"); key("tab"); key("tab"); key("down"); time.sleep(1)
    log("-- the page's own list", bar_says(browser, name)); chain(browser, name)
    picture(f"probe-{name}-list")


def job_probefirefox(): probe("firefox")
def job_probeedge(): probe("edge")
def job_probechrome(): probe("chrome")


def suggestions(name):
    browser = browser_at(name, "https://example.com")
    for address in ("www.youtube.com", "www.reddit.com"):  # so that History can suggest them
        site(browser, address)
        time.sleep(3)
    open_app()
    skip_first_run()
    strict()
    begin("suggestions")
    down_to(browser, name, "youtub", "youtube.com")
    down_to(browser, name, "reddi", "reddit.com")
    end_from("main")
    time.sleep(1)
    quit_app("suggestions", expect=(".*",))


def bar_time(hwnd, name):
    """One look at a bar already found, by the app's own calls: as before, and with the question whether its list is open."""
    import comtypes.client
    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient as U
    it = comtypes.client.CreateObject(U.CUIAutomation8, interface=U.IUIAutomation2)
    it.ConnectionTimeout = it.TransactionTimeout = 300
    which = it.CreatePropertyCondition(U.UIA_AutomationIdPropertyId, "urlbar-input") if name == "firefox" else it.CreatePropertyCondition(U.UIA_ClassNamePropertyId, "OmniboxViewViews")
    bar = it.ElementFromHandle(hwnd).FindFirst(U.TreeScope_Descendants, which)
    for way in ("before", "after", "before", "after"):
        spent = []
        for _ in range(20):
            at = time.perf_counter()
            bar.GetCurrentPattern(U.UIA_ValuePatternId).QueryInterface(U.IUIAutomationValuePattern).CurrentValue
            bar.CurrentHasKeyboardFocus
            if way == "after":
                try:
                    state = bar.GetCurrentPattern(U.UIA_ExpandCollapsePatternId).QueryInterface(U.IUIAutomationExpandCollapsePattern).CurrentExpandCollapseState
                except Exception as error:
                    state = repr(error)[:60]
            spent.append(1000 * (time.perf_counter() - at))
        spent.sort()
        log(f"  reading the bar, {way}: middle {spent[10]:.1f} ms, longest {spent[-1]:.1f} ms", f"| its list: {state}" if way == "after" else "")


@step
def leaves(browser, name, how, act, wanted):
    """On a suggestion for youtube.com over example.com; then the person goes on. How soon is the real address named?"""
    bring(browser)
    key("esc"); key("esc")
    key("ctrl", "1")
    time.sleep(1)
    key("ctrl", "l")
    key("ctrl", "a")  # an address left in the bar isn't always selected
    type_text("https://example.com/")
    key("del")
    key("enter")
    time.sleep(5)
    area = rect(browser)
    click_at(area[0] + 14, area[3] - 60)
    time.sleep(2)
    bring(browser)
    key("ctrl", "l")
    type_text("youtub")
    time.sleep(3)
    for _ in range(14):  # past what the browser fills in by itself, onto a line of the list
        state = bar_says(browser, name)
        if "youtube.com" in str(state.get("bar")) and (name == "chrome" or not state.get("bar has the keyboard")):
            break
        key("down")
        time.sleep(0.8)
    time.sleep(2)
    state = bar_says(browser, name)
    log(f"  before {how}:", json.dumps(state, ensure_ascii=False))
    check(f"{name}: the keyboard is on a line of the list before {how}", name == "chrome" or (not state.get("bar has the keyboard") and state.get("the keyboard is on", [0])[0] == 50007), state)
    on_it = [state.get("bar"), place_now()[0]]
    check(f"{name}: example.com while on the suggestion, before {how}", "youtube.com" in str(on_it[0]) and "example.com" in str(on_it[1]), on_it)
    began = time.time()
    act()
    named = wait(how, lambda: wanted in str(place_now()[0]).lower() and round(time.time() - began, 1), 12, every=0.1)
    time.sleep(2)
    after = [place_now()[0] for _ in range(4) if not time.sleep(0.7)]
    check(f"{name}: {how}: the app names {wanted}, and goes on naming it", named and all(wanted in str(one).lower() for one in after), [named, after, title(browser), bar_says(browser, name)])
    log(f"  {how}: {wanted} named after {named} s (the page has to load where one opens)")
    picture(f"{name}-{how}")
    if how == "Escape":
        began = time.time()
        key("ctrl", "2")
        named = wait("the tab after Escape", lambda: "reddit" in str(place_now()[0]).lower() and round(time.time() - began, 1), 6, every=0.1)
        check(f"{name}: after Escape the next tab counts at once", named, [named, place_now()])


def stick(name):
    browser = browser_at(name, "https://example.com", "https://www.reddit.com")
    site(browser, "www.youtube.com")
    time.sleep(3)
    open_app()
    skip_first_run()
    begin_normal("goes on")
    call("snooze_session")
    left, top, right, bottom = rect(browser)
    page = lambda: click_at(left + 14, bottom - 60)
    def leave_with_escape():
        key("esc"); key("esc")
        page()
    leaves(browser, name, "Enter", lambda: key("enter"), "youtube")
    leaves(browser, name, "Escape", leave_with_escape, "example.com")
    leaves(browser, name, "the other tab", lambda: key("ctrl", "2"), "reddit")
    def another_window():
        key("ctrl", "n")
        time.sleep(3)
        key("ctrl", "l")
        type_text("www.reddit.com")
        key("enter")
    leaves(browser, name, "another window", another_window, "reddit")
    key("alt", "f4")
    time.sleep(2)
    # The browser keeps the address in its bar after this click, and the app goes by the bar, before the repair too.
    leaves(browser, name, "a click into the page, the address left in the bar", page, "youtube")
    serve()
    site(browser, "localhost:8123/heavy.html")
    time.sleep(10)
    bar_time(browser, name)
    end_from("main")
    time.sleep(1)
    quit_app("goes on", expect=(".*",))


LISTS = """<!doctype html><title>Lists</title><body><p>Lists</p>
<select aria-label="pick one" style="font-size:24px"><option>first</option><option>reddit.com</option><option>youtube.com</option></select>"""


def part(hwnd, wanted):
    """The first button or drop-down list in this window whose name or id holds `wanted`: its place, and whether it says it is open.
    Asked for a while: Edge shows the inside of a page only once it has been asked, and Firefox has no place for it at first."""
    import comtypes.client
    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient as U
    it = comtypes.client.CreateObject(U.CUIAutomation8, interface=U.IUIAutomation2)
    it.ConnectionTimeout = it.TransactionTimeout = 3000
    until = time.time() + 15
    while time.time() < until:
        names = []
        for kind in (U.UIA_ComboBoxControlTypeId, U.UIA_ButtonControlTypeId, U.UIA_MenuItemControlTypeId):
            found = it.ElementFromHandle(hwnd).FindAll(U.TreeScope_Descendants, it.CreatePropertyCondition(U.UIA_ControlTypePropertyId, kind))
            for at in range(found.Length):
                one = found.GetElement(at)
                box = one.CurrentBoundingRectangle
                names.append([one.CurrentName, one.CurrentAutomationId])
                if wanted in f"{one.CurrentName} {one.CurrentAutomationId}".lower() and box.right > box.left:
                    return [(box.left + box.right) // 2, (box.top + box.bottom) // 2, one.GetCurrentPropertyValue(U.UIA_ExpandCollapseExpandCollapseStatePropertyId)]
        time.sleep(1)
    log("  no", repr(wanted), "among", names)


@step
def other_lists(browser, name):
    """The browser's own menu and a page's drop-down list, open while the address bar's list is closed: nothing changes."""
    (OUT.parent / "served" / "lists.html").write_text(LISTS, encoding="utf-8")
    site(browser, "localhost:8123/lists.html")
    time.sleep(3)
    bring(browser)
    before = place_now()[0]
    for what, wanted in (("the page's drop-down list", "pick one"), ("the browser's own menu", "settings and more" if name == "edge" else "panelui-menu-button")):
        spot = part(browser, wanted)
        check(f"{name}: {what} was found", spot, spot)
        click_at(*spot[:2])
        time.sleep(1.5)
        key("down")
        time.sleep(1)
        picture(f"{name}-{what}")
        now_open = [place_now()[0] for _ in range(4) if not time.sleep(0.7)]
        state, says_now = part(browser, wanted), bar_says(browser, name)
        log(f"  {what}:", state, says_now, now_open)
        on_a_line = says_now.get("the keyboard is on", [0])[0] in (50007, 50011) and owner(u.GetForegroundWindow()) == owner(browser)  # a list line or a menu item, in the browser
        check(f"{name}: {what} is really open", (state and state[2] == 1) or on_a_line, [state, says_now, on_a_line])
        check(f"{name}: {what} changes nothing", before and all(one == before for one in now_open), [before, now_open])
        key("esc")
        time.sleep(1)
    site(browser, "www.youtube.com")
    check(f"{name}: and the next site counts at once", wait("YouTube", lambda: "youtube" in str(place_now()[0]).lower(), 8), place_now())


def menus(name):
    serve()
    browser = browser_at(name, "https://example.com")
    open_app()
    skip_first_run()
    begin_normal("menus")
    call("snooze_session")
    other_lists(browser, name)
    end_from("main")
    time.sleep(1)
    quit_app("menus", expect=(".*",))


def job_menusfirefox(): menus("firefox")
def job_menusedge(): menus("edge")


def job_stickfirefox(): stick("firefox")
def job_stickedge(): stick("edge")
def job_stickchrome(): stick("chrome")


def job_suggestfirefox(): suggestions("firefox")
def job_suggestedge(): suggestions("edge")
def job_suggestchrome(): suggestions("chrome")


def job_brave():
    """Brave from its own download address: is its address read?"""
    import urllib.request
    setup = OUT.parent / "brave.exe"
    urllib.request.urlretrieve("https://laptop-updates.brave.com/latest/winx64", setup)
    clean = {k: v for k, v in os.environ.items() if k.lower() != "psmodulepath"}  # PowerShell 7's, in which 5.1 doesn't find the command
    said = subprocess.run(["powershell", "-NoProfile", "-Command", f"$s = Get-AuthenticodeSignature '{setup}'; $s.Status; $s.SignerCertificate.Subject"],
                          capture_output=True, text=True, env=clean)
    log("Brave's installer:", setup.stat().st_size, said.stdout.split("\n"), said.stderr[:300])
    if said.stdout.split()[:1] != ["Valid"] or "Brave Software" not in said.stdout:
        raise RuntimeError("not signed by Brave, or the signature couldn't be read")
    subprocess.Popen([str(setup), "/silent", "/install"])
    places = [pathlib.Path(r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"),
              pathlib.Path(os.environ["LOCALAPPDATA"]) / r"BraveSoftware\Brave-Browser\Application\brave.exe"]
    exe = wait("Brave installed", lambda: next((one for one in places if one.exists()), None), 240)
    if not exe:
        raise RuntimeError("Brave was not installed")
    time.sleep(10)
    subprocess.run(["taskkill", "/IM", "brave.exe", "/F"], capture_output=True)
    time.sleep(2)
    log("Brave", shell(f"(Get-Item '{exe}').VersionInfo.ProductVersion"))
    BROWSERS["brave"] = (str(exe), "Brave")
    browser = browser_at("brave", "https://example.com")
    picture("brave")
    open_app()
    skip_first_run()
    add_app("example.org")
    strict()
    begin("Brave")
    words_left(browser, "example.org", "example.org", "holiday ideas for june", 70, True)
    words_left(browser, "example.com", "example.com", "reddit.com", 30, False)
    tab("session")
    picture("the session page at the end")
    check("no notice that Brave can't be read", "can't read the address bar" not in (text(".notice-access") or ""), text(".notice-access"))
    end_from("main")
    time.sleep(1)
    quit_app("Brave", expect=(".*",))


CARD = '[data-action="close-session-over"]'


@step
def timer_end_twice(seconds, gap):
    """End session in the timer window, pressed twice, with the whole screen behind it the main window."""
    begin(f"Timer {seconds} {gap}")
    u.ShowWindow(window(MAIN), 3)
    time.sleep(3)
    js(TRACE)
    js(f"window.__late = {seconds * 1000}; return true")
    spot = click('[data-action="stop"]', timer=True, times=2, gap=gap)
    came = wait("the card", lambda: there(CARD), seconds + 4)
    time.sleep(1)
    picture(f"timer-{seconds}s-{gap}")
    log("  pressed at", spot, "| the main window heard:", json.dumps(js("return window.__trace.filter((row) => row[1] !== 'focus' && row[1] !== 'blur')"))[:900])
    check(f"End session in the timer pressed twice, {gap} s apart, sound {seconds} s late: it ended and the card is up", current() is None and came and there(CARD), came)
    js("window.__late = 0; return true")
    if there(CARD):
        click(CARD)
        time.sleep(1)
    u.ShowWindow(window(MAIN), 9)
    time.sleep(0.5)


@step
def beside_the_card(after, near, times):
    """A click beside the card closes it: soon after it came, where End session was pressed or elsewhere."""
    begin(f"Beside {after} {near} {times}")
    time.sleep(3)
    tab("session")
    x, y = click('[data-action="stop"]', times=times)
    pressed = time.time()
    came = wait("the card", lambda: there(CARD), 5, every=0.05)
    time.sleep(max(0, after - (time.time() - pressed)))
    left, top, right, bottom = rect(window(MAIN))
    if not near:
        x, y = left + 30, bottom - 30
    under = js("const r = document.querySelector('.session-over-card')?.getBoundingClientRect(); return r ? [r.left, r.top, r.right, r.bottom].map((v) => Math.round(v * devicePixelRatio)) : null")
    at = round(time.time() - pressed, 2)
    click_at(x, y)
    time.sleep(0.6)
    picture(f"beside-{after}-{near}-{times}")
    check(f"one click beside the card closes it: {at} s after End session, {'the same spot' if near else 'another spot'}", came and not there(CARD), [came, "card in the page", under, "pressed", [x - left, y - top]])
    if there(CARD):
        click(CARD)
    time.sleep(1)


def job_twicetimer():
    """The rest around a double click on End session: the timer window's End, and a click beside the card."""
    open_app()
    skip_first_run()
    sound_comes_late(1)
    for seconds, gap in ((0, 0.08), (0, 0.3), (2, 0.08), (0, 0.08)):
        timer_end_twice(seconds, gap)
    for after, near, times in ((0.3, False, 1), (0.7, True, 1), (0.7, False, 2), (1.0, True, 2), (0.25, True, 1)):
        beside_the_card(after, near, times)
    quit_app("twice, the rest", expect=(".*",))


def job_twice():
    """End session pressed once or twice, the sound in time or late; main against the repair."""
    open_app()
    skip_first_run()
    sound_comes_late(1)
    for turn in range(3):
        for seconds, times in ((0, 1), (0, 2), (2, 2)):
            card_for_who_waits(seconds, times)
    quit_app("twice", expect=(".*",))


def job_latesound():
    open_app()
    skip_first_run()
    for seconds in (1, 2, 4):
        sound_comes_late(seconds)
    for seconds, times in ((0, 1), (2, 1), (0, 2), (2, 2)):
        card_for_who_waits(seconds, times)
    quit_app("late sound", expect=(".*",))


def tree(hwnd, name):
    done = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(pathlib.Path(__file__).with_name("tree.ps1")), str(hwnd)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    (OUT / f"{name}.txt").write_text(done.stdout + done.stderr, encoding="utf-8")
    log(name, "| Edits:", done.stdout.split("---- every Edit")[-1][:1500])


def job_foxtree():
    """What Firefox of today shows of its address bar, before and after Supervisor is there."""
    log("Firefox", shell(f"(Get-Item '{BROWSERS['firefox'][0]}').VersionInfo.ProductVersion"))
    browser = browser_at("firefox", "https://example.com")
    picture("firefox")
    tree(browser, "tree-first")
    time.sleep(5)
    tree(browser, "tree-second")
    bring(browser)
    key("ctrl", "l")
    type_text("holiday")
    time.sleep(2)
    tree(browser, "tree-typed")


# --- Firefox: today's, the long-term one, and older ones --------------------------------------
def fetch_firefox(version):
    """Mozilla's own installer, into a folder of its own."""
    import urllib.request
    folder = OUT.parent / f"firefox-{version}"
    setup = OUT.parent / f"firefox-{version}.exe"
    address = ("https://download.mozilla.org/?product=firefox-esr-latest-ssl&os=win64&lang=en-US" if version == "esr" else
               f"https://archive.mozilla.org/pub/firefox/releases/{version}/win64/en-US/Firefox%20Setup%20{version}.exe")
    urllib.request.urlretrieve(address, setup)
    subprocess.run([str(setup), "/S", f"/InstallDirectoryPath={folder}", "/TaskbarShortcut=false", "/DesktopShortcut=false", "/StartMenuShortcut=false", "/MaintenanceService=false"], check=True, timeout=300)
    exe = folder / "firefox.exe"
    wait(f"Firefox {version}", exe.exists, 60)
    BROWSERS["firefox"] = (str(exe), "Firefox")
    log("Firefox", version, "is", shell(f"(Get-Item '{exe}').VersionInfo.ProductVersion"))
    return str(exe)


def look_time(hwnd, name, rounds=5):
    """The app's own two ways of looking, by the same calls: the first text box (main), the first text box or Firefox's bar."""
    import comtypes.client
    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient as U
    it = comtypes.client.CreateObject(U.CUIAutomation8, interface=U.IUIAutomation2)
    it.ConnectionTimeout = it.TransactionTimeout = 300
    edit = it.CreatePropertyCondition(U.UIA_ControlTypePropertyId, U.UIA_EditControlTypeId)
    ways = {"main": edit, "repair": it.CreateOrCondition(edit, it.CreatePropertyCondition(U.UIA_AutomationIdPropertyId, "urlbar-input"))}
    for way in list(ways) * 2:
        spent, got = [], None
        for _ in range(rounds):
            at = time.perf_counter()
            try:
                found = it.ElementFromHandle(hwnd).FindFirst(U.TreeScope_Descendants, ways[way])
                got = found and [found.CurrentControlType, found.CurrentAutomationId]
            except Exception as error:
                got = repr(error)[:90]
            spent.append(round(1000 * (time.perf_counter() - at)))
        log(f"  one look at {name}, {way}: {spent} ms ->", got)


HEAVY = """<title>Rows</title><body><p>Rows</p><input id="urlbar-input" value="youtube.com"><input id="box" value=""><select><option>reddit.com</option></select>
<div role="combobox" tabindex="0" aria-label="x.com">x.com</div><div id="rows"></div>
<script>rows.innerHTML = Array.from({ length: 15000 }, (_, i) => `<p>Row ${i} <a href="#${i}">link</a> <input value="${i}"></p>`).join('')</script>"""


LONG = """<title>Long</title><body><div id="rows"></div>
<script>rows.innerHTML = Array.from({ length: 15000 }, (_, i) => `<p>Row ${i} <a href="#${i}">link</a> and <b>more</b></p>`).join('')</script>"""


def serve():
    import functools, http.server, threading
    folder = OUT.parent / "served"
    folder.mkdir(exist_ok=True)
    (folder / "heavy.html").write_text(HEAVY, encoding="utf-8")
    (folder / "long.html").write_text(LONG, encoding="utf-8")
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *_): pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 8123), functools.partial(Quiet, directory=str(folder)))
    threading.Thread(target=server.serve_forever, daemon=True).start()


def says(what, named, seconds=8):
    """Whether the app names this site, and goes on naming it."""
    first = wait(what, lambda: named in str(place_now()[0]).lower(), seconds)
    held = []
    for _ in range(5):
        held.append(place_now()[0])
        time.sleep(1)
    check(f"the app names {named}: {what}", first and all(named in str(one).lower() for one in held), held)
    picture(what)


@step
def firefox_windows(browser):
    fox = BROWSERS["firefox"][0].lower()
    mine = lambda: [h for h in windows() if u.IsWindowVisible(h) and program(owner(h)).lower() == fox and "Firefox" in title(h)]
    site(browser, "x.com")
    bring(browser)
    key("f11")
    time.sleep(3)
    says("full screen with F11", "x")
    key("f11")
    time.sleep(2)
    before = set(mine())
    bring(browser)
    key("ctrl", "n")
    second = wait("a second window", lambda: next(iter(set(mine()) - before), None), 15)
    time.sleep(2)
    site(second, "example.com")
    says("the second window", "example.com")
    site(browser, "example.org")
    says("the first window again", "example.org")
    bring(second)
    says("and the second again", "example.com")
    before = set(mine())
    bring(second)
    key("ctrl", "shift", "p")
    private = wait("a private window", lambda: next(iter(set(mine()) - before), None), 15)
    time.sleep(3)
    site(private, "example.org")
    says("a private window", "example.org")
    for hwnd in (private, second):
        u.PostMessageW(hwnd, 0x10, 0, 0)
        time.sleep(1)


@step
def firefox_page(browser):
    look_time(browser, "a light page")
    site(browser, "localhost:8123/heavy.html")
    time.sleep(12)
    says("a page with boxes of its own", "local network", 20)
    bring(browser)
    left, top, right, bottom = rect(browser)
    click_at(left + 14, bottom - 60)
    key("tab")
    key("tab")
    type_text("reddit.com")
    time.sleep(1)
    says("typing into the page's own box", "local network")
    look_time(browser, "a page of 15000 rows with boxes")
    page_errors("firefox")


def firefox_all(version):
    exe = fetch_firefox(version) if version != "now" else BROWSERS["firefox"][0]
    log("Firefox", version, shell(f"(Get-Item '{exe}').VersionInfo.ProductVersion"))
    serve()
    browser = browser_at("firefox", "https://example.com")
    open_app()
    skip_first_run()
    add_app("example.org")
    strict()
    begin("Firefox")
    words_left(browser, "example.org", "example.org", "holiday ideas for june", 70, True)
    words_left(browser, "www.youtube.com", "youtube", "holiday ideas", 70, True)
    words_left(browser, "example.org", "example.org", "", 30, True)
    words_left(browser, "example.com", "example.com", "reddit.com", 30, False)
    bring(browser)
    key("esc")
    call("snooze_session")
    firefox_windows(browser)
    firefox_page(browser)
    tab("session")
    picture("the session page at the end")
    log("the notice:", text(".notice-access") or "none")
    check("no notice that Firefox can't be read", "Firefox" not in (text(".notice-access") or ""), text(".notice-access"))
    end_from("main")
    time.sleep(1)
    quit_app("Firefox", expect=(".*",))


def job_foxnowbefore(): firefox_all("now")
def job_foxnowafter(): firefox_all("now")
def job_foxesrbefore(): firefox_all("esr")
def job_foxesrafter(): firefox_all("esr")


def job_foxheavy():
    """A long page without a single box of its own, in which main's look finds nothing; and older Firefoxes."""
    serve()
    browser = browser_at("firefox", "https://example.com")
    look_time(browser, "a light page")
    site(browser, "localhost:8123/long.html")
    time.sleep(20)
    look_time(browser, "15000 rows without a box")
    picture("long")
    u.PostMessageW(browser, 0x10, 0, 0)
    time.sleep(5)
    job_foxversions(("115.0", "128.0", "140.0", "143.0", "145.0", "147.0", "148.0", "149.0"))


def job_foxversions(versions=("150.0", "154.0", "156.0", "157.0", "158.0", "159.0", "160.0", "161.0", "162.0")):
    """From which Firefox on there is no text box for the address."""
    for version in versions:
        try:
            fetch_firefox(version)
            shutil.rmtree(OUT.parent / "firefox-profile", ignore_errors=True)
            browser = browser_at("firefox", "https://example.com")
            look_time(browser, f"Firefox {version}", 2)
            picture(f"firefox-{version}")
            u.PostMessageW(browser, 0x10, 0, 0)
            time.sleep(4)
            subprocess.run(["taskkill", "/IM", "firefox.exe", "/F"], capture_output=True)
            time.sleep(1)
        except Exception as error:
            log(version, "could not be tried:", repr(error)[:200])


def job_suggestedgeold(): suggestions("edge")


def cameras():
    import psutil
    return [one.pid for one in psutil.process_iter(["name"]) if one.info["name"] == "supervisor-webcam-worker.exe"]


@step
def page_left(name, leave):
    """The webcam page without a session, then away from it: is the camera's process gone, and does it stay gone?"""
    webcam_page()
    on = wait("the camera's process", cameras, 15)
    time.sleep(8)
    picture(f"page-before-{name}")
    check(f"on the webcam page the camera runs, before: {name}", on and cameras(), [on, cameras()])
    left = time.time()
    leave()
    gone = wait("the camera's process gone", lambda: not cameras() and round(time.time() - left, 1), 15, every=0.1)
    later = [cameras() for _ in range(10) if not time.sleep(0.5)]
    picture(f"after-{name}")
    check(f"the camera's process is gone after: {name}, and stays gone", gone and not any(later), [gone, later])
    log(f"  {name}: gone after {gone} s")


def job_pageleft():
    shutil.rmtree(FOLDER / "webcam")
    shutil.copytree(BUILT.parent / "workers" / "branch", FOLDER / "webcam")
    open_app()
    skip_first_run()
    call("update_settings", update={"webcam_enabled": True, "webcam_gpu": False})
    quit_app("so that the page knows the settings", expect=(".*",))
    open_app()
    page_left("the Session tab", lambda: tab("session"))
    page_left("the History tab", lambda: tab("history"))
    page_left("Back", lambda: click('[data-action="back-settings"]'))
    page_left("the webcam switched off", lambda: click(".toggle-field:has(#webcam-phone-use)"))
    quit_app("the page left", expect=(".*",))


def job_linelater():
    """The reminder's line, from the moment the card is up: first session and the ones after it."""
    open_app()
    skip_first_run()
    strict()
    add_app("Notepad")
    for turn in range(3):
        begin(f"Line {turn + 1}")
        notepad()
        check(f"the card came: {turn + 1}", card(45))
        began, rows = time.time(), []
        while time.time() - began < 6:
            says_now = js("const row = document.querySelector('.interrupt-voice'); if (!row) return null; const line = row.querySelector('.interrupt-voice-line'); return [row.className, row.innerText, getComputedStyle(line).visibility, getComputedStyle(line).opacity]", timer=True)
            if not rows or rows[-1][1] != says_now:
                rows.append([round(time.time() - began, 1), says_now])
            time.sleep(0.15)
        picture(f"line-{turn + 1}-after-6s")
        log(f"  session {turn + 1}:", json.dumps(rows, ensure_ascii=False))
        check(f"the line can be read within 2 s: {turn + 1}", any(row[0] <= 2 and row[1] and "is-pending" not in row[1][0] for row in rows), rows)
        end_from("main")
        time.sleep(1)
    quit_app("the line later", expect=(".*",))


# --- things dragged onto the app with the real mouse, from Explorer and from Edge --------------
# Only listens, and never stops anything: what reached the page, and whether the page refused it.
HEARD = """window.__mark = 'still the same page'; window.__heard = [];
 if (!window.__hears) { window.__hears = true; let last = '';
  for (const kind of ['dragstart', 'dragenter', 'dragover', 'dragleave', 'drop']) addEventListener(kind, (e) => { const t = e.target, types = [...(e.dataTransfer?.types ?? [])];
   setTimeout(() => { const row = [kind, types.join('+'), t.id || t.className?.baseVal || t.className || t.tagName, e.defaultPrevented ? 'refused by the page' : 'left to the browser'];
    if (kind !== 'dragover' || String(row) !== last) window.__heard.push(row); last = String(row); }); }, true); }
 return true"""


def named_spot(hwnd, name, kind):
    """The middle of the first thing of this kind in a window whose name begins with `name`."""
    import comtypes.client
    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient as U
    it = comtypes.client.CreateObject(U.CUIAutomation8, interface=U.IUIAutomation2)
    def look():
        found = it.ElementFromHandle(hwnd).FindAll(U.TreeScope_Descendants, it.CreatePropertyCondition(U.UIA_ControlTypePropertyId, kind))
        for at in range(found.Length):
            one = found.GetElement(at)
            box = one.CurrentBoundingRectangle
            if (one.CurrentName or "").startswith(name) and box.right > box.left:
                return box.left + min(40, (box.right - box.left) // 2), (box.top + box.bottom) // 2
    spot = wait(f"{name} in {title(hwnd)}", look, 15)
    if not spot:
        raise RuntimeError(f"{name} is not in {title(hwnd)}")
    return spot


class ThreadState(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("flags", w.DWORD), ("active", w.HWND), ("focus", w.HWND), ("capture", w.HWND),
                ("menu", w.HWND), ("moving", w.HWND), ("caret", w.HWND), ("box", w.RECT)]


def dragging():
    """What Windows shows of a drag under way: its picture of the thing, and the hidden window that holds the mouse
    while a drag lasts (ole32's, called CLIPBRDWNDCLASS). A window that handles drops itself may not show the picture."""
    u.FindWindowW.restype = w.HWND
    hwnd = u.FindWindowW("SysDragImage", None)
    shown = bool(hwnd and u.IsWindowVisible(hwnd))
    state = ThreadState(size=ctypes.sizeof(ThreadState))
    name = ctypes.create_unicode_buffer(80)
    if u.GetGUIThreadInfo(0, ctypes.byref(state)) and state.capture:
        u.GetClassNameW(w.HWND(state.capture), name, 80)
    return {"picture": shown, "mouse held by": name.value}


def drag(take, to, name, over=None):
    """Press, go over slowly (by way of `over`), stay a moment, let go. Answers whether something was really dragged when it was let go."""
    for attempt in range(4):
        x, y = take()
        move(x, y)
        time.sleep(0.2)
        button(True)
        time.sleep(0.4)
        for a, b in ([over] if over else []) + [to]:
            for part_way in range(1, 31):
                u.SetCursorPos(int(x + (a - x) * part_way / 30), int(y + (b - y) * part_way / 30))
                send(Input(0, Either(mouse=Mouse(flags=1))))
                time.sleep(0.05)
            for shift in (3, 0, 3, 0):
                u.SetCursorPos(int(a + shift), int(b))
                send(Input(0, Either(mouse=Mouse(flags=1))))
                time.sleep(0.25)
            state = dragging()
            log(f"  {name}: at {int(a)}, {int(b)}:", state)
            x, y = a, b
        if state["picture"] or state["mouse held by"] == "CLIPBRDWNDCLASS":
            break
        button(False)
        time.sleep(1)
    picture(f"{name}-over")
    button(False)
    time.sleep(0.5)
    log(f"  {name}: let go:", dragging())
    time.sleep(2)
    picture(f"{name}-after")
    return state["picture"] or state["mouse held by"] == "CLIPBRDWNDCLASS"


def still_there(what, timer=False):
    """The same page answers, and a press on it still works."""
    try:
        mark = js("return [window.__mark ?? null, location.href, !!document.querySelector('.tabs, .overlay-shell'), document.body.innerText.slice(0, 80)]", timeout=6, timer=timer)
    except (RuntimeError, TimeoutError) as error:
        mark = [f"no answer: {error}"]
    ok = mark[0] == "still the same page" and mark[2]
    check(f"{what}: the app is still there", ok, mark)
    return ok


def after_the_page_is_gone(what):
    """What a person can still do, then the app begun anew."""
    hwnd = window(MAIN)
    log(f"  {what}: the window is called", title(hwnd) if hwnd else None)
    if hwnd:
        bring(hwnd)
        key("alt", "left")
        time.sleep(2)
        picture("gone-alt-left")
        key("alt", "f4")
        closed = wait("the app to quit", lambda: not running(), 10)
        picture("gone-alt-f4")
        log(f"  {what}: Alt+F4 with the page gone:", "the app quit" if closed else "nothing happens")
    for process in started:
        if process.poll() is None:
            process.kill()
    time.sleep(3)
    open_app()
    u.SetWindowPos(window(MAIN), None, 980, 230, 920, 760, 4)
    js(HEARD)


def value():
    return js("return document.querySelector('#preflight-goal')?.value ?? null")


@step
def drop(what, source, take, target, timer=False, arrives=None):
    """One thing dragged from a window to a place on the app. `target` is a selector, or (x, y) from the window's corner."""
    hwnd = window(TIMER if timer else MAIN)
    js(HEARD, timer=timer)
    if isinstance(target, str):
        spot = place(target, timer=timer)
        to = (spot[0], spot[1])
    else:
        left, top, _, _ = rect(hwnd)
        to = (left + target[0], top + target[1])
    if source:
        bring(source)
        time.sleep(0.5)
    cover = uncovered(to[0], to[1], hwnd)
    over = None
    if timer:
        # By way of the main window, whose page hears it go by.
        js(HEARD)
        left, top, _, _ = rect(window(MAIN))
        over = (left + 13, top + 600)
    check(f"{what}: it was really being dragged when it was let go", drag(take, to, what, over))
    if timer:
        passed = js("return window.__heard")
        check(f"{what}: it went over the main window's page and left it again", passed and passed[0][0] == "dragenter" and passed[-1][0] == "dragleave", passed)
        still_there(f"{what}, the main window")
    alive = still_there(what, timer)
    if not alive:
        return after_the_page_is_gone(what)
    heard = js("return window.__heard", timer=timer)
    log(f"  {what}: the page heard {json.dumps(heard)}", f"| the spot was under {cover}" if cover else "")
    if not timer:
        check(f"{what}: the drop or the drag reached the page", any(row[0] in ("dragover", "drop") for row in heard), heard)
    if arrives is not None:
        held = value()
        check(f"{what}: it arrives in the field" if arrives else f"{what}: the field stays empty", arrives in str(held) if arrives else held == "", held)
    others_open = [title(h) for h in windows() if u.IsWindowVisible(h) and title(h) and owner(h) == owner(hwnd)]
    log(f"  {what}: the app's windows:", others_open)


def drop_places():
    from PIL import Image
    import comtypes.client
    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient as U
    folder = pathlib.Path("C:/dropped")
    folder.mkdir(exist_ok=True)
    (folder / "anote.txt").write_text("The text of the dropped file")
    (folder / "bpicture.png").unlink(missing_ok=True)
    Image.new("RGB", (400, 300), (200, 40, 40)).save(folder / "bpicture.png")
    subprocess.Popen(["explorer.exe", str(folder).replace("/", "\\")])
    files = wait("the folder", lambda: next((h for h in windows() if u.IsWindowVisible(h) and "dropped" in title(h)), None), 25)
    serve()
    (OUT.parent / "served" / "drag.html").write_text("""<!doctype html><title>Drag</title><body style="font:48px sans-serif;margin:30px">
<p><a href="https://example.com/dragged-link">alinktodrag</a></p><p>awordtodrag</p>""", encoding="utf-8")
    edge = browser_at("edge", "http://localhost:8123/drag.html")
    u.SetWindowPos(files, None, 20, 20, 900, 400, 4)
    u.SetWindowPos(edge, None, 20, 440, 900, 600, 4)
    u.SetWindowPos(window(MAIN), None, 980, 230, 920, 760, 4)
    time.sleep(1)
    def word():
        spot = named_spot(edge, "awordtodrag", U.UIA_TextControlTypeId)
        click_at(*spot, times=2)
        time.sleep(0.6)
        return spot
    return (files, lambda: named_spot(files, "anote", U.UIA_ListItemControlTypeId), lambda: named_spot(files, "bpicture", U.UIA_ListItemControlTypeId),
            edge, lambda: named_spot(edge, "alinktodrag", U.UIA_HyperlinkControlTypeId), word)


def goal_box():
    """The start screen with an empty goal box."""
    bring(window(MAIN))
    if not there("#preflight-goal"):
        if there('[data-action="close-session-over"]'):
            click('[data-action="close-session-over"]')
            time.sleep(0.5)
        tab("session")
        click('[data-action="open-preflight"]')
        wait("the goal box", lambda: there("#preflight-goal"), 5)
    click("#preflight-goal")
    key("ctrl", "a"); key("del")
    time.sleep(0.3)


def add_explorer():
    tab("settings")
    click('[data-rule-action="add"]')
    time.sleep(0.3)
    type_text("Windows Explorer")
    click('form.rule-editor button[type="submit"]')
    time.sleep(1)
    log("  the list now:", [rule["value"] for rule in call("get_rules")])


def drop_on_the_card():
    """Explorer itself is the distraction, so that the card stays up while a file is taken from it."""
    time.sleep(3)
    if there('[data-action="close-session-over"]'):
        click('[data-action="close-session-over"]')
        time.sleep(0.8)
    strict()
    add_explorer()
    for what in ("a text file", "a picture"):
        begin(f"Card under {what}")
        bring(drop_from["files"])
        came = card(60)
        check(f"the card is up over Explorer: {what}", came, came)
        drop(f"{what} on the reminder card", drop_from["files"], drop_from[what], ".interrupt-alert h2", timer=True)
        check(f"the card is still up after {what}", there(".interrupt-alert h2", timer=True))
        click('[data-action="dismiss-distraction"]', timer=True)
        check(f"Back to my task still works after {what}", card_gone())
        end_from("main")
        time.sleep(1)


def job_droptimer():
    """Only the small window: the session timer and the reminder card."""
    open_app()
    skip_first_run()
    files, note, image, edge, link, word = drop_places()
    drop_from.update({"files": files, "a text file": note, "a picture": image})
    drop("a text file on empty space", files, note, (13, 600))
    begin("On the timer")
    drop("a text file on the session timer", files, note, ".overlay-slab h2", timer=True)
    drop("a picture on the session timer", files, image, ".overlay-slab h2", timer=True)
    drop("a link on the session timer", edge, link, ".overlay-slab h2", timer=True)
    click('[data-action="pause"]', timer=True)
    time.sleep(1)
    check("the timer's Pause works", current()["status"] == "paused", current()["status"])
    end_from("main")
    time.sleep(1)
    drop_on_the_card()
    quit_app("drop timer", expect=(".*",))


drop_from = {}


def job_drops():
    open_app()
    skip_first_run()
    files, note, image, edge, link, word = drop_places()
    empty, words = (13, 600), "h1.brand"
    picture("the three windows")
    tab("session")
    drop("a text file on empty space", files, note, empty)
    tab("session")
    drop("a picture on empty space", files, image, empty)
    tab("session")
    drop("a text file on words", files, note, words)
    for name, take in (("a link", link), ("text", word)):
        tab("session")
        drop(f"{name} on empty space", edge, take, empty)
        tab("session")
        drop(f"{name} on words", edge, take, words)
    for name, source, take, arrives in (("a text file", files, note, ""), ("a picture", files, image, ""), ("a link", edge, link, "https://example.com/dragged-link"), ("text", edge, word, "awordtodrag")):
        goal_box()
        drop(f"{name} on the goal box", source, take, "#preflight-goal", arrives=arrives)
    goal_box()
    type_text("moveme")
    def own():
        spot = place("#preflight-goal")
        box = js("const r = document.querySelector('#preflight-goal').getBoundingClientRect(); return r.width")
        at = (spot[0] - box / 2 + 35, spot[1])
        click_at(*at, times=2)
        time.sleep(0.5)
        return at
    drop("a word of the goal box on empty space", None, own, empty)
    check("a word of the goal box on empty space: it stays in the box", value() == "moveme", value())
    key("esc")
    time.sleep(0.5)
    begin("Dropped in a session")
    drop("a text file on a session's page", files, note, empty)
    drop("a picture on a session's page", files, image, words)
    drop("a link on a session's page", edge, link, empty)
    drop("a text file on the session timer", files, note, ".overlay-slab h2", timer=True)
    drop("a link on the session timer", edge, link, ".overlay-slab h2", timer=True)
    check("the session goes on after all drops", (current() or {}).get("goal"), current() and current()["goal"])
    click('[data-action="pause"]', timer=True)
    time.sleep(1)
    check("the timer's Pause works", current()["status"] == "paused", current()["status"])
    click('[data-action="resume"]', timer=True)
    time.sleep(1)
    end_from("main")
    time.sleep(2)
    if there('[data-action="close-session-over"]'):
        click('[data-action="close-session-over"]')
    # Explorer itself is the distraction, so that the card stays up while a file is taken from it.
    strict()
    add_explorer()
    begin("Dropped on a card")
    bring(files)
    came = card(60)
    check("the card is up over Explorer", came, came)
    drop("a text file on the reminder card", files, note, ".interrupt-alert h2", timer=True)
    check("the card is still up after the drop", there(".interrupt-alert h2", timer=True))
    click('[data-action="dismiss-distraction"]', timer=True)
    check("Back to my task still works", card_gone())
    bring(window(MAIN))
    key("alt", "f4")
    check("Quit still asks during a session", wait("the question", lambda: there('[data-action="confirm-quit"]'), 4))
    picture("quit-after-all-drops")
    key("esc")
    time.sleep(1.2)
    end_from("main")
    time.sleep(1)
    quit_app("drops", expect=(".*",))


def job_dropown():
    """The one picture in the app itself: the webcam's, dragged onto the app's own page."""
    shutil.rmtree(FOLDER / "webcam")
    shutil.copytree(BUILT.parent / "workers" / "branch", FOLDER / "webcam")
    open_app()
    skip_first_run()
    call("update_settings", update={"webcam_enabled": True, "webcam_gpu": False})
    quit_app("so that the page knows the settings", expect=(".*",))
    open_app()
    u.SetWindowPos(window(MAIN), None, 980, 230, 920, 760, 4)
    webcam_page()
    time.sleep(8)
    drop("the webcam's picture on the app's own page", None, lambda: place("#webcam-preview")[:2], (13, 600))
    quit_app("drop own", expect=(".*",))


@step
def what_the_line_waits_for():
    for turn in range(3):
        begin(f"Heard {turn + 1}")
        js(TRACE)
        js("""const inner = window.__TAURI_INTERNALS__; if (!window.__told) { window.__told = true; const was = inner.invoke; try { inner.invoke = (name, args, more) => { if (name === 'plugin:event|emit' && args?.event === 'nudge-voice')
 window.__trace.push([Math.round(performance.now()), 'told the card', args.payload.pending ? 'pending' : args.payload.speaking ? 'speaking' : 'said']); return was(name, args, more); }; } catch (e) { window.__trace.push(['cannot listen', String(e)]); } } return true""")
        notepad()
        card(45)
        time.sleep(5)
        log(f"  session {turn + 1}, the main window:", json.dumps(js("return window.__trace.filter((row) => /play|told|cannot/.test(row[1]))")))
        end_from("main")
        time.sleep(1)


def job_linewhy():
    open_app()
    skip_first_run()
    strict()
    add_app("Notepad")
    what_the_line_waits_for()
    quit_app("why the line waits", expect=(".*",))


try:
    log("job", JOB, "on", shell("(Get-CimInstance Win32_OperatingSystem).Caption"))
    big_screen()
    install("old" if JOB.endswith("old") else "1.1.0")
    globals()[f"job_{JOB}"]()
except Exception:
    check(f"the job {JOB} ran to its end", False, traceback.format_exc()[-1500:])
finally:
    if (DATA / "log.txt").exists():
        (OUT / "app-log.txt").write_bytes((DATA / "log.txt").read_bytes())
    for process in started:
        if process.poll() is None:
            log("still running at the end, stopped by this script:", process.pid)
            process.kill()
    finish()
