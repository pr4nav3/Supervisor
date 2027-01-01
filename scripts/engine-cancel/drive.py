"""TESTING BRANCH ONLY.   python drive.py JOB OUT BUILT"""
import random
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


def tab(name):
    click(f'[data-tab="{name}"]')
    time.sleep(0.3)


def skip_first_run():
    if wait("Getting started", lambda: there('[data-action="first-run-skip"]'), 6):
        picture("getting-started")
        click('[data-action="first-run-skip"]')
        time.sleep(0.4)
        check("Getting started skipped", not there('[data-action="first-run-skip"]'))


def voice_page():
    tab("settings")
    if there('[data-action="back-settings"]'):
        return
    click('[data-action="open-voice-settings"]')
    time.sleep(1)


# --- a slow line ------------------------------------------------------------------------------
# The app's downloads go through this on the way out (HTTPS_PROXY, for the test copy only). It passes
# the encrypted bytes on as they are, at most `pace[0]` bytes a second; 0 is as fast as it goes.
import hashlib, shutil, socket, threading
MB = 1_000_000
pace = [0]


def passed_on(a, b, slow):
    try:
        while data := a.recv(65536):
            b.sendall(data)
            if slow and pace[0]:
                time.sleep(len(data) / pace[0])
    except OSError:
        pass
    for end in (a, b):
        try:
            end.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def one_call(near):
    head = b""
    while b"\r\n\r\n" not in head:
        more = near.recv(4096)
        if not more:
            return
        head += more
    host, port = head.split()[1].decode().rsplit(":", 1)
    log("the app calls", host)
    far = socket.create_connection((host, int(port)), 20)
    far.settimeout(None)
    near.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
    threading.Thread(target=passed_on, args=(near, far, False), daemon=True).start()
    passed_on(far, near, True)


def slow_line():
    server = socket.create_server(("127.0.0.1", 0))
    extra_env["HTTPS_PROXY"] = f"http://127.0.0.1:{server.getsockname()[1]}"
    def serve():
        while True:
            threading.Thread(target=one_call, args=(server.accept()[0],), daemon=True).start()
    threading.Thread(target=serve, daemon=True).start()


# --- what is on disk ---------------------------------------------------------------------------
VOICE = LOCAL / IDENTIFIER / "voice"
RUNTIME, MODEL = VOICE / "runtime", VOICE / "model_packs" / "chatterbox-nano-minimal"
ENGINE_ZIP, T3, S3 = 310_795_234, 869_899_204, 1_064_875_036
SMALL = 418 + 3_878 + 470 + 456_318 + 999_186 + 169_454 + 5_695_784


def size(path):
    try:
        return path.stat().st_size
    except OSError:
        return 0


def zip_part():
    return max((size(path) for path in RUNTIME.glob("*.download.zip")), default=0)


def on_disk():
    """The engine's files: the model's one by one, the program's by folder."""
    found = {path.name: size(path) for path in MODEL.rglob("*") if path.is_file()}
    for top in RUNTIME.glob("*"):
        files = [top] if top.is_file() else [path for path in top.rglob("*") if path.is_file()]
        if files:
            found["program/" + top.name] = f"{len(files)} files, {sum(map(size, files))} bytes"
    return found


def own_voice():
    """A person's own voice and a recording, as the app keeps them; no hosted machine has a microphone."""
    starter = next(FOLDER.rglob("derek.wav"))
    mine = VOICE / "profiles" / "my-own-voice"
    (mine / "clips").mkdir(parents=True)
    shutil.copy(starter, mine / "reference.wav")
    (mine / "profile.json").write_text(json.dumps({"profile_id": "my-own-voice", "display_name": "My own voice", "tone": None}))
    (VOICE / "recordings").mkdir(exist_ok=True)
    shutil.copy(starter, VOICE / "recordings" / "recording-1.wav")


