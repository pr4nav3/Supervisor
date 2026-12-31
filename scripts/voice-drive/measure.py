"""Runs the voice engine by itself, without the app or its memory limit, and measures it.

    python measure.py get FOLDER                      the engine and its model, from the public release
    python measure.py run FOLDER OUT_DIR NAME [GB [idle|used [APP]]]
                                                      three lines, one request each, as the app asks for them

With a number of GB, that much memory is held by another program meanwhile, as open apps would: left
alone (idle) or written to every second (used). With APP, Supervisor is open beside the engine.
A round is stopped at macOS's critical pressure.
On the Mac the machine and the engine are read once a second into OUT_DIR/NAME.csv. An engine that
dies is a result, not a fault of the run: it is written down and the exit code stays 0.
"""

import array
import csv
import ctypes
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
import wave
import zipfile
from pathlib import Path

from memory import droppable, mac_pages, memory

MAC = sys.platform == "darwin"
GB = 2**30
REPO = Path(__file__).resolve().parents[2]
RELEASE = "https://github.com/pr4nav3/Supervisor/releases/download/voice-runtime"
LINE_LIMIT = 15 * 60


def out(*command):
    return subprocess.run(command, capture_output=True, text=True).stdout


def fetch(url, target, sha256):
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    with urllib.request.urlopen(url, timeout=120) as answer, open(target, "wb") as file:
        while block := answer.read(1 << 20):
            file.write(block)
            digest.update(block)
    if digest.hexdigest() != sha256:
        sys.exit(f"{target.name} is not the file the app would accept")
    print("have", target.name, target.stat().st_size, flush=True)


def get(folder):
    with urllib.request.urlopen(f"{RELEASE}/voice-runtime-manifest.json", timeout=60) as answer:
        manifest = json.load(answer)
    wanted = "macos-arm64" if MAC else "windows-x64"
    engine = next(entry for entry in manifest["runtimes"] if entry["target"] == wanted)
    fetch(engine["url"], folder / "engine.zip", engine["sha256"])
    if MAC:
        subprocess.run(["ditto", "-x", "-k", folder / "engine.zip", folder / "engine"], check=True)
    else:
        zipfile.ZipFile(folder / "engine.zip").extractall(folder / "engine")
    (folder / "engine.zip").unlink()
    source = (REPO / "src-tauri/src/voice.rs").read_text(encoding="utf-8")
    files = re.findall(r'ModelFile \{\s*path: "([^"]+)",\s*bytes: [\d_]+,\s*sha256: "([0-9a-f]{64})"', source)
    for path, sha256 in files:
        fetch(f"{RELEASE}/chatterbox-nano-{path}", folder / "model" / path, sha256)


def machine():
    """What the Mac says about its memory now, in bytes, and the three ways of counting what is available."""
    page, pages = mac_pages()
    level = out("sysctl", "-n", "kern.memorystatus_level").strip()
    pressure = out("sysctl", "-n", "kern.memorystatus_vm_pressure_level").strip()
    swap = re.search(r"used = ([\d.]+)M", out("sysctl", "-n", "vm.swapusage"))
    asked = re.search(r"free percentage: (\d+)", out("memory_pressure", "-Q"))
    return {
        "today_free_inactive": pages["free"] + pages["inactive"],
        "free_purgeable_cached": droppable(pages),
        # 0 as long as the file-backed pages hold the speculative ones, which is why vm_stat's "free" goes with them.
        "pages_unaccounted": (pages["File-backed pages"] + pages["Anonymous pages"]
                              - pages["active"] - pages["inactive"] - pages["speculative"] - pages["throttled"]) // page,
        "kernel_level_percent": int(level or -1),
        "memory_pressure_percent": int(asked[1]) if asked else -1,
        "pressure": int(pressure or -1),
        "swap_used": int(float(swap[1]) * 2**20) if swap else -1,
        "compressor": pages["occupied by compressor"],
        "swapouts": pages["Swapouts"] // page,
        "anonymous": pages["Anonymous pages"],
        "wired": pages["wired down"],
    }


def programs_memory(*find):
    """(now, resident, highest ever) of the programs pgrep finds; the first is Activity Monitor's number."""
    library = ctypes.CDLL("/usr/lib/libproc.dylib")
    totals = [0, 0, 0]
    for pid in out("pgrep", *find).split():
        usage = (ctypes.c_uint64 * 64)()
        if library.proc_pid_rusage(int(pid), 4, ctypes.byref(usage)) == 0:
            # rusage_info_v4: a 16-byte id, then 64-bit numbers.
            for place, index in enumerate((7, 6, 28)):
                totals[place] += usage[2 + index]
    return totals


