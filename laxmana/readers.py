"""Read-only tools. They run without approval, but only inside allowed folders and never on secrets."""

import contextlib
import os
import re
import time
from pathlib import Path

import psutil

from . import paths, textfiles

SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", "site-packages"}
WINDOWS = os.name == "nt"
# Parts of Windows that nobody can close, in words that people and small models understand
PARTS = {"svchost": "Windows services", "MsMpEng": "Windows virus scanner", "MemCompression": "Windows memory compression",
         "dwm": "Windows desktop", "explorer": "Windows desktop", "SearchHost": "Windows search", "SearchIndexer": "Windows search",
         "vmmem": "Linux on Windows (WSL)", "vmmemWSL": "Linux on Windows (WSL)"}
PART = 11_000  # characters of a file per call; the gate would cut the middle out of anything longer than 12,000


def read_file(args, settings, store):
    path = paths.resolve(args["path"], settings)
    if not path.is_file():
        return {"ok": False, "error": f"{path.name} is a folder, not a file" if path.is_dir() else
                f"there is no file called {path.name}"}
    start = args.get("start") or "1"
    if not start.isdecimal() or int(start) < 1:
        return {"ok": False, "error": "start must be a line number"}
    if path.stat().st_size > textfiles.MAX_FILE:
        return {"ok": False, "error": "file too big to read; use search_text to find the part you need"}
    raw = path.read_bytes()
    found = textfiles.decode(raw)
    if found is None and b"\0" in raw:
        return {"ok": False, "error": "binary file"}
    # Secrets are removed before splitting, or half of a private key could get through in the second part.
    text = paths.redact(found[0] if found else raw.decode("utf-8", "replace"))
    lines = text.replace("\r\n", "\n").split("\n")
    first = int(start) - 1
    if first >= len(lines):
        return {"ok": False, "error": f"the file has only {len(lines)} lines"}
    last, size = first, 0
    while last < len(lines) and (last == first or size + len(lines[last]) < PART):
        size += len(lines[last]) + 1
        last += 1
    out = {"ok": True, "text": "\n".join(lines[first:last])}
    if first or last < len(lines):
        out["lines"] = f"{first + 1} to {last} of {len(lines)}"
    if last < len(lines):
        out["next_start"] = str(last + 1)
    return out


def list_dir(args, settings, store):
    path = paths.resolve(args["path"], settings)
    if not path.is_dir():
        return {"ok": False, "error": "not a folder"}
    items = [e.name + ("/" if e.is_dir() else "") for e in os.scandir(path) if not paths.is_secret(Path(e.name))]
    return {"ok": True, "items": sorted(items)[:300], "total": len(items)}


def search_files(args, settings, store):
    """Find files whose name contains the query. Stops after 5 seconds."""
    base = paths.resolve(args.get("path") or str(settings.roots[0]), settings)
    query, found, stop = args["query"].lower(), [], time.monotonic() + 5
    for folder, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS]
        for name in files:
            if query in name.lower():
                try:
                    found.append(str(paths.resolve(os.path.join(folder, name), settings)))
                except paths.Blocked:
                    continue
        if len(found) >= 100 or time.monotonic() > stop:
            return {"ok": True, "files": found[:100], "complete": False}
    return {"ok": True, "files": found, "complete": True}


def search_text(args, settings, store):
    """Find lines containing the query, ignoring upper and lower case. Stops after 5 seconds."""
    base = paths.resolve(args.get("path") or str(settings.roots[0]), settings)
    query, found, stop = args["query"].lower(), [], time.monotonic() + 5
    if not query.strip():
        return {"ok": False, "error": "query is empty"}
    for folder, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS]
        for name in files:
            if len(found) >= 50 or time.monotonic() > stop:
                return {"ok": True, "matches": found, "complete": False}
            try:
                path = paths.resolve(os.path.join(folder, name), settings)
                if not path.is_file() or path.stat().st_size > 1_000_000:  # reading a pipe would never end
                    continue
                raw = path.read_bytes()
            except (paths.Blocked, OSError):
                continue
            found_text = textfiles.decode(raw)
            if found_text is None and b"\0" in raw[:4096]:
                continue
            content = found_text[0] if found_text else raw.decode("utf-8", "replace")
            if query not in content.lower():
                continue
            content = paths.redact(content)  # whole, because one line of a private key doesn't look like one
            for n, line in enumerate(content.split("\n"), 1):  # numbered the same way as read_file
                if query in line.lower() and len(found) < 50:
                    found.append(f"{path}:{n}: {line.strip()[:300]}")
    return {"ok": True, "matches": found, "complete": True}


