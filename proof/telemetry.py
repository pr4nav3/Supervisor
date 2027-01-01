"""Test only, never for main. Watches what the webcam worker leaves on disk and whom it contacts,
on a throwaway hosted Mac. Usage: telemetry.py <plan.json> <out dir>   (needs passwordless sudo)"""
import collections, hashlib, json, os, re, shutil, signal, sqlite3, subprocess, sys, threading, time
from pathlib import Path

if os.environ.get("GITHUB_ACTIONS") != "true":
    sys.exit("Only for a throwaway hosted Mac: it clears a folder in the home folder.")

HOME = Path.home()
STORE = HOME / "Library/Application Support/Microsoft/DeveloperTools"
USED = Path("/tmp/used-before")
HOST = "events.data.microsoft.com"
NAME = re.compile(r"[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)*\.(?:com|net|org|io|ms)\b")


def on_disk():
    found = {}
    for path in sorted(STORE.rglob("*")) if STORE.exists() else []:
        if path.is_file():
            stat = path.stat()
            found[str(path.relative_to(HOME))] = {"bytes": stat.st_size, "mode": oct(stat.st_mode & 0o777)}
            if path.name == "deviceid":
                found[str(path.relative_to(HOME))]["fingerprint"] = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    for db in STORE.rglob("*.db") if STORE.exists() else []:
        # Rows are counted on a copy; what is in them is not read.
        copy = Path("/tmp/tele-copy"); shutil.rmtree(copy, ignore_errors=True); copy.mkdir()
        for extra in db.parent.glob(db.name + "*"):
            shutil.copy2(extra, copy / extra.name)
        try:
            con = sqlite3.connect(copy / db.name)
            found["rows"] = {t: con.execute(f'select count(*) from "{t}"').fetchone()[0]
                             for (t,) in con.execute("select name from sqlite_master where type='table'")}
        except sqlite3.Error as error:
            found["rows"] = str(error)
    return found


def environment(extra):
    # As the app starts it: a person's variables and the app's own two, and none of a CI machine's.
    env = {k: os.environ[k] for k in ("HOME", "USER", "LOGNAME", "TMPDIR", "SHELL", "LANG") if k in os.environ}
    return {**env, "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "PYTHONUNBUFFERED": "1", "ORT_LOG_SEVERITY_LEVEL": "3", **extra}


def family(pid):
    rows = [tuple(map(int, r.split())) for r in subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True).stdout.splitlines()]
    pids = {pid}
    while True:
        more = {p for p, parent in rows if parent in pids} - pids
        if not more:
            return pids
        pids |= more


def one(step):
    if "home" in step:
        shutil.rmtree(STORE, ignore_errors=True)
    if step.get("home") == "used":  # what one earlier run of 1.0 left, the same for every such run
        shutil.copytree(USED, STORE)
    result = {**step, "before": on_disk(), "started": time.time()}
    child = subprocess.Popen(step["command"], env=environment(step.get("env", {})), cwd=step.get("cwd"), stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, start_new_session=True)
    lines = []
    reader = threading.Thread(target=lambda: lines.extend(child.stdout), daemon=True); reader.start()
    pids, sockets, first_id = {child.pid}, set(), None
    while child.poll() is None and time.time() - result["started"] < step["seconds"]:
        pids |= family(child.pid)
        seen = subprocess.run(["lsof", "-a", "-nP", "-i", "-p", ",".join(map(str, pids)), "-Fn"], capture_output=True, text=True).stdout
        sockets |= {line[1:] for line in seen.splitlines() if line.startswith("n")}
        if first_id is None and any(STORE.rglob("deviceid")):
            first_id = round(time.time() - result["started"], 1)
        time.sleep(0.3)
    result["ended_by_itself"] = child.poll() is not None
    if child.poll() is None:
        if step["stop"] == "app":  # webcam.rs: kill -9 to the group
            os.killpg(child.pid, signal.SIGKILL)
        else:
            child.send_signal(signal.SIGINT)
            try:
                child.wait(30)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                result["clean_stop_failed"] = True
    child.wait(); reader.join(5)
    time.sleep(3)
    result.update(ended=time.time(), exit=child.returncode, pids=sorted(pids), sockets=sorted(sockets), identifier_seen_after=first_id,
                  detections=sum('"detected": true' in line for line in lines), lines=len(lines),
                  first_lines=[line.strip()[:300] for line in lines[:3]], last_line=(lines or [""])[-1].strip()[:300], after=on_disk())
    if step.get("keep"):
        shutil.copytree(STORE, USED)
    return result


