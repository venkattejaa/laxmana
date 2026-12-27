"""Starts programs and changes files, on Windows, Linux and macOS. desktop.py is the only other module that acts.

Nothing here checks for approval. Only Gate.dispatch() may call either (tests/test_static.py enforces this).
The *_argv functions only build command lines, so every system's version can be tested on any system.
"""

import base64
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import psutil

from . import paths, textfiles, web_pages

OS = platform.system()  # Windows, Linux or Darwin (macOS)
SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASS|CREDENTIAL", re.I)
# Closing these could stop the training run, the desktop or Laxmana itself.
NEVER_CLOSE = re.compile(
    r"(python[\w.]*|pwsh|powershell|bash|zsh|sh|fish|dash|uv|uvicorn|explorer|csrss|wininit|winlogon|lsass|svchost|services|dwm|"
    r"init|systemd.*|launchd|loginwindow|windowserver|windowmanager|systemuiserver|controlcenter|finder|dock|"
    r"gnome-shell|gnome-session.*|plasmashell|kwin.*|ksmserver|xorg|xwayland|mutter.*|cinnamon.*|xfwm4|xfce4-session|xfce4-panel|"
    r"sway|hyprland|cosmic-.*|gdm.*|sddm.*|lightdm.*|dbus-.*|pipewire.*|wireplumber|pulseaudio)(\.exe)?")


# Command lines for each system

def _encode(script: str) -> str:
    return base64.b64encode(script.encode("utf-16-le")).decode()


def shell_argv(system: str, command: str) -> list[str]:
    if system == "Windows":
        setup = "$ProgressPreference='SilentlyContinue';[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
        return ["powershell.exe", "-NoProfile", "-NonInteractive", "-OutputFormat", "Text",
                "-EncodedCommand", _encode(setup + command)]
    return ["/bin/sh", "-c", command]


def admin_argv(system: str, command: str) -> list[str]:
    """The system shows its own admin prompt. No password is stored or passed."""
    if system == "Windows":
        return shell_argv(system, "$p = Start-Process powershell.exe -Verb RunAs -Wait -PassThru -ArgumentList "
                                  f"'-NoProfile','-EncodedCommand','{_encode(command)}'; exit $p.ExitCode")
    if system == "Darwin":
        # The word "run" ends osascript's own options, so a command starting with -e can't become AppleScript.
        return ["osascript", "-e", "on run argv", "-e",
                "do shell script (item 2 of argv) with administrator privileges", "-e", "end run", "run", command]
    return ["pkexec", "/bin/sh", "-c", command]


def lock_argv(system: str) -> list[str]:
    return {"Windows": ["rundll32.exe", "user32.dll,LockWorkStation"],
            "Darwin": ["pmset", "displaysleepnow"]}.get(system, ["loginctl", "lock-session"])


def shell_name() -> str:
    return "Windows PowerShell 5.1" if OS == "Windows" else "POSIX sh"


def system_name() -> str:
    return "macOS" if OS == "Darwin" else f"{OS} {platform.release()}"


# Running programs

def _kill_tree(proc: subprocess.Popen):
    if OS == "Windows":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # the program leads its own process group
        except (ProcessLookupError, PermissionError):
            pass


def _surroundings() -> dict:
    """How every program is started: without secrets in its environment, and in its own process group."""
    env = {k: v for k, v in os.environ.items() if not SECRET_ENV.search(k)}
    env.setdefault("PYTHONUNBUFFERED", "1")  # so a stopped Python program has shown how far it was
    if OS == "Darwin" and not any(env.get(k) for k in ("LC_ALL", "LC_CTYPE", "LANG")):
        env["LC_CTYPE"] = "UTF-8"  # or the Mac clipboard programs garble Telugu and other scripts
    extra = {"creationflags": subprocess.CREATE_NO_WINDOW} if OS == "Windows" else {"start_new_session": True}
    return {"cwd": Path.home(), "env": env, **extra}


def _start(argv: list[str]) -> dict:
    """For opening things. What was opened may keep running, so it is never waited for or ended."""
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                **_surroundings())
    except FileNotFoundError:
        return {"ok": False, "error": f"{argv[0]} is not installed on this computer"}
    try:
        code = proc.wait(5)
    except subprocess.TimeoutExpired:  # it became the app
        threading.Thread(target=proc.wait, daemon=True).start()
        return {"ok": True}
    return {"ok": True} if code == 0 else {"ok": False, "error": f"{argv[0]} could not open it (code {code})"}


