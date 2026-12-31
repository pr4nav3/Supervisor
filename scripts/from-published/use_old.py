"""Installs the published app with the line users paste, and uses it as a person would.

    python use_old.py OUT

It ends with the app open and a session running. Its data are read, never written: everything in
them was made by the app itself, through its own controls.
"""
from common import *


def pid():
    return next((number for number, path in running().items() if "uninstall" not in path.lower() and "webcam" not in path.lower()), None)


def ui(verb, *words, must=True):
    for attempt in range(6):
        if WINDOWS:
            answer = run("powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", HERE / "ui.ps1", pid(), verb, *words)
        else:
            answer = run(OUT / "ui", pid(), verb, *words)
        said = (answer.stdout + answer.stderr).strip()
        if answer.returncode == 0:
            if verb != "tree":
                log(verb, *words, "->", said)
                time.sleep(1)
            return said
        time.sleep(1.5)
    if must:
        tree("lost")
        raise RuntimeError(f"{verb} {words}: {said}")
    return None


def tree(name):
    text = ui("tree")
    (OUT / f"tree-{name}.txt").write_text(text, encoding="utf-8")
    picture(name)
    return text


def add(name, site=None):
    """Adds a distraction through the form."""
    ui("press", "+ Add")
    if WINDOWS:
        ui("type", "Name", name)
        if site:
            if "= " + site not in ui("tree"):
                if not ui("type", "Website address", site, must=False):
                    ui("press", "Website")
                    ui("type", "Website address", site)
    else:
        ui("type", "Website or app", site or name)
        if site:
            time.sleep(1)
            ui("type", "Name", name)
    tree("form-" + name.replace(" ", "-").replace(".", "-"))
    ui("press", "Save")


def begin(goal):
    ui("press", "Session")
    ui("press", "Start focus session")
    ui("type", "What are you working on?", goal)
    tree("start-screen")
    ui("press", "Start focus session")


try:
    if WINDOWS:
        line = "irm https://raw.githubusercontent.com/pr4nav3/Supervisor/main/scripts/install-win.ps1 | iex"
        installed = powershell(line, timeout=600)
    else:
        line = "curl -fsSL https://raw.githubusercontent.com/pr4nav3/Supervisor/main/scripts/install-mac.sh | sh"
        installed = run("sh", "-c", line, timeout=600)
    log(line, "\n", installed.stdout[-600:], installed.stderr[-600:])
    check("the published app installs with the users' line", installed.returncode == 0)
    wait("the app", pid, 30)
    if not WINDOWS:
        built = run("clang", "-O", "-fobjc-arc", "-framework", "Cocoa", "-framework", "ApplicationServices", "-o", OUT / "ui", HERE / "ui.m")
        check("the tool that uses the app is built", built.returncode == 0, built.stderr[-300:])
    log("listed:", listed(), "shortcuts:", shortcuts())
    (OUT / "files-published.txt").write_text("\n".join(files(INSTALLED)), encoding="utf-8")
    time.sleep(8)
    tree("first")
    ui("press", "Skip", must=False)

    ui("press", "Settings")
    tree("settings")
    ui("press", "Show session timer")
    add("Google News", "news.google.com")
    add("Notepad" if WINDOWS else "TextEdit")
    tree("settings-changed")
    ui("press", "Customize")
    tree("voice")
    if ui("press", "+ Add line", must=False):
        ui("type", "Line", "The runner is watching you.")
        ui("press", "Add only")
    tree("voice-changed")

    begin("Finish the report")
    time.sleep(12)
    distraction = subprocess.Popen(["notepad.exe"]) if WINDOWS else run("open", "-a", "TextEdit")
    if WINDOWS:
        time.sleep(3)
        # Its window belongs to another process than the one started, so it is found by its title.
        log("Notepad in front:", powershell("$w = New-Object -ComObject WScript.Shell; $w.SendKeys('%'); $w.AppActivate('Notepad')").stdout.strip())
    time.sleep(60)
    tree("distracted")
    if WINDOWS:
        powershell("Stop-Process -Name notepad")
    else:
        run("osascript", "-e", 'tell application "TextEdit" to quit')
    time.sleep(15)
    ui("press", "End session")
    time.sleep(2)
    tree("ended")
    ui("press", "Back", must=False)
    begin("Still running at the update")
    time.sleep(20)
    tree("left-running")
    before = stored("published-running")
    log("schema", before["version"], "rules", [(rule["target"], rule["value"]) for rule in before["rules"]])
    log("settings", {key: value[:120] for key, value in before["settings"].items()})
    done = [session for session in before["sessions"] if session["ended_at"]]
    check("it has a distraction in it", done and done[0]["distracted_seconds"] > 20, [(span["label"] or span["app"], span["state"], span["seconds"]) for span in before["spans"]])
    check("a finished session is stored", len(done) == 1 and done[0]["goal"] == "Finish the report", done)
    check("a second session is running", len(before["sessions"]) == 2, before["sessions"][-1]["goal"])
except Exception as error:
    check("the published app could be used to the end", False, repr(error))
    picture("stopped")
finish("published")