def traffic(capture, results):
    """Every packet has its process (tcpdump -k). Only the watched processes' packets are kept."""
    text = subprocess.run(["sudo", "tcpdump", "-r", str(capture), "-k", "NP", "-nn", "-A", "-tt"], capture_output=True, text=True, errors="replace").stdout
    packets, current = [], None
    for line in text.splitlines():
        if re.match(r"^\d{10}\.\d+ ", line):
            current = [line, ""]; packets.append(current)
        elif current:
            current[1] += line.lower()
    for result in results:
        mine = [(h, b) for h, b in packets if result["started"] - 1 < float(h.split()[0]) < result["ended"] + 1
                and any(re.search(rf"[ (]e?proc [^:)]*:{pid}[:,)]", h) for pid in result["pids"])]
        names, peers, when = collections.Counter(), collections.Counter(), None
        for head, body in mine:
            for name in set(NAME.findall(head.lower() + " " + body)):
                names[name] += 1
                if HOST in name and when is None:
                    when = round(float(head.split()[0]) - result["started"], 1)
            size = re.search(r"length (\d+)", head)
            route = re.search(r"IP6? (\S+) > (\S+?):", head)
            if route and size:
                away = route.group(2).endswith((".443", ".53", ".80"))
                peers[("sent to " + route.group(2)) if away else ("got from " + route.group(1))] += int(size.group(1))
        result.update(packets=len(mine), names=dict(names), payload_bytes=dict(peers), microsoft_after=when)
    return packets


def record(out):
    capture = Path("/tmp/telemetry.pcapng")
    dump = subprocess.Popen(["sudo", "tcpdump", "-i", "pktap,all", "-s", "0", "-B", "65536", "-U", "-w", str(capture), "port 53 or port 443 or port 80"],
                            stdout=subprocess.DEVNULL, stderr=open(out / "tcpdump.txt", "w"))
    time.sleep(5)

    def stop():
        subprocess.run(["sudo", "pkill", "-INT", "tcpdump"]); dump.wait(30)
        print("\ntcpdump:", (out / "tcpdump.txt").read_text())
        return capture
    return stop


def main():
    plan, out = json.loads(Path(sys.argv[1]).read_text()), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    stop = record(out)
    results = []
    for step in plan:
        print("run:", step["name"], flush=True)
        results.append(one(step))
        (out / "results.json").write_text(json.dumps(results, indent=1))
    packets = traffic(stop(), results)
    (out / "packet-heads-sample.txt").write_text("\n".join(h for h, _ in packets[:40]))
    (out / "results.json").write_text(json.dumps(results, indent=1))
    for r in results:
        print(f"\n## {r['name']}\n   exit {r['exit']}, {round(r['ended'] - r['started'])} s, {r['detections']} detections, last line {r['last_line'][:120]}"
              f"\n   disk before {json.dumps(r['before'])}\n   disk after  {json.dumps(r['after'])}"
              f"\n   packets {r['packets']}, names {r['names']}, Microsoft's server first after {r['microsoft_after']} s\n   bytes {r['payload_bytes']}\n   sockets {r['sockets']}")
    controls = [r for r in results if r["name"].startswith("control that must show")]
    if not controls or not all(any(HOST in n for n in r["names"]) and r["packets"] for r in controls):
        sys.exit("The control did not show up every time, so a run where nothing was seen proves nothing.")



if __name__ == "__main__":
    main()