def sound(path):
    with wave.open(str(path)) as file:
        rate, channels, width, frames = file.getframerate(), file.getnchannels(), file.getsampwidth(), file.getnframes()
        samples = array.array("h", file.readframes(frames))[::channels]
    step = rate // 50
    loud = [math.sqrt(sum(x * x for x in samples[i:i + step]) / step) > 32768 * 10 ** (-45 / 20)
            for i in range(0, len(samples) - step, step)]
    seconds, peak = len(samples) / rate, 20 * math.log10(max(max(map(abs, samples), default=0), 1) / 32768)
    voiced = sum(loud) / max(len(loud), 1)
    good = width == 2 and len(samples) == frames and 0.7 < seconds < 15 and peak > -20 and voiced > 0.3
    return good, f"{seconds:.2f} s, peak {peak:.1f} dBFS, sound in {voiced:.0%}"


# Random bytes, so they can't be compressed away. "used": one byte of every 4 KB is written once a second.
BALLAST = """
import os, sys, threading, time
size = int(float(sys.argv[1]) * 1024) << 20
keep = bytearray(size)
for at in range(0, size, 1 << 20):
    keep[at:at + (1 << 20)] = os.urandom(1 << 20)
def use():
    count = 0
    while True:
        count = (count + 1) % 256
        keep[::4096] = bytes([count]) * (size // 4096)
        time.sleep(1)
if sys.argv[2] == "used":
    threading.Thread(target=use, daemon=True).start()
print("held", flush=True)
sys.stdin.read()
"""


