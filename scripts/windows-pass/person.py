"""TESTING BRANCH ONLY. A person at the test copy: a real mouse and keyboard (SendInput), windows as
Windows sees them. The page is only read through the app's own hook, never pressed through it."""
import ctypes, ctypes.wintypes as w, json, os, pathlib, re, sqlite3, subprocess, sys, time, traceback

if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
    sys.exit("only on a GitHub-hosted machine")
u, dwm, k = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("dwmapi"), ctypes.WinDLL("kernel32", use_last_error=True)
u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
u.WindowFromPoint.argtypes, u.WindowFromPoint.restype = [w.POINT], w.HWND
u.GetAncestor.argtypes, u.GetAncestor.restype = [w.HWND, w.UINT], w.HWND
u.GetForegroundWindow.restype = w.HWND
for name in ("IsWindowVisible", "IsIconic", "IsZoomed", "SetForegroundWindow", "BringWindowToTop"):
    getattr(u, name).argtypes = [w.HWND]
u.ShowWindow.argtypes = [w.HWND, ctypes.c_int]
u.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
u.GetWindowRect.argtypes = u.GetClientRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
u.ClientToScreen.argtypes = [w.HWND, ctypes.POINTER(w.POINT)]
u.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
u.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
u.GetWindowLongW.argtypes = [w.HWND, ctypes.c_int]
u.SetWindowPos.argtypes = [w.HWND, w.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.UINT]
dwm.DwmGetWindowAttribute.argtypes = [w.HWND, w.DWORD, ctypes.c_void_p, w.DWORD]

NAME, IDENTIFIER = "Supervisor Pass Test", "app.supervisor.passtest"
LOCAL, ROAMING = pathlib.Path(os.environ["LOCALAPPDATA"]), pathlib.Path(os.environ["APPDATA"])
FOLDER = LOCAL / NAME
EXE = FOLDER / "supervisor.exe"
DATA = ROAMING / IDENTIFIER
OUT = pathlib.Path(sys.argv[2]).resolve()
HOOK = OUT / "hook"
HOOK.mkdir(parents=True, exist_ok=True)
MAIN, TIMER = "Supervisor", "Session timer"
BEGAN, results, shots = time.time(), [], [0]


def log(*words):
    line = f"{time.time() - BEGAN:8.1f}s  " + " ".join(str(word) for word in words)
    print(line, flush=True)
    with open(OUT / "run.txt", "a", encoding="utf-8") as file:
        file.write(line + "\n")


def check(what, ok, detail=""):
    results.append({"check": what, "ok": bool(ok), "detail": str(detail)})
    log("PASS" if ok else "FAIL", what, f"| {detail}" if detail != "" else "")
    if not ok:
        picture("fail-" + re.sub(r"\W+", "-", what)[:50])
    return bool(ok)


def shell(command, timeout=90):
    return subprocess.run(["powershell", "-NoProfile", "-Command", command], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout).stdout.strip()


def picture(name):
    shots[0] += 1
    from PIL import ImageGrab
    try:
        ImageGrab.grab(all_screens=True).save(OUT / f"{shots[0]:03d}-{name}.png")
    except OSError as error:
        log("no picture:", error)


def wait(what, ready, seconds, every=0.2, quiet=False):
    until, last = time.time() + seconds, ""
    while time.time() < until:
        try:
            value = ready()
            if value:
                return value
        except (OSError, RuntimeError, ValueError, TimeoutError, TypeError, KeyError) as error:
            last = error
        time.sleep(every)
    if not quiet:
        log("not within", seconds, "s:", what, last)
    return None


# --- windows ---------------------------------------------------------------------------------
def owner(hwnd):
    pid = w.DWORD()
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def title(hwnd):
    text = ctypes.create_unicode_buffer(300)
    u.GetWindowTextW(hwnd, text, 300)
    return text.value


def program(pid):
    handle = k.OpenProcess(0x1000, False, pid)
    if not handle:
        return ""
    text, size = ctypes.create_unicode_buffer(500), w.DWORD(500)
    k.QueryFullProcessImageNameW(w.HANDLE(handle), 0, text, ctypes.byref(size))
    k.CloseHandle(w.HANDLE(handle))
    return text.value


def windows():
    found = []
    kind = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    u.EnumWindows(kind(lambda hwnd, _: found.append(hwnd) or True), 0)
    return found


def window(named, exe=None):
    for hwnd in windows():
        if title(hwnd) == named and program(owner(hwnd)).lower() == str(exe or EXE).lower():
            return hwnd
    return None


def cloaked(hwnd):
    value = w.DWORD()
    dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(value), 4)
    return bool(value.value)


