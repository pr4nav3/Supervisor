"""Installs the 1.0 of its tag, and rewrites lines in it as a person would.

    python use_old.py OUT OLD-SETUP

It ends with the app open. Its data are read, never written: everything in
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


MADE, NOT_MADE, UNTOUCHED = "Come on back, you were doing well.", "Leave that for later, it'll keep.", "Okay, that's enough, back we go."
engine_there = lambda: "INSTALLED" in ui("tree").upper().replace("NOT INSTALLED", "")


def rewrite(line, words, button):
    ui("after", line, "Edit")
    ui("type", "Line", words)
    tree("editing-" + words.split()[0].lower())
    ui("press", button)


try:
    # The published app came first, for its camera files; it and its data go, so this is a first install.
    run("taskkill", "/F", "/IM", "supervisor.exe")
    wait("the published app to close", lambda: not running(), 30)
    time.sleep(3)
    for folder in DATA:
        if folder.exists():
            shutil.rmtree(folder)
    installed = run(sys.argv[2], "/S", timeout=300)
    subprocess.Popen([INSTALLED / "supervisor.exe"])
    wait("the app", pid, 30)
    check("1.0 installs and opens", installed.returncode == 0, listed())
    time.sleep(10)
    tree("first")
    ui("press", "Skip", must=False)
    ui("press", "Settings")
    ui("press", "Customize")
    tree("voice")
    first = voices()
    log("voice folders:", [str(folder) for folder in DATA if (folder / "voice").exists()])
    old_elise = {line.split()[0][:16] for line in (HERE.parents[1] / "src-tauri/src/elise_1_0_takes.sha256").read_text().splitlines()}
    has = {digest for name, digest in first.items() if "/elise/clips/" in name}
    check("it has the old Elise, every take on the list", has == old_elise, f"{len(has & old_elise)} of {len(has)}")
    ui("press", "Voice engine details")
    ui("press", "Download voice engine")
    wait("the voice engine", engine_there, 900, 5)
    tree("engine")
    ui("press", "Close", must=False)
    rewrite(NOT_MADE, "The essay will not write itself.", "Save only")
    rewrite(MADE, "Back to the essay, please.", "Save and regenerate")
    made = lambda: [name for name, digest in voices().items() if "/elise/clips/" in name and "gentle_come_on_back" in name and digest not in old_elise]
    wait("the rewritten line's audio", made, 600, 3)
    time.sleep(5)
    ui("press", "Close", must=False)
    tree("lines")
    now = voices()
    changed = sorted(name for name in first.keys() | now.keys() if first.get(name) != now.get(name))
    check("only the generated line has other audio", len(changed) == 2 and all("elise/clips" in name and "gentle_come_on_back" in name for name in changed), changed)
    check("the line only saved keeps the app's take", any("/elise/clips/" in name and "gentle_itll_keep" in name for name in now))
    data = stored("rewritten")
    log("schema", data["version"], "lines", data["settings"].get("voice.phrase_library"))
except Exception as error:
    check("1.0 could be used to the end", False, repr(error))
    picture("stopped")
finish("old")
