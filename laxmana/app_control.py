"""See and use the buttons and fields inside other programs' windows.

Acts on the computer and checks no approval, so only gate.py and desktop.py may import it. prepare_* run
before the user is asked: they find the exact window and turn the request into the text the user approves.
"""

import ctypes
import json
import re
import shutil
import threading
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

import psutil

from . import executor
from .executor import _run, shell_argv
from .paths import Blocked

BROWSERS = re.compile(r"(google[- ])?(chrome|msedge|microsoft[- ]edge|firefox|brave|opera|vivaldi|arc|chromium|librewolf|safari|epiphany|zen)"
                      r"(\.exe|[- ]browser|-stable|-esr|-bin)?")
# Terminals could stop the training run and run commands without showing them. Password managers are private.
# Claude's own window has approval buttons that only the user should press.
OFF_LIMITS = re.compile(
    r"(windowsterminal|cmd|powershell|powershell_ise|pwsh|conhost|openconsole|wsl|wslhost|bash|mintty|alacritty|"
    r"wezterm-gui|putty|[\w-]*terminal[\w-]*|konsole|yakuake|xterm|urxvt.*|rxvt.*|st|foot|footclient|kitty|ghostty|tilix|"
    r"terminator|terminology|guake|tilda|ptyxis.*|kgx|iterm.*|warp|sh|zsh|fish|dash|tmux.*|python[\w.]*|py|uv|claude|"
    r"1password|bitwarden|seahorse|kwalletmanager.*|kwalletd.*|gcr-prompter|pinentry.*|polkit-.*|keychain access|passwords|securityagent|"
    r"keepass|keepassxc|lastpass|dashlane|nordpass|protonpass|proton pass|credentialuibroker|consent|"
    r"sechealthui|securityhealth.*|"
    r"code|code - insiders|code-insiders|code-oss|codium|zed|zed-editor|cursor|windsurf|vscodium|idea64|pycharm64|studio64|devenv)(\.exe)?")  # these have terminals inside
OWN_PAGE = r"^laxmana\b"  # every title of the page begins like this, which tests/test_page_look.py checks


@dataclass
class Window:
    handle: int
    pid: int
    title: str
    program: str

    @property
    def off_limits(self) -> bool:
        name = self.program.lower()
        return not name or bool(OFF_LIMITS.fullmatch(name)) or bool(re.match(OWN_PAGE, self.title, re.I))

    @property
    def id(self) -> str:
        return f"{self.handle}:{self.pid}"


def _store_app_pid(handle: int) -> int:
    """Settings, Calculator and other Store-style apps sit inside a shared frame. This finds the app itself."""
    user32, found = ctypes.windll.user32, []

    def look(child, _):
        name, pid = ctypes.create_unicode_buffer(64), wintypes.DWORD()
        user32.GetClassNameW(wintypes.HWND(child), name, 64)
        if name.value == "Windows.UI.Core.CoreWindow":
            user32.GetWindowThreadProcessId(wintypes.HWND(child), ctypes.byref(pid))
            found.append(pid.value)
        return True
    user32.EnumChildWindows(wintypes.HWND(handle), ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(look), 0)
    return found[0] if found else 0


def _describe(handle: int) -> Window:
    if executor.OS == "Windows":
        user32, pid, buf = ctypes.windll.user32, wintypes.DWORD(), ctypes.create_unicode_buffer(512)
        user32.GetWindowThreadProcessId(wintypes.HWND(handle), ctypes.byref(pid))
        user32.GetWindowTextW(wintypes.HWND(handle), buf, 512)
        number, title = pid.value, buf.value
    else:
        def ask(what):
            return _run(["xdotool", what, str(handle)], 5, threading.Event()).get("stdout", "")
        title, text = ask("getwindowname"), ask("getwindowpid")
        number = int(text) if text.isdigit() else 0
    try:
        program = psutil.Process(number).name() if number else ""
        if program.lower() == "applicationframehost.exe":
            inside = _store_app_pid(handle)
            program = psutil.Process(inside).name() if inside else ""  # unknown, so off limits
    except psutil.Error:
        program = ""
    return Window(handle, number, title, program)