def seen(hwnd):
    return bool(hwnd and u.IsWindowVisible(hwnd) and not cloaked(hwnd) and not u.IsIconic(hwnd))


def on_top(hwnd):
    return bool(u.GetWindowLongW(hwnd, -20) & 8)


def rect(hwnd):
    r = w.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def front():
    hwnd = u.GetForegroundWindow()
    return f"{pathlib.Path(program(owner(hwnd))).name}: {title(hwnd)}" if hwnd else "nothing"


# --- mouse and keyboard ----------------------------------------------------------------------
class Mouse(ctypes.Structure):
    _fields_ = [("dx", w.LONG), ("dy", w.LONG), ("data", w.DWORD), ("flags", w.DWORD), ("time", w.DWORD), ("extra", ctypes.c_size_t)]


class Key(ctypes.Structure):
    _fields_ = [("vk", w.WORD), ("scan", w.WORD), ("flags", w.DWORD), ("time", w.DWORD), ("extra", ctypes.c_size_t)]


class Either(ctypes.Union):
    _fields_ = [("mouse", Mouse), ("key", Key)]


class Input(ctypes.Structure):
    _fields_ = [("kind", w.DWORD), ("it", Either)]


def send(item):
    if u.SendInput(1, ctypes.byref(item), ctypes.sizeof(Input)) != 1:
        raise OSError("SendInput refused")


def button(down):
    send(Input(0, Either(mouse=Mouse(flags=2 if down else 4))))


def move(x, y):
    u.SetCursorPos(int(x) + 3, int(y) + 1)
    time.sleep(0.03)
    u.SetCursorPos(int(x), int(y))
    send(Input(0, Either(mouse=Mouse(flags=1))))


VK = {"enter": 13, "esc": 27, "tab": 9, "space": 32, "ctrl": 17, "alt": 18, "shift": 16, "down": 40, "up": 38, "home": 36,
      "end": 35, "del": 46, "back": 8, "f4": 115, "f5": 116, "f3": 114, "f7": 118, "f11": 122, "f12": 123, "left": 37, "right": 39, "pagerefresh": 168, "pageback": 166, "menu": 93, "win": 91}


def key(*names, hold=0.03):
    codes = [VK.get(name) or ord(name.upper()) for name in names]
    for code in codes:
        send(Input(1, Either(key=Key(vk=code))))
    time.sleep(hold)
    for code in reversed(codes):
        send(Input(1, Either(key=Key(vk=code, flags=2))))
    time.sleep(0.05)


def type_text(text):
    units = text.encode("utf-16-le")
    for at in range(0, len(units), 2):
        for flags in (4, 6):
            send(Input(1, Either(key=Key(scan=units[at] | units[at + 1] << 8, flags=flags))))
        time.sleep(0.012)
    time.sleep(0.1)


def click_at(x, y, times=1, hold=0.05, gap=0.08):
    move(x, y)
    time.sleep(0.05)
    for _ in range(times):
        button(True)
        time.sleep(hold)
        button(False)
        time.sleep(gap)


# --- the app ---------------------------------------------------------------------------------
started = []


def running():
    """The test copy's own processes, by its program's path."""
    rows = shell("Get-CimInstance Win32_Process | ? { $_.ExecutablePath -like '" + str(FOLDER) + "\\*' -or ($_.Name -eq 'msedgewebview2.exe' -and $_.CommandLine -like '*" + IDENTIFIER + "*') } | % { \"$($_.ProcessId) $($_.Name)\" }")
    return [row for row in rows.splitlines() if row.strip()]


def js(body, timeout=15, timer=False):
    """Reads something from the page. Never used to press."""
    (HOOK / "result.json").unlink(missing_ok=True)
    head = "//window=overlay\n" if timer else ""
    (HOOK / "part").write_text(head + "const inv = window.__TAURI_INTERNALS__.invoke;\n" + body + "\n", encoding="utf-8")
    (HOOK / "part").replace(HOOK / "cmd.js")
    until = time.time() + timeout
    while time.time() < until:
        try:
            answer = json.loads((HOOK / "result.json").read_text(encoding="utf-8"))
            if "error" in answer:
                raise RuntimeError(answer["error"])
            return answer.get("ok")
        except (OSError, ValueError):
            time.sleep(0.03)
    raise TimeoutError("the page did not answer")


def now():
    return js("return (await inv('get_session_snapshot'))")


def current():
    return now()["current"]


def call(command, **args):
    return js(f"return await inv({json.dumps(command)}, {json.dumps(args)})")


