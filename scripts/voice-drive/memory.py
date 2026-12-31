"""Free and total memory, counted the way the app counts it (available_ram_bytes in voice.rs and macos.rs)."""

import os
import re
import subprocess
import sys
import time

NEED_FREE, NEED_TOTAL = 4 << 30, 7 << 30


def out(*command):
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def memory():
    if sys.platform == "win32":
        free, total = out("powershell", "-NoProfile", "-Command",
                          "$o=Get-CimInstance Win32_OperatingSystem; $o.FreePhysicalMemory; $o.TotalVisibleMemorySize").split()
        return int(free) * 1024, int(total) * 1024
    stats = out("vm_stat")
    page = int(re.search(r"page size of (\d+)", stats)[1])
    pages = {name: int(count) for name, count in re.findall(r"Pages (\w+):\s+(\d+)", stats)}
    # vm_stat's "free" already leaves the speculative pages out, as the app does.
    return (pages["free"] + pages["inactive"]) * page, int(out("sysctl", "-n", "hw.memsize"))


if __name__ == "__main__":
    # A machine that has just started is still busy, so the best of three over a minute counts.
    readings = [memory()]
    while readings[-1][0] < NEED_FREE and len(readings) < 3:
        time.sleep(30)
        readings.append(memory())
    free, total = max(readings)
    enough = free >= NEED_FREE and total >= NEED_TOTAL
    if "GITHUB_OUTPUT" in os.environ:
        with open(os.environ["GITHUB_OUTPUT"], "a") as file:
            file.write(f"enough={str(enough).lower()}\n")
    print(f"free {free / 2**30:.2f} GB, in total {total / 2**30:.2f} GB: {'enough' if enough else 'NOT enough'} for the app's 4 and 7")
    if sys.platform == "darwin":
        print(out("vm_stat"))
