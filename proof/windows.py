"""Test only. On a throwaway hosted Windows: does the worker's onnxruntime write its events, and is anyone collecting them?
windows.py <1.0 root> <before root> <after root> <out>"""
import ctypes, json, os, re, struct, subprocess, sys, time, uuid
from ctypes import wintypes as w
from pathlib import Path
if os.environ.get("GITHUB_ACTIONS") != "true":
    sys.exit("Only for a throwaway hosted machine: it starts trace sessions.")
sys.path.insert(0, str(Path(__file__).parent))
from telemetry_names import CI
PROVIDER = uuid.UUID("3a26b1ff-7484-7484-7484-15261f42614d")   # Microsoft.ML.ONNXRuntime, windows/telemetry.cc
GROUP = uuid.UUID("4f50731a-89cf-4782-b3e0-dce8c90476ba")      # what TraceLoggingOptionMicrosoftTelemetry puts it in
OUT = Path(sys.argv[4]); OUT.mkdir(parents=True, exist_ok=True)
advapi = ctypes.WinDLL("advapi32")


def run(*command):
    done = subprocess.run(command, capture_output=True, text=True, errors="replace")
    return (done.stdout + done.stderr).strip()


def sessions():
    """Every trace session of the machine, by number."""
    room, count, n = 120 + 4096, w.ULONG(), 64
    blocks = [ctypes.create_string_buffer(room) for _ in range(n)]
    for block in blocks:
        struct.pack_into("<I", block, 0, room); struct.pack_into("<II", block, 112, 120 + 2048, 120)
    pointers = (ctypes.c_void_p * n)(*[ctypes.addressof(b) for b in blocks])
    error = advapi.QueryAllTracesW(pointers, n, ctypes.byref(count))
    names = {}
    for block in blocks[:count.value]:
        name = ctypes.wstring_at(ctypes.addressof(block) + struct.unpack_from("<I", block, 116)[0])
        names[struct.unpack_from("<Q", block, 8)[0] & 0xFFFF] = name
    return names if not error else {"error": error}


def listeners(guid, kind, pids=None):
    """[(process, [(session, level, keyword)])] that have this provider, from EnumerateTraceGuidsEx."""
    inside, room, used = (ctypes.c_ubyte * 16).from_buffer_copy(guid.bytes_le), ctypes.create_string_buffer(1 << 18), w.ULONG()
    error = advapi.EnumerateTraceGuidsEx(kind, inside, 16, room, len(room), ctypes.byref(used))
    if error:
        return f"error {error}"
    if kind != 1:
        return room.raw[:used.value].hex()
    names, found = sessions(), []
    instances, at = struct.unpack_from("<I", room, 0)[0], 8
    for _ in range(instances):
        following, enabled, pid, flags = struct.unpack_from("<IIII", room, at)
        who = []
        for i in range(enabled):
            on, level, _, logger, prop, _, any_, all_ = struct.unpack_from("<IBBHIIQQ", room, at + 16 + 32 * i)
            who.append({"session": names.get(logger, logger), "on": on, "level": level, "keyword": hex(any_)})
        if pids is None or pid in pids:
            found.append({"pid": pid, "listening": who})
        at += following
        if not following:
            break
    return found


def events(etl, pid):
    xml = etl.with_suffix(".xml")
    run("tracerpt", str(etl), "-o", str(xml), "-of", "XML", "-y", "-lr")
    text = xml.read_text(encoding="utf-8", errors="replace") if xml.exists() else ""
    mine = [e for e in re.findall(r"<Event .*?</Event>", text, re.S) if re.search(rf'ProcessID="{pid}"', e) and str(PROVIDER) in e.lower()]
    raw = etl.read_bytes() if etl.exists() else b""
    return {"events of this process": len(mine), "tasks": sorted(set(re.findall(r"<Task>(.*?)</Task>", " ".join(mine)))),
            "names in the raw file": {n: raw.count(n.encode()) for n in ("ProcessInfo", "SessionCreationStart", "SessionCreation", "RuntimePerf", "EvaluationStart")},
            "sample": mine[:1]}


def trace(number, go):
    etl = OUT / f"{number}.etl"
    if go:
        return run("logman", "start", "ort-proof", "-p", "{" + str(PROVIDER) + "}", "0xffffffffffffffff", "0xff", "-o", str(etl), "-ets")
    run("logman", "stop", "ort-proof", "-ets")
    return etl


def one(number, build, root, when, seconds=45):
    """when: 'none' our own session never runs; 'first' it runs before the worker starts; 'later' it starts while the worker runs."""
    env = {k: v for k, v in os.environ.items() if k.upper() not in CI and not k.upper().startswith(("GITHUB_", "RUNNER_", "ACTIONS_"))}
    env |= {"PYTHONUNBUFFERED": "1", "ORT_LOG_SEVERITY_LEVEL": "3"}
    if when == "first":
        trace(number, True)
    command = [f"{root}/worker/supervisor-webcam-worker.exe", "--models", f"{root}/models", "--fps", "2", "--device", "cpu", "--camera", "0"]
    child = subprocess.Popen(command, cwd=root, env=env, stdout=open(OUT / f"{number}.txt", "w"), stderr=subprocess.STDOUT)
    time.sleep(20)
    if when == "later":
        trace(number, True)
    who = listeners(PROVIDER, 1, {child.pid})
    connections = set()
    for _ in range(seconds // 5):
        time.sleep(5)
        connections |= {line.split()[2] for line in run("netstat", "-ano").splitlines() if line.split()[-1:] == [str(child.pid)] and len(line.split()) > 3}
    alive = child.poll() is None
    child.kill(); child.wait()
    result = {"run": number, "build": build, "our session": when, "pid": child.pid, "still running at the end": alive, "who listens to this process": who,
              "its connections": sorted(connections), "detections": (OUT / f"{number}.txt").read_text(errors="replace").count('"detected": true')}
    if when != "none":
        result |= events(trace(number, False), child.pid)
    print(json.dumps(result, indent=1), flush=True)
    return result


v1, before, after = sys.argv[1:4]
report = {"system": run("cmd", "/c", "ver"), "DiagTrack": run("sc", "query", "DiagTrack"), "its start": run("sc", "qc", "DiagTrack"),
          "policy": run("reg", "query", r"HKLM\SOFTWARE\Policies\Microsoft\Windows\DataCollection"), "setting": run("reg", "query", r"HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\DataCollection"),
          "sessions": sessions(), "the group's listeners, raw": listeners(GROUP, 2), "DiagTrack's session": run("logman", "query", "Diagtrack-Listener", "-ets")[:6000]}
print(json.dumps(report, indent=1))
trace(0, True); time.sleep(20)
report["control: our session with no worker"] = events(trace(0, False), 0)
plan = [("1.0", v1, "none"), ("1.0", v1, "first"), ("after", after, "first"), ("before", before, "first"), ("after", after, "later"), ("1.0", v1, "later"),
        ("after", after, "first"), ("before", before, "first"), ("1.0", v1, "first"), ("after", after, "later"), ("after", after, "none")]
report["runs"] = [one(i + 1, *step) for i, step in enumerate(plan)]
(OUT / "windows.json").write_text(json.dumps(report, indent=1))
# A control that must show: without the change the events are there.
if not all(r["events of this process"] or any(r["names in the raw file"].values()) for r in report["runs"] if r["build"] != "after" and r["our session"] == "first"):
    sys.exit("The events did not show up without the change either, so silence with it would prove nothing.")