def voices():
    """Every file of the voices and the recordings, with what is in it."""
    return {path.relative_to(VOICE).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()[:12]
            for top in ("profiles", "recordings") for path in (VOICE / top).rglob("*") if path.is_file()}


# --- the popup -----------------------------------------------------------------------------------
DELETE, FETCH, CANCEL = '[data-action="ask-delete-model"]', '[data-action="download-model-pack"]', '[data-action="cancel-model-download"]'


def popup():
    if not there(FETCH):
        click('[data-action="open-model-info"]')
        wait("the voice engine's popup", lambda: there(FETCH), 5)
    time.sleep(0.8)
    return js("return document.querySelector('[data-action=\"download-model-pack\"]').closest('section').innerText").replace("\n", " / ")


def toast():
    """The toast is drawn in capitals."""
    return text(".feedback-toast").lower()


def state():
    return call("get_voice_model_download")


def shown():
    """The download popup's words, and the numbers under them, read together."""
    words, snap = js("const s = await inv('get_voice_model_download'); return [[...document.querySelectorAll('.busy-panel h2, .download-meta span')].map((e) => e.innerText), s]")
    return words, snap


def fetch():
    click(FETCH)
    wait("the download's popup", lambda: there(CANCEL), 8, 0.05)


def cancel(where):
    """Presses Cancel, then reads everything a person would see afterwards."""
    log("before Cancel:", shown()[0], "| on disk:", on_disk())
    picture(f"before-cancel-{where}")
    click(CANCEL)
    t = time.time()
    said = wait("the word that it is canceled", lambda: "canceled" in toast() and toast(), 60, 0.1)
    picture(f"canceled-{where}")
    found = on_disk()
    log(f"canceled after {time.time() - t:.1f} s: {said!r} | on disk: {found}")
    words = popup()
    log("the popup says:", words, "| Delete shows:", there(DELETE))
    picture(f"popup-after-cancel-{where}")
    check(f"Delete shows when something is on disk, and only then: {where}", there(DELETE) == bool(found), found)
    check(f"the message is true: {where}", said and ("finished parts are kept" in said) == bool(found), said)
    check(f"no half a file is left: {where}", not any(".download" in name for name in found), found)
    return found


def delete(where, before):
    popup()
    click(DELETE)
    wait("the question", lambda: there('[data-action="delete-model-files"]'), 5)
    picture(f"delete-asked-{where}")
    click('[data-action="delete-model-files"]')
    said = wait("the word that it is deleted", lambda: "deleted" in toast() and toast(), 60, 0.1)
    check(f"said as deleted: {where}", said, said or text()[:300])
    check(f"every part is gone: {where}", not on_disk(), on_disk())
    check(f"the voices and the recordings are as they were: {where}", voices() == before, f"{len(before)} files before, {len(voices())} after")
    words = popup()
    check(f"nothing left to delete in the popup: {where}", not there(DELETE) and "Parts of it" not in words, words)
    picture(f"deleted-{where}")
    check(f"the own voice is still listed: {where}", any(voice["profile_id"] == "my-own-voice" for voice in call("get_voice_backend_status")["profiles"]))


def numbers(where, total, speed):
    """Total and time left against what is really still to come at the line's speed."""
    pace[0] = speed
    fetch()
    wait("bytes to arrive", lambda: state()["phase"] == "downloading" and state()["downloaded_bytes"] > 0, 90)
    seen_totals = []
    for _ in range(4):
        time.sleep(4)
        words, snap = shown()
        left = (snap["total_bytes"] - snap["downloaded_bytes"]) / speed
        log("shown:", words, "| bytes", snap["downloaded_bytes"], "of", snap["total_bytes"], "| said", snap["eta_seconds"], f"s, really {left:.0f} s at the line's speed | step", snap["step"])
        seen_totals.append(snap["total_bytes"])
    picture(f"numbers-{where}")
    check(f"the size is what is still to come: {where}", set(seen_totals) == {total}, f"{set(seen_totals)}, should be {total}")
    check(f"the time left is right within a third: {where}", snap["eta_seconds"] and abs(snap["eta_seconds"] - left) <= max(5, left / 3), f"{snap['eta_seconds']} and {left:.0f}")