def open_windows() -> list[Window]:
    if executor.OS == "Windows":
        user32, found = ctypes.windll.user32, []

        def look(handle, _):
            if user32.IsWindowVisible(wintypes.HWND(handle)) and user32.GetWindowTextLengthW(wintypes.HWND(handle)):
                found.append(handle)
            return True
        user32.EnumWindows(ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(look), 0)
    elif executor.OS == "Linux":
        if not shutil.which("xdotool"):
            raise Blocked("xdotool is not installed (it needs X11, not Wayland)")
        r = _run(["xdotool", "search", "--onlyvisible", "--name", "."], 5, threading.Event())
        found = [int(x) for x in r.get("stdout", "").split() if x.isdigit()]
    else:
        raise Blocked("working inside other apps is not supported on macOS yet")
    return [w for w in map(_describe, found) if w.title]


def front_window() -> Window | None:
    if executor.OS == "Windows":
        get = ctypes.windll.user32.GetForegroundWindow
        get.restype = wintypes.HWND
        handle = get()
    else:
        text = _run(["xdotool", "getactivewindow"], 5, threading.Event()).get("stdout", "")
        handle = int(text) if text.isdigit() else 0
    return _describe(handle) if handle else None


def find_window(wanted: str) -> Window:
    """Exactly one window, or a reason why not. The reasons never tell the model other windows' titles."""
    want = wanted.strip().lower()
    if len(want) < 3:
        raise Blocked("window must be at least 3 letters of the window's title")
    windows = open_windows()
    found = [w for w in windows if w.title.lower() == want] or [w for w in windows if want in w.title.lower()]
    if not found:
        raise Blocked("no open window has that title")
    if len(found) > 1:
        raise Blocked(f"{len(found)} windows match; use more of the title")
    if found[0].off_limits:
        raise Blocked("that window is off limits")
    return found[0]


def recheck(args) -> Window:
    """The approved window, unless it closed or shows something else since the user approved."""
    handle, pid = map(int, args["window id"].split(":"))
    now = _describe(handle)
    if now.pid != pid or now.title != args["window title"] or now.off_limits:
        raise Blocked("the window changed after you were asked, so nothing was done")
    return now


def prepare_window(args) -> dict:
    w = find_window(args["window"])
    return {"window title": w.title, "program": w.program, "window id": w.id}


def _windows_only():
    if executor.OS != "Windows":
        raise Blocked("reading and using controls inside apps works only on Windows for now")


def prepare_read(args) -> dict:
    _windows_only()
    return prepare_window(args)


# Steps

ACTIONS = {"click": "Click", "set_text": "Replace the text in", "turn_on": "Turn on", "turn_off": "Turn off",
           "select": "Select", "expand": "Open", "collapse": "Close", "show": "Point at"}
STEPS_SCHEMA = {"type": "array", "minItems": 1, "maxItems": 10, "items": {
    "type": "object", "additionalProperties": False, "required": ["do", "type", "name"], "properties": {
        "do": {"type": "string", "enum": list(ACTIONS),
               "description": "For a check box or switch use turn_on or turn_off, never click, which could flip it the wrong way"},
        "type": {"type": "string", "description": "Control type exactly as read_window gave it, e.g. Button"},
        "name": {"type": "string", "description": "Control name exactly as read_window gave it"},
        "id": {"type": "string", "description": "Control id, if several controls look the same"},
        "text": {"type": "string", "description": "New text for set_text, or a short note for show"}}}}


