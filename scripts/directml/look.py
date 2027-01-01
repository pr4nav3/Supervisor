"""Testing only, on GitHub's Windows. Does the DirectML.dll we ship connect anywhere, or hand events to Windows?
look.py <work folder> <DirectML.dll> <onnxruntime.dll> <onnxruntime_pybind11_state.pyd>   (plain.exe, model.exe and model.onnx are in the work folder)"""
import os, sys
if os.environ.get("GITHUB_ACTIONS") != "true":
    sys.exit("Only for a throwaway hosted machine: it starts trace sessions.")
import collections, ctypes, hashlib, json, re, struct, subprocess, time, uuid
from ctypes import wintypes as w
from pathlib import Path
import pefile

work, libraries = Path(sys.argv[1]).resolve(), [Path(p) for p in sys.argv[2:]]
GROUP = uuid.UUID("4f50731a-89cf-4782-b3e0-dce8c90476ba")  # TraceLoggingOptionMicrosoftTelemetry puts a provider in it
TELEMETRY = {0x0000200000000000: "TELEMETRY", 0x0000400000000000: "MEASURES", 0x0000800000000000: "CRITICAL_DATA"}
NETWORK = re.compile(r"winhttp|wininet|ws2_32|wsock32|dnsapi|urlmon|websocket|iphlpapi|webio|rasapi|httpapi|mswsock|rpcrt4|bits", re.I)
WATCH = {"Kernel-Network": "7dd42a49-5329-4832-8dfd-43d979153a88", "Winsock-AFD": "e53c6823-7bb8-44bb-90dc-3f86090d48a6", "DNS-Client": "1c95126e-7eea-49a9-a3fe-a378b03ddb4d"}


def run(*command):
    done = subprocess.run(command, capture_output=True, text=True, errors="replace")
    return (done.stdout + done.stderr).strip()