def begin_on_the_voice_page():
    slow_line()
    own_voice()
    open_app()
    skip_first_run()
    voice_page()
    picture("voice-page")
    words = popup()
    log("the popup at first:", words)
    check("nothing to delete on a fresh computer", not there(DELETE) and not on_disk(), on_disk())


def whole():
    """Waits for the whole engine."""
    pace[0] = 0
    done = wait("the whole engine", lambda: state()["phase"] == "complete", 600, 1)
    time.sleep(1.5)
    picture("whole-engine")
    check("the whole engine arrived", done and state()["model"]["installed"] and state()["runtime"]["installed"], on_disk())
    if there('[data-action="close-model-download"]'):
        click('[data-action="close-model-download"]')
    words = popup()
    log("the popup with the whole engine:", words)
    check("Installed, with Delete and Check for updates", "Installed" in words and there(DELETE) and "CHECK FOR UPDATES" in words, words)


def job_cancel():
    begin_on_the_voice_page()
    before = voices()
    log("voices and recordings:", list(before))
    # In the middle of the first part: nothing is finished yet.
    numbers("from nothing", ENGINE_ZIP + SMALL + T3 + S3, 8 * MB)
    check("the engine's program is half there", 0 < zip_part() < ENGINE_ZIP, zip_part())
    check("nothing of a half part is kept", not cancel("middle of the first part"))
    # While the finished first part is being unpacked.
    fetch()
    pace[0] = 0
    wait("unpacking", lambda: state()["step"] == "unpacking", 90, 0.05)
    cancel("unpacking")
    # In the middle of a later part: the program and the small files are finished.
    if zip_part() or not (RUNTIME / "current").exists():
        log("the program is fetched again")
    fetch()
    half = MODEL / "t3_nano_v1.download"
    wait("the big file to begin", lambda: size(half) > 0, 400, 0.05)
    pace[0] = 20 * MB
    wait("some of it", lambda: size(half) > 100 * MB, 60)
    found = cancel("middle of a later part")
    check("the finished parts are kept", "program/current" in found and "ve.safetensors" in found and "t3_nano_v1.safetensors" not in found, found)
    words = popup()
    check("the popup says that parts are here", "Parts of it are already on this computer" in words and "1.8 GB" in words, words)
    # Again from there: only what is missing counts. Then canceled after the big file has finished.
    numbers("after a cancel", T3 + S3, 20 * MB)
    pace[0] = 0
    wait("the last file to begin", lambda: size(MODEL / "s3gen_meanflow.download") > 0, 300, 0.05)
    pace[0] = 20 * MB
    found = cancel("after a finished big part")
    check("the big part is kept", found.get("t3_nano_v1.safetensors") == T3, found)
    numbers("with one file to go", S3, 20 * MB)
    cancel("one file to go")
    delete("parts", before)
    numbers("after deleting the parts", ENGINE_ZIP + SMALL + T3 + S3, 8 * MB)
    cancel("after deleting the parts")
    quit_app("canceled downloads", expect=["update check"])