def parse_steps(text: str) -> list[dict]:
    try:
        steps = json.loads(text)
    except ValueError:
        raise Blocked("steps must be a list") from None
    if not isinstance(steps, list) or not 1 <= len(steps) <= 10:
        raise Blocked("steps must be a list of 1 to 10 steps")
    for n, s in enumerate(steps, 1):
        if (not isinstance(s, dict) or set(s) - {"do", "type", "name", "id", "text"} or not {"do", "type", "name"} <= set(s)
                or not all(isinstance(v, str) for v in s.values()) or s["do"] not in ACTIONS):
            raise Blocked(f"step {n} is not valid")
        if ("text" in s) != (s["do"] == "set_text") and not (s["do"] == "show"):
            raise Blocked(f"step {n}: text belongs to set_text or show")
        if s["do"] == "click" and s["type"].strip().lower() == "checkbox":
            raise Blocked(f"step {n}: use turn_on or turn_off for a check box, not click")
        if not s["name"] and not s.get("id"):
            raise Blocked(f"step {n} needs a name or an id")
        if s["do"] == "show" and len(s.get("text", "")) > 80:
            raise Blocked(f"step {n}: the note is too long")
    return steps


def plain_steps(steps: list[dict]) -> str:
    """What the user reads before approving. Built from the same data that runs."""
    def quote(t):
        return json.dumps(t, ensure_ascii=False)
    lines = []
    for n, s in enumerate(steps, 1):
        line = f"{n}. {ACTIONS[s['do']]} {s['type']} {quote(s['name'])}"
        if "id" in s:
            line += f" (id {quote(s['id'])})"
        if "text" in s:
            line += (" with " if s["do"] == "set_text" else ", saying ") + quote(s["text"])
        lines.append(line)
    return "\n".join(lines)


def prepare_steps(args) -> dict:
    _windows_only()
    return {"will do": plain_steps(parse_steps(args["steps"])), **prepare_window(args)}


def _helper(args, steps: list[dict], cancel) -> dict:
    target = recheck(args)
    source = Path(__file__).with_name("uia.cs")
    script = ("$ErrorActionPreference='Stop';$refs='UIAutomationClient','UIAutomationTypes','WindowsBase','System.Windows.Forms',"
              "'System.Drawing','System.Web.Extensions','System.Core';"
              f"Add-Type -ReferencedAssemblies $refs -TypeDefinition ([IO.File]::ReadAllText('{str(source).replace(chr(39), chr(39) * 2)}'));"
              "[LaxmanaUia]::Run([Console]::In.ReadToEnd())")
    request = json.dumps({"handle": target.handle, "pid": target.pid, "blocked_title": OWN_PAGE, "steps": steps})
    r = _run(shell_argv("Windows", script), 90, cancel, data=request.encode("ascii"))
    lines = []
    for line in r.get("stdout", "").splitlines():
        try:
            lines.append(json.loads(line))
        except ValueError:
            pass
    done = [x for x in lines if x.get("done")]
    out = {"ok": len(done) == len(steps)}
    if steps:
        out["steps_done"] = f"{len(done)} of {len(steps)}"
    for x in lines:
        if "error" in x:
            out["error"] = f"stopped at step {x['step']}: {x['error']}"
        if "note" in x:
            out["note"] = x["note"]
        if "controls" in x:
            out["controls"] = "\n".join(x["controls"]) or "this app does not describe its controls"
        if "window_error" in x:
            out["window"] = x["window_error"]
    if "note" in r:  # the user pressed Stop, sent a new message, or it took too long
        out |= {"ok": False, "error": r["note"]}
    elif not lines:
        out |= {"ok": False, "error": "the window could not be read", "detail": r.get("stderr", "")[:500]}
    elif not steps and "controls" not in out:
        out["ok"] = False
    if not out["ok"] and "error" not in out:
        out |= {"error": out.get("window", "the helper stopped unexpectedly"), "detail": r.get("stderr", "")[:500]}
    return out


def list_windows(args, settings, cancel):
    windows = open_windows()
    return {"ok": True, "windows": [f"{w.title} ({w.program})" for w in windows if not w.off_limits]}


def read_window(args, settings, cancel):
    return _helper(args, [], cancel)


def do_steps(args, settings, cancel):
    pid = int(args["window id"].split(":")[1])
    before = {w.handle for w in open_windows()}
    result = _helper(args, parse_steps(args["steps"]), cancel)
    new = [w.title for w in open_windows() if w.pid == pid and w.handle not in before and not w.off_limits]
    return {**result, "new_windows": new} if new else result