def text(selector="#app", timer=False):
    return js(f"return document.querySelector({json.dumps(selector)})?.innerText ?? ''", timer=timer)


def there(selector, timer=False):
    return js(f"return !!document.querySelector({json.dumps(selector)})", timer=timer)


def place(selector, timer=False, last=False):
    """Where something on the page is on the screen, scrolled into view first; None when it isn't there."""
    spot = js("const all = [...document.querySelectorAll(" + json.dumps(selector) + ")].filter((e) => e.offsetParent !== null || e.getClientRects().length);"
              + ("const e = all.at(-1);" if last else "const e = all[0];") +
              "if (!e) return null; const r0 = e.getBoundingClientRect(); if (r0.top < 0 || r0.bottom > innerHeight) { e.scrollIntoView({ block: 'center' }); await new Promise((d) => setTimeout(d, 200)); }"
              "const r = e.getBoundingClientRect(); return [(r.x + r.width / 2) * devicePixelRatio, (r.y + r.height / 2) * devicePixelRatio, !!e.disabled]", timer=timer)
    if not spot:
        return None
    hwnd = window(TIMER if timer else MAIN)
    corner = w.POINT(0, 0)
    u.ClientToScreen(hwnd, ctypes.byref(corner))
    return corner.x + spot[0], corner.y + spot[1], spot[2], hwnd


def uncovered(x, y, hwnd):
    hit = u.GetAncestor(u.WindowFromPoint(w.POINT(int(x), int(y))), 2)
    return "" if hit == hwnd else f"{pathlib.Path(program(owner(hit))).name}: {title(hit)}"


def click(selector, timer=False, times=1, hold=0.05, gap=0.08, last=False, seconds=6, raise_first=True):
    """A real click. The main window is brought in front first with a click on its title bar, as a hand would."""
    spot = wait(f"{selector} to press", lambda: (lambda p: p and not p[2] and p)(place(selector, timer, last)), seconds)
    if not spot:
        raise RuntimeError(f"nothing to press: {selector}")
    x, y, _, hwnd = spot
    cover = uncovered(x, y, hwnd)
    if cover and not timer and raise_first:
        bring(hwnd)
        x, y, _, hwnd = place(selector, timer, last)
        cover = uncovered(x, y, hwnd)
    if cover:
        raise RuntimeError(f"{selector} is under {cover}")
    click_at(x, y, times, hold, gap)
    return x, y


def bring(hwnd):
    """Another window in front, the way Alt-Tab does it."""
    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, 9)
    for _ in range(5):
        if u.GetForegroundWindow() == hwnd:
            return True  # Alt pressed over a window already in front opens its menu
        send(Input(1, Either(key=Key(vk=18))))
        u.SetForegroundWindow(hwnd)
        for flags in (0, 2):  # a key that does nothing: Alt let go alone would open the window's menu
            send(Input(1, Either(key=Key(vk=0xE8, flags=flags))))
        send(Input(1, Either(key=Key(vk=18, flags=2))))
        time.sleep(0.25)
        if u.GetForegroundWindow() == hwnd:
            return True
    log("could not bring in front:", title(hwnd), "| in front:", front())
    return False


ERRORS = """if (!window.__seen) { window.__seen = [];
 addEventListener('error', (e) => __seen.push('error: ' + e.message + ' ' + (e.error?.stack ?? '')));
 addEventListener('unhandledrejection', (e) => __seen.push('unhandled: ' + (e.reason?.stack ?? JSON.stringify(e.reason) ?? e.reason)));
 const was = console.error; console.error = (...a) => { __seen.push('console: ' + a.map(String).join(' ')); was(...a); }; } return true"""


def start(*args):
    env = {**os.environ, "SUPERVISOR_AUTOMATION": str(HOOK)}
    process = subprocess.Popen([str(EXE), *args], env=env, cwd=str(OUT))
    started.append(process)
    return process


def open_app():
    process = start()
    t = time.time()
    shown = wait("the main window", lambda: seen(window(MAIN)), 40, 0.05)
    log("main window in view after", round(time.time() - t, 1), "s; in front:", front())
    wait("the page", lambda: js("return !!document.querySelector('.tabs')", timeout=3), 40)
    js(ERRORS)
    check("the app opened", shown)
    return process


def page_errors(where):
    found = []
    for timer in (False, True):
        try:
            found += js("const s = window.__seen ?? []; window.__seen && (window.__seen.length = 0); return [...s]", timer=timer) or []
        except (RuntimeError, TimeoutError):
            pass
    check(f"no errors on the page: {where}", not found, found[:6])


log_read = [0]