def tracelogging(data):
    """The providers and events a library declares: the block TraceLoggingProvider.h lays down in it."""
    providers, events, kinds = {}, [], collections.Counter()
    for found in re.finditer(b"ETW0", data):
        if data[found.start() + 8:found.start() + 16] != struct.pack("<Q", 0xBB8A052B88040E86):
            continue
        at = found.start() + 16
        while at < len(data) and data[at] != 1:
            kind = data[at]; kinds[kind] += 1
            if kind == 0:
                at += 1
            elif kind == 4:
                size = struct.unpack_from("<H", data, at + 17)[0]; rest = data[at + 19:at + 17 + size]
                name, _, traits = rest.partition(b"\0")
                providers[str(uuid.UUID(bytes_le=data[at + 1:at + 17]))] = {"name": name.decode(errors="replace"), "in the telemetry group": GROUP.bytes_le in traits}
                at += 17 + size
            elif kind in (3, 5, 6):
                level, keyword, size = data[at + 2], struct.unpack_from("<Q", data, at + 4)[0], struct.unpack_from("<H", data, at + 12)[0]
                body = data[at + 14:at + 12 + size]; i = 0
                while i < len(body) and body[i] & 0x80: i += 1
                parts = body[i + 1:].split(b"\0")
                events.append({"name": parts[0].decode(errors="replace"), "level": level, "marked": [n for bit, n in TELEMETRY.items() if keyword & bit], "keyword": hex(keyword),
                               "fields": re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", body[i + 1 + len(parts[0]) + 1:].decode("latin-1"))})
                at += 12 + size
            else:
                kinds["unknown, stopped there"] += 1; break
    return providers, events, {str(k): v for k, v in kinds.items() if k != 0}


def reading(path):
    data = path.read_bytes(); pe = pefile.PE(str(path))
    imports = {e.dll.decode(): [i.name.decode() for i in e.imports if i.name] for e in getattr(pe, "DIRECTORY_ENTRY_IMPORT", [])}
    delayed = {e.dll.decode(): [i.name.decode() for i in e.imports if i.name] for e in getattr(pe, "DIRECTORY_ENTRY_DELAY_IMPORT", [])}
    words = {m.decode() for m in re.findall(rb"[\x20-\x7e]{5,}", data)} | {m.decode("utf-16le") for m in re.findall(rb"(?:[\x20-\x7e]\0){5,}", data)}
    providers, events, kinds = tracelogging(data)
    version = next((e.entries.get(b"FileVersion", b"").decode() for block in getattr(pe, "FileInfo", []) for info in block if info.Key == b"StringFileInfo" for e in info.StringTable), "")
    calls = {f for names in [*imports.values(), *delayed.values()] for f in names}
    return {"file": str(path), "version": version, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "imports": sorted(imports), "delay-loaded": sorted(delayed),
            "network libraries among them": [d for d in [*imports, *delayed] if NETWORK.search(d)],
            "can load by name": sorted(f for f in calls if re.match(r"(LoadLibrary|LdrLoad|GetProcAddress|GetModuleHandle)", f)),
            "event and registry calls": sorted(f for f in calls if re.match(r"(Event|Reg|Trace)", f)),
            "library names in its text": sorted({m for s in words for m in re.findall(r"[\w.-]+\.(?:dll|exe)\b", s, re.I)}),
            "addresses in its text": sorted({m for s in words for m in re.findall(r"(?:https?|wss?)://[^\s\"'<>]+", s)}),
            "network words in its text": sorted(s[:160] for s in words if re.search(r"winhttp|wininet|ws2_32|dnsapi|urlmon|getaddrinfo|InternetOpen|WSAStartup", s, re.I))[:20],
            "telemetry words in its text": sorted(s[:160] for s in words if re.search(r"telemetry|diagtrack|opt.?out|DataCollection|Aria|vortex|events\.data", s, re.I))[:40],
            "has an event manifest": b"WEVT_TEMPLATE".decode().encode("utf-16le") in data, "the telemetry group's number appears": data.count(GROUP.bytes_le),
            "blocks": kinds, "providers": providers, "events": events}


advapi, psapi, kernel = ctypes.WinDLL("advapi32"), ctypes.WinDLL("psapi"), ctypes.WinDLL("kernel32")
kernel.OpenProcess.restype = w.HANDLE; psapi.EnumProcessModulesEx.argtypes = [w.HANDLE, ctypes.c_void_p, w.DWORD, ctypes.c_void_p, w.DWORD]
psapi.GetModuleFileNameExW.argtypes = [w.HANDLE, ctypes.c_void_p, w.LPWSTR, w.DWORD]


def sessions():
    """Every trace session of the machine, by number."""
    count, blocks = w.ULONG(), [ctypes.create_string_buffer(120 + 4096) for _ in range(64)]
    for block in blocks:
        struct.pack_into("<I", block, 0, len(block)); struct.pack_into("<II", block, 112, 120 + 2048, 120)
    advapi.QueryAllTracesW((ctypes.c_void_p * 64)(*[ctypes.addressof(b) for b in blocks]), 64, ctypes.byref(count))
    return {struct.unpack_from("<Q", b, 8)[0] & 0xFFFF: ctypes.wstring_at(ctypes.addressof(b) + struct.unpack_from("<I", b, 116)[0]) for b in blocks[:count.value]}


def registered(pid):
    """{provider: who listens} for every event provider this process has registered."""
    room, used = ctypes.create_string_buffer(1 << 20), w.ULONG()
    assert advapi.EnumerateTraceGuidsEx(0, None, 0, room, len(room), ctypes.byref(used)) == 0
    names, found, info = sessions(), {}, ctypes.create_string_buffer(1 << 20)
    for at in range(0, used.value, 16):
        guid = room.raw[at:at + 16]
        if advapi.EnumerateTraceGuidsEx(1, (ctypes.c_ubyte * 16).from_buffer_copy(guid), 16, info, len(info), ctypes.byref(w.ULONG())):
            continue
        count, here = struct.unpack_from("<I", info, 0)[0], 8
        for _ in range(count):
            following, enabled, owner, _flags = struct.unpack_from("<IIII", info, here)
            if owner == pid:
                found[str(uuid.UUID(bytes_le=guid))] = []
                for i in range(enabled):  # TRACE_ENABLE_INFO: on, level, -, session, properties, -, any of these keywords, all of these
                    on, level, _, logger, _, _, any_, all_ = struct.unpack_from("<IBBHIIQQ", info, here + 16 + 32 * i)
                    found[str(uuid.UUID(bytes_le=guid))].append(f"{names.get(logger, logger)} (on {on}, level {level}, any of {hex(any_)}, all of {hex(all_)})")
            here += following
            if not following:
                break
    return found


def modules(pid):
    process = kernel.OpenProcess(0x0410, False, pid); handles, used, names = (ctypes.c_void_p * 1024)(), w.DWORD(), []
    psapi.EnumProcessModulesEx(process, handles, ctypes.sizeof(handles), ctypes.byref(used), 3)
    for handle in handles[:used.value // ctypes.sizeof(ctypes.c_void_p)]:
        name = ctypes.create_unicode_buffer(1024); psapi.GetModuleFileNameExW(process, handle, name, 1024); names.append(name.value)
    kernel.CloseHandle(w.HANDLE(process)); return names


def session(name, guids, etl):
    listing = work / f"{name}.guids"; listing.write_text("".join(f"{{{g}}} 0xffffffffffffffff 0xff\n" for g in guids))
    said = run("logman", "start", name, "-pf", str(listing), "-o", str(etl), "-bs", "1024", "-nb", "64", "256", "-ets")
    if "success" not in said: print("logman:", said)


def caught(etl, pid, guids):
    xml = etl.with_suffix(".xml"); run("tracerpt", str(etl), "-o", str(xml), "-of", "XML", "-y", "-lr")
    counts, sample = collections.Counter(), {}
    text = xml.read_text(encoding="utf-8", errors="replace") if xml.exists() else ""
    for event in re.findall(r"<Event .*?</Event>", text, re.S):
        guid = (re.search(r'Guid="\{([^}]+)\}"', event) or [0, ""])[1].lower()
        if guid == WATCH["Kernel-Network"]: owner = re.search(rf'<Data Name="PID">\s*{pid}\s*<', event)
        elif guid == WATCH["Winsock-AFD"]:
            opened = re.search(r'<Data Name="ProcessId">\s*(0x[0-9a-fA-F]+|\d+)\s*<', event)  # only opening a socket names the process
            owner = opened and int(opened[1], 0) == pid
        else: owner = re.search(rf'ProcessID="{pid}"', event)
        if guid not in guids or not owner: continue
        task = (re.search(r"<Task>(.*?)</Task>", event) or [0, "?"])[1]; bits = int((re.search(r"<Keywords>(0x[0-9a-fA-F]+)", event) or [0, "0x0"])[1], 16)
        key = f"{guids[guid]} | {task} | {'+'.join(n for b, n in TELEMETRY.items() if bits & b) or 'not marked'}"
        counts[key] += 1; sample.setdefault(key, re.sub(r"\s+", " ", event)[:1500])
    return dict(counts), sample


def one(number, command, guids, listen=True, seconds=45):
    etl = work / f"{number}.etl"
    if listen: session("dml-look", guids, etl)
    time.sleep(2)
    with open(work / f"{number}.txt", "w") as said:
        child = subprocess.Popen([str(c) for c in command], cwd=work, stdout=said, stderr=subprocess.STDOUT)
        time.sleep(25); alive = child.poll() is None
        who, loaded = (registered(child.pid), modules(child.pid)) if alive else ({}, [])
        sockets = [line for line in run("netstat", "-ano").splitlines() if line.split()[-1:] == [str(child.pid)]]
        child.wait(180)
    time.sleep(2)
    if listen: run("logman", "stop", "dml-look", "-ets")
    counts, sample = caught(etl, child.pid, guids) if listen else ({}, {})
    return {"run": number, "command": " ".join(map(str, command)), "listening": listen, "ended with": child.returncode, "said": (work / f"{number}.txt").read_text(errors="replace").splitlines()[-6:],
            "alive when looked at": alive, "registered": who, "network libraries loaded": [m for m in loaded if NETWORK.search(Path(m).name)], "loaded": loaded, "open connections": sockets, "events": counts, "samples": sample}


report = {"system": run("cmd", "/c", "ver"), "read": [reading(p) for p in libraries]}
for r in report["read"]:
    print(json.dumps({k: v for k, v in r.items() if k != "events"}, indent=1)); print("events declared:", len(r["events"]), "marked:", sum(bool(e["marked"]) for e in r["events"]))
    for e in r["events"][:80]: print("  ", e["name"], e["level"], e["keyword"], e["marked"], e["fields"][:30])
guids = {g: n for n, g in WATCH.items()} | {g: p["name"] for r in report["read"] for g, p in r["providers"].items()}
plain, model = [work / "plain.exe", "35"], [work / "model.exe", "35", work / "model.onnx"]
worker = lambda how: [sys.executable, Path(__file__).with_name("worker.py"), "35", work / "model.onnx", how]
first, with_it = one("0-plain", plain, guids), one("1-model", model, guids)
# What the model's process registers and the plain one does not, whether or not the reading named it.
unknown = {g: "unnamed " + g for g in with_it["registered"] if g not in first["registered"] and g not in guids}
guids |= unknown
report["runs"] = [first, with_it, one("2-connect", [*plain, "connect"], guids), one("3-model", model, guids), one("4-model", model, guids), one("5-model, nobody of ours listening", model, guids, listen=False),
                  one("6-worker quiet", worker("quiet"), guids), one("7-worker quiet, nobody of ours listening", worker("quiet"), guids, listen=False), one("8-worker loud, nobody of ours listening", worker("loud"), guids, listen=False)]
report["registered only with the model"] = {g: guids.get(g, "?") for g in with_it["registered"] if g not in first["registered"]}
print("registered only with the model:", json.dumps(report["registered only with the model"], indent=1))
for r in report["runs"]:
    print(json.dumps({k: v for k, v in r.items() if k not in ("loaded", "samples", "registered")}, indent=1))
    print("DirectML.dll loaded:", [m for m in r["loaded"] if m.lower().endswith("directml.dll")], "registered:", [guids[g] for g in r["registered"] if g in guids and "unnamed" not in guids[g]])
    print("listened to by sessions:", {guids.get(g, g): s for g, s in r["registered"].items() if s and (g in guids)})
print("loaded only with the model:", sorted({Path(m).name.lower() for m in with_it["loaded"]} - {Path(m).name.lower() for m in first["loaded"]}))
for key, text in with_it["samples"].items(): print("SAMPLE", key, text)
print("all sessions:", sessions())
print("setting:", run("reg", "query", r"HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\DataCollection"), run("reg", "query", r"HKLM\SOFTWARE\Policies\Microsoft\Windows\DataCollection"))
print("autologger:", run("reg", "query", r"HKLM\SYSTEM\CurrentControlSet\Control\WMI\Autologger\Diagtrack-Listener", "/v", "Start"))
print("DiagTrack at start:", run("sc", "qc", "DiagTrack"))
print("sessions:", run("logman", "query", "-ets")); print("DiagTrack:", run("sc", "query", "DiagTrack"))
(work / "directml.json").write_text(json.dumps(report, indent=1))
connect = report["runs"][2]
if not any("Winsock" in k or "Network" in k for k in connect["events"]): sys.exit("The control's own connection was not seen, so silence proves nothing.")
if not any("ONNXRuntime" in k for k in with_it["events"]): sys.exit("onnxruntime's known events were not seen, so silence proves nothing.")
