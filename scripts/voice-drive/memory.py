"""Free and total memory, counted the way the app counts it (voice.rs and macos.rs)."""

import re
import subprocess
import sys


def out(*command):
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def mac_pages():
    """vm_stat's counts, in bytes, by its own names without "Pages" and quotes."""
    stats = out("vm_stat")
    page = int(re.search(r"page size of (\d+)", stats)[1])
    return page, {name.removeprefix("Pages "): int(count) * page for name, count in re.findall(r'^"?([\w -]+?)"?:\s+(\d+)\.', stats, re.M)}


def droppable(pages):
    # vm_stat's "free" already leaves the speculative pages out; the file-backed ones hold them.
    return pages["free"] + pages["File-backed pages"] + pages["purgeable"]


def memory():
    """(free + inactive, or what Windows calls available; the machine's total)"""
    if sys.platform == "win32":
        free, total = out("powershell", "-NoProfile", "-Command",
                          "$o=Get-CimInstance Win32_OperatingSystem; $o.FreePhysicalMemory; $o.TotalVisibleMemorySize").split()
        return int(free) * 1024, int(total) * 1024
    _, pages = mac_pages()
    return pages["free"] + pages["inactive"], int(out("sysctl", "-n", "hw.memsize"))


if __name__ == "__main__":
    free, total = memory()
    print(f"available {free / 2**30:.2f} GB, in total {total / 2**30:.2f} GB")
    if sys.platform == "darwin":
        _, pages = mac_pages()
        print(f"droppable {droppable(pages) / 2**30:.2f} GB")
        print(out("vm_stat"))