def figures() -> dict:
    """For the owner's page, not for the model."""
    return {"memory": round(psutil.virtual_memory().percent), "disk": round(psutil.disk_usage(Path.home().anchor).free / 2**30)}


def _ours() -> set[int]:
    """Laxmana's own processes: the app, its window, this server and the model inside."""
    with contextlib.suppress(psutil.Error):
        me = psutil.Process()
        above = me.parent()
        top = above if above and above.name().lower().startswith("laxmana") else me
        return {top.pid, *(p.pid for p in top.children(recursive=True))}
    return {os.getpid()}


def _programs() -> dict:
    """What runs now: a name, bytes of memory, seconds of processor time and when that was read. On Windows, the memory is what a program
    asked for, because what does not fit is on the disk, and that is what makes a computer slow."""
    found, ours = {}, _ours()
    for p in psutil.process_iter(["name", "memory_info", "cpu_times", "create_time"]):
        name, memory, times = p.info["name"], p.info["memory_info"], p.info["cpu_times"]
        if p.pid and name and memory:  # 0 is what Windows calls its idle time
            name = re.sub(r"(?i)\.exe$| Helper\b.*", "", name)
            name = "Laxmana" if p.pid in ours else re.sub(r"[^\w .+-]", "", name)[:30].strip()  # whoever made it chose the name
            found[p.pid, p.info["create_time"]] = (PARTS.get(name, name) or "?", getattr(memory, "private", memory.rss),
                                                   sum(times[:2]) if times else 0.0, time.monotonic())
    return found


def _most(amounts) -> list[tuple[str, float, int]]:
    """The six names with the most, from (name, amount) of each process."""
    total: dict[str, list] = {}
    for name, amount in amounts:
        total.setdefault(name, []).append(amount)
    return sorted(((name, sum(a), len(a)) for name, a in total.items()), key=lambda x: -x[1])[:6]


def system_info(args, settings, store):
    mem, disk, power = psutil.virtual_memory(), psutil.disk_usage(Path.home().anchor), getattr(psutil, "sensors_battery", lambda: None)()
    cpu, programs = psutil.cpu_percent(interval=0.2), _programs()
    big = [f"{name}: {size / 2**30:.1f} GB" + (f" in {n} processes" if n > 1 else "")
           for name, size, n in _most((name, size) for name, size, _, _ in programs.values())]
    asked = sum(p[1] for p in programs.values()) if WINDOWS else 0
    # The reasons are found here, because a small model gets such numbers wrong.
    why, busy = [], []
    if asked > mem.total * 1.2:
        why.append(f"Memory is short: the open programs have asked for {asked / 2**30:.0f} GB, and this computer has {mem.total / 2**30:.0f} GB. So it "
                   "keeps moving memory to the disk and back. Closing the biggest programs helps most.")
    elif mem.available < mem.total * 0.08:
        why.append(f"Memory is short: only {mem.available / 2**30:.1f} of {mem.total / 2**30:.0f} GB are free. Closing the biggest programs helps most.")
    if cpu > 60:
        later, cores = _programs(), psutil.cpu_count() or 1
        busy = [f"{name}: {share:.0f} %" for name, share, _ in _most(
            (now[0], (now[2] - programs[k][2]) / max(now[3] - programs[k][3], 0.05) / cores * 100) for k, now in later.items() if k in programs)
            if share >= 3]
        why.append(f"The processor is busy at {cpu:.0f} %.")
    if disk.free < 5 * 2**30:
        why.append(f"The disk is almost full: {disk.free / 2**30:.1f} GB are free.")
    return {"ok": True, "cpu_percent": cpu, "ram_free_gb": round(mem.available / 2**30, 1), "ram_total_gb": round(mem.total / 2**30, 1),
            "disk_free_gb": round(disk.free / 2**30, 1),
            "battery_percent": power.percent if power else None, "plugged_in": power.power_plugged if power else None,
            "why_slow": why or ["Nothing stands out right now."], "most_memory": big, **({"most_processor": busy} if busy else {})}


def remember(args, settings, store):
    fact = " ".join(paths.redact(args["fact"]).split())
    if not fact:
        return {"ok": False, "error": "nothing to save"}
    number, new = store.remember(fact)
    return {"ok": True, "id": number, "new": new}


def recall(args, settings, store):
    return {"ok": True, "facts": store.recall(args["query"], 10)}