class _Output(threading.Thread):
    """Reads what a program prints. Keeps the start and the end, so endless output can't fill the memory."""
    KEEP = 500_000  # bytes of each

    def __init__(self, stream):
        super().__init__(daemon=True)
        self.stream, self.first, self.last, self.lost = stream, bytearray(), bytearray(), 0
        self.start()

    def run(self):
        with self.stream:
            while data := self.stream.read1(65536):
                room = self.KEEP - len(self.first)
                self.first += data[:room]
                self.last += data[room:]
                if (extra := len(self.last) - self.KEEP) > 0:
                    self.lost += extra
                    del self.last[:extra]

    def text(self) -> str:
        parts = [self.first, self.last] if self.lost else [self.first + self.last]
        return f"\n[... {self.lost:,} bytes left out ...]\n".join(p.decode("utf-8", "replace") for p in parts).strip()


def _send(stream, data: bytes):
    try:
        with stream:
            stream.write(data)
    except OSError:
        pass  # it ended without reading everything


def _ended(proc: subprocess.Popen, output: list[_Output], seconds: float) -> bool:
    """Waits until the program has ended and all it printed was read, but not longer than this."""
    end = time.monotonic() + seconds
    for o in output:
        o.join(max(0, end - time.monotonic()))
    try:
        proc.wait(max(0, end - time.monotonic()))
    except subprocess.TimeoutExpired:
        return False
    return not any(o.is_alive() for o in output)


def _run(argv: list[str], timeout: float, cancel: threading.Event, data: bytes | None = None, quiet: bool = False) -> dict:
    """data is sent to the program's input. quiet ignores its output."""
    try:
        out_to = subprocess.DEVNULL if quiet else subprocess.PIPE
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL if data is None else subprocess.PIPE,
                                stdout=out_to, stderr=out_to, **_surroundings())
    except FileNotFoundError:
        return {"ok": False, "error": f"{argv[0]} is not installed on this computer"}
    output = [] if quiet else [_Output(proc.stdout), _Output(proc.stderr)]
    if data is not None:
        threading.Thread(target=_send, args=[proc.stdin, data], daemon=True).start()
    deadline, note = time.monotonic() + timeout, ""
    while not _ended(proc, output, 0.25):
        if cancel.is_set() or time.monotonic() > deadline:
            note = "stopped by user" if cancel.is_set() else f"stopped after {timeout:.0f}s"
            _kill_tree(proc)
            _ended(proc, output, 3)
            break
    out, err = [o.text() for o in output] or ("", "")
    result = {"ok": proc.returncode == 0 and not note, "exit_code": proc.returncode, "stdout": out, "stderr": err}
    if note:
        result["note"] = note
    return result


def run_command(args, settings, cancel):
    return _run(shell_argv(OS, args["command"]), settings.command_seconds, cancel)


def run_admin(args, settings, cancel):
    result = _run(admin_argv(OS, args["command"]), settings.command_seconds, cancel)
    if "note" in result:
        # We can stop waiting, but a normal process may not end an administrator one.
        result["ok"] = False
        result["note"] = "Laxmana stopped waiting. The admin command may still be running; check it yourself."
    elif OS == "Windows":
        result["note"] = "ran in a separate admin window; its output is not captured"
    return result


