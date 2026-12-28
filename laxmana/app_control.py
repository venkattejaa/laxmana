"""See and use the buttons and fields inside other programs' windows.

Acts on the computer and checks no approval, so only gate.py and desktop.py may import it. prepare_* run
before the user is asked: they find the exact window and turn the request into the text the user approves.
Windows does this through uia.cs, a Mac through noca.py.
"""

import ctypes
import json
import re
import shutil
import threading
from ctypes import wintypes
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import psutil

from . import executor, noca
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
# On a Mac an app is known by its bundle id, because its name can be in any language. macOS shows its own questions, such as
# "allow this app?", in many small programs of Apple's, so of Apple's only these ordinary apps can be used.
APPLE_FINE = re.compile(
    r"com\.apple\.(textedit|notes|reminders|safari|safaritechnologypreview|mail|ical|music|tv|podcasts|ibooksx|(iwork\.)?(pages|numbers|keynote)|"
    r"finder|preview|photos|maps|calculator|addressbook|mobilesms|facetime|freeform|stickies|weather|stocks|voicememos|journal|quicktimeplayerx|"
    r"dictionary|clock|news|imovieapp|garageband\d*|translate|chess|fontbook|digital ?color ?meter|grapher)")
MAC_OFF_LIMITS = re.compile(
    r"(app\.laxmana|com\.anthropic|com\.openai\.codex|com\.googlecode\.iterm2|dev\.warp|com\.mitchellh\.ghostty|net\.kovidgoyal\.kitty|"
    r"(org|io)\.alacritty|com\.github\.wez|org\.wezfurlong|co\.zeit\.hyper|org\.tabby|com\.electerm|com\.termius|com\.panic\.prompt|"
    r"com\.microsoft\.(vscode|powershell)|com\.vscodium|com\.visualstudio|com\.todesktop|com\.exafunction|dev\.zed|com\.jetbrains|"
    r"com\.google\.android\.studio|org\.python|com\.1password|com\.agilebits|com\.bitwarden|com\.lastpass|com\.dashlane|"
    r"org\.keepassxc|com\.keepassium|me\.proton\.pass|com\.nordpass|com\.nordsec\.nordpass|in\.sinew|com\.callpod|"
    r"com\.markmcguill\.strongbox)([.\-].*)?")


@dataclass
class Window:
    handle: int | str  # a number, or on a Mac the name that the helper gave it
    pid: int
    title: str
    program: str
    bundle: str = ""  # only on a Mac

    @property
    def off_limits(self) -> bool:
        name = self.program.lower()
        if not name or OFF_LIMITS.fullmatch(name):
            return True
        if executor.OS == "Darwin":
            bundle = self.bundle.lower()
            if not bundle or MAC_OFF_LIMITS.fullmatch(bundle) or (bundle.startswith("com.apple.") and not APPLE_FINE.fullmatch(bundle)):
                return True
            return bool(re.search(r"\blaxmana\b", self.title, re.I))  # Safari puts the name of a profile before the page's title
        return bool(re.match(OWN_PAGE, self.title, re.I))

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


def _mac_windows() -> list[Window]:
    return [Window(r["root_id"], r.get("pid", 0), r.get("title", ""), r.get("app_name", ""), r.get("bundle_id", ""))
            for r in noca.helper.windows()]


def _describe(handle: int | str) -> Window:
    if executor.OS == "Darwin":
        return next((w for w in _mac_windows() if w.handle == handle), Window(handle, 0, "", ""))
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
    if executor.OS == "Darwin":
        return [w for w in _mac_windows() if w.title]
    if executor.OS == "Windows":
        user32, found = ctypes.windll.user32, []

        def look(handle, _):
            if user32.IsWindowVisible(wintypes.HWND(handle)) and user32.GetWindowTextLengthW(wintypes.HWND(handle)):
                found.append(handle)
            return True
        user32.EnumWindows(ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(look), 0)
    else:
        if not shutil.which("xdotool"):
            raise Blocked("xdotool is not installed (it needs X11, not Wayland)")
        r = _run(["xdotool", "search", "--onlyvisible", "--name", "."], 5, threading.Event())
        found = [int(x) for x in r.get("stdout", "").split() if x.isdigit()]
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
    handle, pid = args["window id"].rsplit(":", 1)
    now = _describe(handle if executor.OS == "Darwin" else int(handle))
    if now.pid != int(pid) or now.title != args["window title"] or now.off_limits:
        raise Blocked("the window changed after you were asked, so nothing was done")
    return now