def run(folder, results, name, held=0.0, use="idle", app=None):
    results.mkdir(parents=True, exist_ok=True)
    began, rows, stage, stop, words = time.time(), [], ["before"], threading.Event(), []

    def say(*parts):
        line = f"{time.time() - began:7.1f}s  " + " ".join(map(str, parts))
        words.append(line)
        print(line, flush=True)

    def show(what):
        if not MAC:
            say(what, f"free {memory()[0] / GB:.2f} GB of {memory()[1] / GB:.2f}")
            return
        now = machine()
        say(what, " ".join(f"{key}={value / GB:.2f}GB" if value > 1 << 20 else f"{key}={value}" for key, value in now.items()))

    show("START")
    ballast = beside = None
    if app:
        beside = subprocess.Popen(["open", "-n", "-W", app] if MAC else [app])
        time.sleep(20)
        show("SUPERVISOR IS OPEN:")
        if MAC:
            say(f"Supervisor {programs_memory('-f', app + '/Contents/MacOS')[0] / GB:.2f} GB, its page {programs_memory('-f', 'com.apple.WebKit')[0] / GB:.2f} GB")
    if held:
        ballast = subprocess.Popen([sys.executable, "-c", BALLAST, str(held), use], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        ballast.stdout.readline()
        time.sleep(5)
        show(f"{held} GB {use}:")

    command = [str(folder / "engine" / ("supervisor-voice-worker" if MAC else "supervisor-voice-worker.exe")), "--serve",
               "--model-dir", str(folder / "model"), "--device", "cpu", "--cache-dir", str(folder / "cache")]
    errors = open(results / f"{name}-engine.txt", "wb")
    engine = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, text=True,
                              encoding="utf-8", start_new_session=MAC)

    def watch():
        while not stop.is_set():
            try:
                now, resident, highest = programs_memory("-g", str(engine.pid))
                rows.append({"seconds": round(time.time() - began, 1), "stage": stage[0], "engine_now": now,
                             "engine_resident": resident, "engine_highest": highest, **machine()})
                if rows[-1]["pressure"] >= 4 and engine.poll() is None:
                    say("CRITICAL PRESSURE: the round is stopped here")
                    engine.kill()
                    if ballast:
                        ballast.kill()
            except Exception as error:
                print("no reading:", error, flush=True)
            stop.wait(1)
    watcher = threading.Thread(target=watch, daemon=True)
    if MAC:
        watcher.start()

    lines = [line for line in json.loads((REPO / "scripts/starter_lines.json").read_text(encoding="utf-8"))["phrases"] if line["tone"] == "gentle"][:3]
    alive = True
    for number, line in enumerate(lines, 1):
        stage[0] = f"line {number}"
        target, asked = results / f"{name}-{number}", time.time()
        # A line that hangs is stopped; the read below then ends like a death.
        limit = threading.Timer(LINE_LIMIT, engine.kill)
        limit.start()
        try:
            engine.stdin.write(json.dumps({"op": "generate", "id": str(number), "reference": str(REPO / "src-tauri/voices/elise.wav"),
                                           "out_dir": str(target), "overwrite": True,
                                           "phrases": [{"id": line["id"], "tone": line["tone"], "text": line["text"]}]}) + "\n")
            engine.stdin.flush()
            answer = engine.stdout.readline()
        except OSError as error:
            answer = ""
            say("the engine's pipe is closed:", error)
        limit.cancel()
        took = time.time() - asked
        if not answer:
            code = engine.wait(30)
            say(f"DIED on line {number} after {took:.1f} s, exit code {code}", "(over the time limit)" if took >= LINE_LIMIT else "")
            alive = False
            break
        reply = json.loads(answer)
        if not reply["ok"]:
            say(f"REFUSED line {number} after {took:.1f} s:", reply.get("error"))
            continue
        good, detail = sound(next((target / "clips").glob("*.wav")))
        say(f"LINE {number} in {took:.1f} s,", "whole and not silent:" if good else "BAD FILE:", detail, f"| \"{line['text']}\"")
        show(f"after line {number}:")

    if alive:
        stage[0] = "at rest"
        time.sleep(30)
        if not MAC:
            say("engine now and at its highest, bytes:", out("powershell", "-NoProfile", "-Command",
                f"$p=Get-Process -Id {engine.pid}; $p.WorkingSet64; $p.PeakWorkingSet64; $p.PeakPagedMemorySize64").split())
        engine.stdin.close()
        try:
            say("the engine ended by itself, exit code", engine.wait(20))
        except subprocess.TimeoutExpired:
            engine.kill()
            say("the engine had to be stopped")
    errors.close()
    stage[0] = "after"
    time.sleep(10)
    stop.set()
    show("END")
    if ballast:
        say("the held memory's program is", "alive" if ballast.poll() is None else f"gone, exit code {ballast.returncode}")
        ballast.kill()
    if beside:
        # By its own path: this test copy and nothing else. It ends its session and exits.
        subprocess.run(["pkill", "-TERM", "-f", app + "/Contents/MacOS"] if MAC else [app, "--quit"])
        try:
            beside.wait(20)
            say("Supervisor stayed open to the end and quit when asked")
        except subprocess.TimeoutExpired:
            beside.kill()
            say("Supervisor did not quit when asked")

    if rows:
        watcher.join(10)
        with open(results / f"{name}.csv", "w", newline="", encoding="utf-8") as file:
            table = csv.DictWriter(file, rows[0].keys())
            table.writeheader()
            table.writerows(rows)
        for part in dict.fromkeys(row["stage"] for row in rows):
            some = [row for row in rows if row["stage"] == part]
            say(f"{part}: {len(some)} readings; engine up to {max(r['engine_now'] for r in some) / GB:.2f} GB, resident up to "
                f"{max(r['engine_resident'] for r in some) / GB:.2f}, last {some[-1]['engine_now'] / GB:.2f}; "
                f"today's count down to {min(r['today_free_inactive'] for r in some) / GB:.2f}; kernel level down to "
                f"{min(r['kernel_level_percent'] for r in some)} %; pressure up to {max(r['pressure'] for r in some)}; "
                f"swap up to {max(r['swap_used'] for r in some) / GB:.2f} GB")
        say(f"the engine's highest ever: {max(r['engine_highest'] for r in rows) / GB:.2f} GB")
    if MAC and not alive:
        log = out("log", "show", "--last", "20m", "--style", "compact", "--predicate",
                  'eventMessage CONTAINS[c] "jetsam" OR eventMessage CONTAINS[c] "memorystatus" OR eventMessage CONTAINS "supervisor-voice"')
        (results / f"{name}-system.txt").write_text(log[-400_000:], encoding="utf-8")
    (results / f"{name}.txt").write_text("\n".join(words) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        sys.exit("for GitHub's disposable machines only")
    if sys.argv[1] == "get":
        get(Path(sys.argv[2]).resolve())
    else:
        amount, use, app = (sys.argv[5:] + ["0", "idle", ""][len(sys.argv) - 5:])
        run(Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve(), sys.argv[4], float(amount), use, str(Path(app).resolve()) if app else None)