def run_python(args, settings, cancel):
    fd, name = tempfile.mkstemp(suffix=".py", prefix="laxmana_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(args["code"])
        return _run([sys.executable, "-I", "-u", "-X", "utf8", name], settings.command_seconds, cancel)
    finally:
        os.unlink(name)


def run_custom(args, settings, cancel):
    """A tool from data/tools.json. The gate already fixed the exact program and arguments the user approved."""
    argv = json.loads(args["will run"])
    program = shutil.which(argv[0])
    if not program:
        return {"ok": False, "error": f"{argv[0]} is not installed on this computer"}
    if program.lower().endswith((".bat", ".cmd")):
        # Windows re-reads these through cmd.exe, so an argument could turn into a second command.
        return {"ok": False, "error": "batch files can't be custom tools"}
    return _run([program, *argv[1:]], settings.command_seconds, cancel)


# Files

def _target(args, settings) -> Path:
    """The file, unless it changed since the user saw what would happen to it."""
    path = paths.resolve(args["path"], settings, write=True)  # checked again at the moment of writing
    if path.is_dir():
        raise paths.Blocked("that is a folder")
    if "file version" in args and textfiles.version(path) != args["file version"]:
        raise paths.Blocked("the file changed after you were asked, so nothing was done")
    return path


def _replace(path: Path, raw: bytes, settings) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = _to_trash(path, settings, "replaced", copy=True) if path.exists() else None
    path.write_bytes(raw)
    return {"ok": True, "path": str(path), "old_version": str(backup) if backup else None}


def write_file(args, settings, cancel):
    path = _target(args, settings)
    return _replace(path, textfiles.encode(*textfiles.whole(path, args["content"])), settings)


def edit_file(args, settings, cancel):
    path = _target(args, settings)
    _, after, encoding = textfiles.edited(path, args["old"], args["new"])
    return _replace(path, textfiles.encode(after, encoding), settings)


def restore_file(args, settings, cancel):
    path = _target(args, settings)
    raw = (settings.data_dir / "trash" / args["copy"]).read_bytes()  # the exact copy the user approved
    return _replace(path, raw, settings)


def delete_file(args, settings, cancel):
    path = paths.resolve(args["path"], settings, write=True)
    if not path.exists():
        return {"ok": False, "error": "not found"}
    if path.is_dir():
        return {"ok": False, "error": "only single files can be deleted"}
    return {"ok": True, "moved_to": str(_to_trash(path, settings, "deleted"))}


def _to_trash(path: Path, settings, why: str, copy: bool = False) -> Path:
    trash = settings.data_dir / "trash"
    trash.mkdir(parents=True, exist_ok=True)
    target = trash / f"{time.time_ns()}_{path.name}"
    (shutil.copy2 if copy else shutil.move)(str(path), str(target))
    with open(trash / "index.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"saved": target.name, "path": str(path), "at": time.strftime("%Y-%m-%d %H:%M:%S"), "why": why}) + "\n")
    return target


# Apps

def _installed_apps() -> dict[str, tuple[str, str]]:
    """lower-case name -> (name, what to open)"""
    found = {}
    if OS == "Windows":
        for var in ("APPDATA", "PROGRAMDATA"):
            menu = Path(os.environ.get(var, "")) / r"Microsoft\Windows\Start Menu\Programs"
            if var in os.environ and menu.exists():
                found |= {p.stem.lower(): (p.stem, str(p)) for p in menu.rglob("*.lnk")}
    elif OS == "Darwin":
        for folder in (Path("/System/Applications"), Path("/Applications"), Path.home() / "Applications"):
            found |= {p.stem.lower(): (p.stem, str(p)) for p in [*folder.glob("*.app"), *folder.glob("*/*.app")]}
    else:
        shared = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
        for base in [*shared.split(":"), "/var/lib/flatpak/exports/share", str(Path.home() / ".local/share")]:
            for p in (Path(base) / "applications").glob("*.desktop"):
                m = re.search(r"^Name=(.+)$", p.read_text(encoding="utf-8", errors="replace"), re.M)
                if m:
                    found[m.group(1).strip().lower()] = (m.group(1).strip(), p.stem)
    return found


def _open(target: str) -> dict:
    if OS == "Windows":
        os.startfile(target)
        return {"ok": True}
    return _start(["open" if OS == "Darwin" else "xdg-open", target])


def open_app(args, settings, cancel):
    want, apps = args["name"].strip().lower(), _installed_apps()
    if want not in apps:
        return {"ok": False, "error": "no installed app with that exact name",
                "similar": sorted(shown for key, (shown, _) in apps.items() if want in key)[:10]}
    name, target = apps[want]
    result = _start(["gtk-launch", target]) if OS == "Linux" else _open(target)
    return {**result, "app": name}


def close_app(args, settings, cancel):
    """Asks the program to close, so it can still offer to save."""
    name = args["process"].strip().lower()
    if not re.fullmatch(r"\w[\w .\-]*", name) or NEVER_CLOSE.fullmatch(name):
        return {"ok": False, "error": "that process may not be closed"}
    if OS == "Windows":
        return _run(["taskkill", "/IM", name if name.endswith(".exe") else name + ".exe"], 15, cancel)
    me, closed = psutil.Process().username(), 0
    for p in psutil.process_iter(["name", "username"]):
        if (p.info["name"] or "").lower() == name and p.info["username"] == me:
            try:
                p.terminate()
                closed += 1
            except psutil.Error:
                pass
    return {"ok": closed > 0, "closed": closed}


def open_url(args, settings, cancel):
    if problem := web_pages.check_link(args):  # the browser is started with this text, so it must be a link and nothing more
        return {"ok": False, "error": problem}
    return _open(args["url"])


def play_media(args, settings, cancel):
    url = web_pages.find_video(args["search"], cancel)
    return {**_open(url), "opened": url}


def lock_screen(args, settings, cancel):
    result = _run(lock_argv(OS), 10, cancel)
    if OS == "Darwin" and result["ok"]:
        result["note"] = "the screen was turned off; it is locked only if this Mac asks for a password straight away"
    return result