def job_daily():
    begin_on_the_voice_page()
    before = voices()
    fetch()
    whole()
    quit_app("the whole engine", expect=["update check"])
    # The installed program counts as an older one, and the last check is two days old.
    install_file = next(RUNTIME.rglob("install.json"))
    record = json.loads(install_file.read_text(encoding="utf-8"))
    log("install.json:", record)
    record["archive_sha256"] = "0" * 64
    install_file.write_text(json.dumps(record), encoding="utf-8")
    (VOICE / "last-update-check").write_text(str(int(time.time()) - 2 * 86400))
    pace[0] = 2 * MB
    open_app()
    began = time.time()
    voice_page()
    log("the popup before the daily check:", popup())
    going = wait("the daily update to download by itself", lambda: zip_part() > 0 and state()["phase"] == "downloading", 300, 1)
    log(f"the daily update began within {time.time() - began:.0f} s:", state()["phase"], zip_part())
    if not check("the daily update downloads by itself", going, on_disk()):
        return
    picture("daily-update-running")
    words = popup()
    log("the popup while it runs:", words, "| Delete can be pressed:", js("return !document.querySelector('[data-action=\"ask-delete-model\"]')?.disabled"))
    held = on_disk()
    click(DELETE)
    wait("the question", lambda: there('[data-action="delete-model-files"]'), 5)
    click('[data-action="delete-model-files"]')
    said = wait("the refusal", lambda: "A download is running" in text("body") and text("body"), 10, 0.1)
    picture("delete-refused")
    log("after Delete:", text("body").replace("\n", " / ")[:900])
    check("the refusal is on the page", said, text(".notice") + " | " + text(".feedback-toast"))
    spot = js("const e = [...document.querySelectorAll('.notice, .feedback-toast')].find((e) => e.innerText.includes('A download is running')); if (!e) return null; const r = e.getBoundingClientRect(); return [r.top, r.bottom, innerHeight, e.className]")
    check("and in view without scrolling", spot and spot[0] >= 0 and spot[1] <= spot[2], spot)
    check("nothing was deleted", set(held) <= set(on_disk()), on_disk())
    # The same in the smallest window, scrolled down to where the voice engine's card is.
    click('[data-action="close-model-info"]')
    hwnd = window(MAIN)
    u.SetWindowPos(hwnd, None, 500, 120, 936, 639, 4)
    time.sleep(1)
    js("document.querySelector('[data-action=\"open-model-info\"]').scrollIntoView({ block: 'start' }); return scrollY")
    time.sleep(0.5)
    popup()
    click(DELETE)
    wait("the question", lambda: there('[data-action="delete-model-files"]'), 5)
    click('[data-action="delete-model-files"]')
    time.sleep(0.7)
    picture("delete-refused-small-window")
    check("the refusal is in view in a small window scrolled down", "a download is running" in toast() and there(".feedback-toast.is-problem"), toast())
    log("small window:", js("const e = document.querySelector('.notice'); const r = e?.getBoundingClientRect(); return { width: innerWidth, height: innerHeight, scrolled: scrollY, notice: r && [r.top, r.bottom, e.innerText], toast: document.querySelector('.feedback-toast').innerText }"))
    u.SetWindowPos(hwnd, None, 500, 120, 920, 790, 4)
    time.sleep(0.5)
    words = popup()
    log("the popup after the refusal:", words)
    click(FETCH)
    shows = wait("the popup with Cancel", lambda: there(CANCEL), 8)
    time.sleep(2)
    words, snap = shown()
    picture("check-for-updates-shows-it")
    check("Check for updates brings up the running download with Cancel", shows and snap["phase"] == "downloading", [words, snap["downloaded_bytes"], snap["total_bytes"]])
    check("its size is the program's only", snap["total_bytes"] == ENGINE_ZIP, snap["total_bytes"])
    click(CANCEL)
    said = wait("the word that it is canceled", lambda: "canceled" in toast() and toast(), 60, 0.1)
    picture("daily-update-canceled")
    log("canceled:", said, "| on disk:", on_disk())
    words = popup()
    check("the engine from before still counts as installed", "Installed" in words and "CHECK FOR UPDATES" in words and not zip_part(), words)
    delete("whole engine after the canceled update", before)
    quit_app("the daily update", expect=["update check"])


try:
    log("job", JOB, "on", shell("(Get-CimInstance Win32_OperatingSystem).Caption"))
    big_screen()
    install("1.1.0")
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