def prepare_window(args) -> dict:
    w = find_window(args["window"])
    if executor.OS == "Darwin" and _describe(w.handle).pid != w.pid:
        # Some apps give all their windows the same identifier. The helper then names them anew each time, and could mix them up.
        raise Blocked("macOS can't tell that window from another one of the same app. The user can close or minimize the other one first")
    return {"window title": w.title, "program": w.program, "window id": w.id}


def prepare_list(args) -> dict:
    """Says that it can't be done before the user is asked, not after."""
    if executor.OS == "Darwin":
        noca.helper.windows()
    return {}


def _not_on_linux():
    if executor.OS == "Linux":
        raise Blocked("reading and using controls inside apps works only on Windows and Mac for now")


def prepare_read(args) -> dict:
    _not_on_linux()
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
    _not_on_linux()
    steps = parse_steps(args["steps"])
    if executor.OS == "Darwin" and any(s["do"] == "show" for s in steps):
        raise Blocked("pointing at things works only on Windows. Say in words where it is")
    return {"will do": plain_steps(steps), **prepare_window(args)}


# On a Mac

SHOWN = {"button", "checkbox", "combobox", "textbox", "text", "link", "menu_item", "radio_button", "row", "cell", "tree_item", "slider",
         "spinbutton", "heading"}
WAYS = {"click": "press", "turn_on": "press", "turn_off": "press"}  # the others have the same name in NOCA
CANT = {"click": "it can't be clicked this way", "set_text": "its text can't be set this way", "select": "it can't be selected",
        "expand": "it does not open or close", "collapse": "it does not open or close"}


def _mac_look(target: Window, same_title: bool) -> noca.Look:
    """What the window shows now. The same look is then used to act, so the title that is checked here is the right one."""
    look = noca.helper.look(target.handle)
    if same_title and look.title != target.title[:512].strip():
        raise Blocked("the window changed after you were asked, so nothing was done")
    # A browser can show two pages side by side, and then names the window after only one of them. So each page counts, and the button
    # that says yes counts too, whatever the page is called.
    pages = [c.name for c in look.controls if c.type in ("web_area", "document")]
    if (not look.title or any(c.type == "button" and c.name.lower() == "allow once" for c in look.controls)
            or any(Window(target.handle, target.pid, title, target.program, target.bundle).off_limits for title in [look.title, *pages])):
        raise Blocked("the window now shows something off limits")
    return look


def _mac_lines(look: noca.Look) -> str:
    lines = []
    for c in look.controls:
        if c.type not in SHOWN or not (c.name or c.id or c.value):
            continue
        if len(lines) == 200:
            lines.append("(more controls not shown)")
            break
        line = f"{c.type} {json.dumps(c.name, ensure_ascii=False)}"
        if c.id:
            line += f" id={json.dumps(c.id)}"
        if c.password:
            line += " [password box, hidden]"
        if c.type == "checkbox":
            line += {True: " [on]", False: " [off]", None: " [partly on]"}[c.on]
        line += " [selected]" * c.selected + {True: " [expanded]", False: " [collapsed]", None: ""}[c.open] + " [disabled]" * c.disabled
        if c.value and c.value != c.name:
            line += " = " + json.dumps(c.value if len(c.value) <= 3000 else c.value[:3000] + "...", ensure_ascii=False)
        lines.append(line)
    return "\n".join(lines) or "this app does not describe its controls"


def _mac_find(look: noca.Look, step: dict) -> list[noca.Control]:
    return [c for c in look.controls if (c.type, c.name, c.id) == (step["type"], step["name"], step.get("id", ""))]