def new_log(where, expect=()):
    path = DATA / "log.txt"
    words = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    fresh, log_read[0] = words[log_read[0]:].strip(), len(words)
    lines = [line for line in fresh.splitlines() if line.strip() and not any(re.search(pattern, line) for pattern in expect)]
    check(f"nothing in log.txt that shouldn't be: {where}", not lines, lines[:8])
    if fresh:
        log("log.txt said:", fresh[:1500])


def left_over(where):
    t, last = time.time(), [None]
    def none():
        rows = running()
        if rows != last[0]:
            log(f"{time.time() - t:.1f} s after quitting there runs:", rows)
        last[0] = rows
        return not rows
    gone = wait("everything of the app to be gone", none, 40, 0.3)
    check(f"nothing left running: {where}", gone, "" if gone else running())


def quit_app(where, expect=()):
    page_errors(where)
    bring(window(MAIN))
    key("alt", "f4")
    if wait("the quit question", lambda: there('[data-action="confirm-quit"]'), 2, quiet=True):
        click('[data-action="confirm-quit"]')
    left_over(where)
    new_log(where, expect)


def stored():
    source = sqlite3.connect(f"file:{(DATA / 'sessions.db').as_posix()}?mode=ro", uri=True, timeout=10)
    copy = sqlite3.connect(":memory:")
    source.backup(copy)
    source.close()
    copy.row_factory = sqlite3.Row
    return copy


def adds_up(report, where, wall=None, nudges=None):
    """The report's own numbers against each other, its timeline, History and the clock."""
    spans = report["spans"]
    total = sum(span["seconds"] for span in spans)
    off = sum(span["seconds"] for span in spans if span["state"] in ("suspicious", "distracted", "phone"))
    away = sum(span["seconds"] for span in spans if span["state"] in ("idle", "unknown", "away"))
    states = {}
    for span in spans:
        states[span["state"]] = states.get(span["state"], 0) + span["seconds"]
    log("report", report["id"], report["goal"], "| ended:", report["ended_reason"], "| length", report["duration_seconds"], "focused", report["focused_seconds"],
        f"{report['focus_percent']}%", "longest", report["longest_stretch_seconds"], "reminders", report["nudge_count"], "| timeline", total, states,
        "| apps", {app["label"]: app["seconds"] for app in report["apps"]}, "| events", [event["kind"] for event in report["events"]], "| clock", wall and round(wall, 1))
    slack = 2 + len(spans) // 2
    check(f"the timeline fills the session: {where}", abs(total - report["duration_seconds"]) <= slack, f"{total} of {report['duration_seconds']}")
    check(f"focused time is the timeline's: {where}", abs(report["focused_seconds"] - (total - off - away)) <= slack, f"{report['focused_seconds']} and {total - off - away}")
    overlap = [(a, b) for a, b in zip(spans, spans[1:]) if b["started_offset_seconds"] + 1 < a["started_offset_seconds"] + a["seconds"]]
    check(f"no part of the timeline lies over another: {where}", not overlap, overlap[:2])
    apps = sum(app["seconds"] for app in report["apps"])
    check(f"the apps add up to the timeline: {where}", abs(apps - (total - away)) <= slack or abs(apps - total) <= slack, f"{apps}, {total} with {away} away")
    if wall is not None:
        check(f"as long as the clock says: {where}", abs(report["duration_seconds"] - wall) <= 3, f"{report['duration_seconds']} and {wall:.1f}")
    if nudges is not None:
        check(f"as many reminders as were seen: {where}", report["nudge_count"] == nudges, f"{report['nudge_count']} and {nudges}")
    listed = next((item for item in call("get_history") if item["id"] == report["id"]), None)
    check(f"History says the same: {where}", listed and abs(listed["focus_seconds"] - report["focused_seconds"]) <= 1 and listed["nudges"] == report["nudge_count"]
          and abs(listed["duration_seconds"] - report["duration_seconds"]) <= 1, listed and [listed["duration_seconds"], listed["focus_seconds"], listed["nudges"]])


def step(work):
    """One thing done; whatever goes wrong in it is kept, and the rest still runs."""
    def go(*args, **options):
        log("====", work.__name__, *args)
        try:
            return work(*args, **options)
        except Exception:
            check(f"{work.__name__} ran to its end", False, traceback.format_exc()[-900:])
    return go


def finish():
    (OUT / "results.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    bad = [item for item in results if not item["ok"]]
    log(len(results) - len(bad), "of", len(results), "checks passed")
    for item in bad:
        log("  FAILED:", item["check"], "|", item["detail"][:400])
    sys.exit(1 if bad else 0)
