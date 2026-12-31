"""Installs today's build over the published one with a copy of the install script, and looks.

    python check_new.py OUT BUILT
"""
import http.server, re, socketserver, threading
from common import *

BUILT = pathlib.Path(sys.argv[2]).resolve()
PORT = 8779
HOOK = OUT / "hook"
HOOK.mkdir(exist_ok=True)


class Files(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *arguments):
        super().__init__(*arguments, directory=str(BUILT))

    def log_message(self, form, *words):
        log("asked for", words[0])


# Not HTTPServer: that looks its own name up, which raises a dialog on a Mac.
server = socketserver.ThreadingTCPServer(("127.0.0.1", PORT), Files)
threading.Thread(target=server.serve_forever, daemon=True).start()


def js(body, timeout=20):
    (HOOK / "result.json").unlink(missing_ok=True)
    (HOOK / "part").write_text("const wait = (ms) => new Promise((done) => setTimeout(done, ms)); const flat = (e) => e?.innerText.replace(/\\s+/g, ' ').trim() ?? null;\n" + body + "\n", encoding="utf-8")
    (HOOK / "part").replace(HOOK / "cmd.js")
    until = time.time() + timeout
    while time.time() < until:
        try:
            answer = json.loads((HOOK / "result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            time.sleep(0.1)
            continue
        if "error" in answer:
            raise RuntimeError(answer["error"])
        return answer.get("ok")
    raise RuntimeError("the page did not answer")


def answers():
    try:
        return js("return document.readyState === 'complete' && !!document.querySelector('nav')", 5)
    except RuntimeError:
        return False


def install_script():
    """The repo's own script with the few changes it needs to fetch from here."""
    name = "install-win.ps1" if WINDOWS else "install-mac.sh"
    text = (HERE.parent / name).read_text(encoding="utf-8")
    if WINDOWS:
        changes = [('$base = "https://github.com/pr4nav3/Supervisor/releases/latest/download"', f'$base = "http://127.0.0.1:{PORT}"', 1),
                   ('--proto "=https"', '--proto "=http"', 2)]
    else:
        # The address needs no change (SUPERVISOR_INSTALL_BASE); this machine has no Supervisor certificate.
        changes = [(re.search(r"(?m)^\s*REQUIREMENT=.*$", text)[0], "REQUIREMENT='identifier \"app.supervisor.desktop\"'", 1)]
    for old, new, times in changes:
        assert text.count(old) == times, old
        text = text.replace(old, new)
        log("install script, changed:", old, "->", new)
    path = OUT / f"copy-of-{name}"
    path.write_text(text, encoding="utf-8")
    return path


def version():
    if WINDOWS:
        return powershell(f"(Get-Item '{INSTALLED}\\supervisor.exe').VersionInfo.ProductVersion").stdout.strip()
    return run("defaults", "read", INSTALLED / "Contents/Info", "CFBundleShortVersionString").stdout.strip()


try:
    before, heard = stored("before"), voices()
    old = running()
    log("before:", version(), old, listed(), "voice files:", len(heard), {key.split("/voice/")[0] for key in heard} and [str(f) for f in DATA if (f / "voice").exists()])
    check("1.0 still runs", old, old)
    environment = {**os.environ, "SUPERVISOR_AUTOMATION": str(HOOK), "SUPERVISOR_INSTALL_BASE": f"http://127.0.0.1:{PORT}"}
    script = install_script()
    if not WINDOWS:
        run("launchctl", "setenv", "SUPERVISOR_AUTOMATION", HOOK)  # `open` passes nothing of ours on
    picture("before")
    began = time.time()
    done = run(*(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script] if WINDOWS else ["sh", script]), env=environment, timeout=300)
    log(f"the install script took {time.time() - began:.0f} s\n", done.stdout[-700:], done.stderr[-500:])
    check("the install script finishes", done.returncode == 0, done.returncode)
    if not WINDOWS:
        try:
            wait("the new app's page", answers, 45, 1)
        except RuntimeError:
            # `open` did not hand the hook on: started once more, with it.
            log("the app the script opened has no hook; running:", running())
            picture("opened-by-the-script")
            run("pkill", "-TERM", "-f", str(INSTALLED) + "/Contents/MacOS/")
            wait("the app to close", lambda: not running(), 30)
            run("open", INSTALLED, "--env", f"SUPERVISOR_AUTOMATION={HOOK}")
    wait("the new app's page", answers, 60, 1)
    time.sleep(5)
    picture("after")
    now = running()
    check("the old copy is gone", not set(old) & set(now), f"{old} -> {now}")
    check("one copy runs", len([p for p in now.values() if "webcam" not in p.lower()]) == 1, list(now.values()))
    check("it is today's version", version() == "1.1.0", version())
    speaks, plain = voices(), lambda name: name.split("voice/", 1)[1]
    was, has = {plain(name): digest for name, digest in heard.items()}, {plain(name): digest for name, digest in speaks.items()}
    app = {f"profiles/{path.relative_to(HERE.parents[1] / 'src-tauri/voices').parts[0]}/clips/{path.name}": hashlib.sha256(path.read_bytes()).hexdigest()[:16]
           for path in (HERE.parents[1] / "src-tauri/voices").glob("*/*.wav")}
    log("voice folders now:", [str(folder) for folder in DATA if (folder / "voice").exists()])
    of = lambda files, voice, line: {name: digest for name, digest in files.items() if f"/{voice}/clips/" in name and line in name}
    recording = hashlib.sha256((HERE.parents[1] / "src-tauri/voices/elise.wav").read_bytes()).hexdigest()[:16]
    check("Elise has her new recording", has["profiles/elise/reference.wav"] == recording != was["profiles/elise/reference.wav"])
    check("rewritten and generated: the user's audio, byte for byte", of(has, "elise", "gentle_come_on_back") == of(was, "elise", "gentle_come_on_back") != {}, of(has, "elise", "gentle_come_on_back"))
    check("rewritten and not generated: no audio", of(has, "elise", "gentle_itll_keep") == {} != of(was, "elise", "gentle_itll_keep"), of(has, "elise", "gentle_itll_keep"))
    mine = ("gentle_come_on_back.wav", "gentle_itll_keep.wav")
    check("Derek doesn't say the old words either", not any(of(has, "derek", name) for name in mine) and all(of(was, "derek", name) for name in mine))
    rest = {name: digest for name, digest in app.items() if not name.endswith(mine)}
    wrong = [name for name, digest in rest.items() if has.get(name) != digest]
    check("every line not rewritten has today's take", len(rest) == 104 and not wrong, wrong or len(rest))
    check("there is no other audio", {name for name in has if "/clips/" in name} == set(rest) | set(of(was, "elise", "gentle_come_on_back")))
    after = stored("after")
    check("the saved lines are unchanged", after["settings"]["voice.phrase_library"] == before["settings"]["voice.phrase_library"], after["settings"]["voice.phrase_library"])

    rows = """const rows = () => Object.fromEntries([...document.querySelectorAll('[data-action="open-phrase-editor"]')].map((edit) => {
      const row = edit.closest('.line-row'); return [row.textContent.replace(/\\s+/g, ' ').trim(), !!row.querySelector('[data-action="play-clip"]')]; }));"""
    lines = js("document.querySelector('[data-tab=\"settings\"]').click(); await wait(800); document.querySelector('[data-action=\"open-voice-settings\"]').click(); await wait(1500);" + rows + "return rows()")
    picture("page-voice")
    log("rows:", json.dumps(lines, ensure_ascii=False))
    row = lambda words: next((text, plays) for text, plays in lines.items() if words in text)
    check("the page: generated, it can be played", row("Back to the essay, please.")[1] and "Not generated" not in row("Back to the essay, please.")[0])
    check("the page: not generated, and says so", not row("The essay will not write itself.")[1] and "Not generated" in row("The essay will not write itself.")[0])
    check("the page: the untouched line can be played", row("Okay, that's enough, back we go.")[1])
    played = js("document.querySelector('[data-action=\"open-phrase-editor\"]'); const edit = [...document.querySelectorAll('[data-action=\"open-phrase-editor\"]')].find((e) => e.closest('.line-row').textContent.includes('Back to the essay')); const button = (edit.closest('.line-row')).querySelector('[data-action=\"play-clip\"]');"
                "const audio = new Audio(window.__TAURI_INTERNALS__.convertFileSrc(button.dataset.clipPath)); return await new Promise((done) => { audio.onloadedmetadata = () => done(audio.duration); audio.onerror = () => done(0); })")
    check("and its audio opens in the page", played > 0.5, played)

    # The next start changes nothing.
    run(INSTALLED / "supervisor.exe", "--quit")
    wait("the app to close", lambda: not running(), 30)
    subprocess.Popen([INSTALLED / "supervisor.exe"], env=environment)
    wait("the new app's page", answers, 60, 1)
    time.sleep(5)
    check("the next start changes no voice file", voices() == speaks)
    run(INSTALLED / "supervisor.exe", "--quit")
    wait("the app to close", lambda: not running(), 30)
except Exception as error:
    check("the test ran to its end", False, repr(error))
    picture("stopped")
finally:
    for folder in DATA:
        if (folder / "log.txt").exists():
            shutil.copy(folder / "log.txt", OUT / "app-log.txt")
finish("today")