def _mac_step(target: Window, step: dict, first: bool, cancel) -> str | None:
    """Does one step. Returns why not, or None when it is done."""
    for _ in range(10):  # the last step may still be changing the window
        look = _mac_look(target, first)
        if (found := _mac_find(look, step)) or cancel.wait(0.3):
            break
    if cancel.is_set():
        return "stopped by user"
    if look.cut:
        return "the window has too much in it to be sure which control is meant"
    if len(found) != 1:
        return f"{len(found)} controls match, and on a Mac they can't be told apart" if found else "that control was not found"
    control, do = found[0], step["do"]
    if control.unclear:
        return "the control's name is too long to be sure that it is the right one"
    if control.disabled:
        return "it is disabled"
    if do == "set_text" and control.password:
        return "it is a password box"
    way = WAYS.get(do, do)
    if do in ("turn_on", "turn_off"):
        if control.type != "checkbox":
            return "it is not a switch"
        if control.on is None:
            return "it is only partly on, so a click could do either"
        if control.on == (do == "turn_on"):
            return None
    if do in ("expand", "collapse") and control.open == (do == "expand"):
        return None
    if (do == "select" and control.type == "radio_button") or (do == "expand" and control.type == "combobox" and "expand" not in control.ways):
        way = "press"
    if way not in control.ways:
        return CANT.get(do, CANT["click"])
    if problem := noca.helper.act(look, control, way, step["text"] if do == "set_text" else None):
        return problem
    if do in ("turn_on", "turn_off"):
        for _ in range(5):
            cancel.wait(0.2)
            now = _mac_find(_mac_look(target, False), step)
            if len(now) == 1 and now[0].on == (do == "turn_on"):
                return None
        return "it did not change"
    return None


def _on_mac(args, steps: list[dict], cancel) -> dict:
    target, done, problem = recheck(args), 0, None
    for step in steps:
        try:
            problem = "stopped by user" if cancel.is_set() else _mac_step(target, step, not done, cancel)
        except Blocked as e:
            problem = str(e)
        if problem:
            break
        done += 1
        cancel.wait(0.3)
    out = {"ok": done == len(steps)}
    if steps:
        out["steps_done"] = f"{done} of {len(steps)}"
    if problem:
        out["error"] = f"stopped at step {done + 1}: {problem}"
    try:
        look = _mac_look(target, not done)
        out["controls"] = _mac_lines(look) + ("\n(the window has more in it than this)" if look.cut else "")
    except Blocked as e:
        out |= {"window": str(e)} if steps else {"ok": False, "error": str(e)}
    return out


def mac_apps(do: str = "") -> dict:
    """For the owner's page, never for the model: gets, checks or removes the helper that a Mac needs for this."""
    helper = noca.helper
    if do and not noca.possible():
        raise Blocked("this works only on Macs with Apple silicon (M1 or newer)")
    if do == "on":
        helper.turn_on()
    elif do == "off":
        helper.turn_off()
    elif do == "again":
        helper.stop()
    elif do in ("show", "settings"):
        r = _run(["open", "-R", str(helper.program)] if do == "show" else ["open", noca.SETTINGS], 20, threading.Event())
        if not r["ok"]:
            raise Blocked("macOS could not open it")
    return helper.state()


def mac_possible() -> bool:
    return noca.possible()


def close():
    """When Laxmana ends."""
    noca.helper.close()


# On Windows

def _helper(args, steps: list[dict], cancel) -> dict:
    if executor.OS == "Darwin":
        return _on_mac(args, steps, cancel)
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
    handle, pid = args["window id"].rsplit(":", 1)
    before = open_windows()
    result = _helper(args, parse_steps(args["steps"]), cancel)
    after = [w for w in open_windows() if w.pid == int(pid) and w.handle not in {b.handle for b in before} and not w.off_limits]
    if executor.OS == "Darwin":  # there, a window that was open all the time can get a new handle, see prepare_window
        new = list((Counter(w.title for w in after) - Counter(w.title for w in before if str(w.handle) != handle)).elements())
    else:
        new = [w.title for w in after]
    return {**result, "new_windows": new} if new else result
