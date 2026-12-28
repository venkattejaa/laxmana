"""Desktop tools: volume, clipboard, notifications, screenshots, typing, media keys.

Like executor.py, this acts on the computer and checks no approval, so only gate.py may import it.
"""

import base64
import ctypes
import os
import re
import shutil
import threading
import time
from ctypes import wintypes
from pathlib import Path

from . import app_control, executor
from .executor import _run, shell_argv


def _ps_text(text: str) -> str:
    """A PowerShell expression for this exact text. Encoded, so nothing in it can become code."""
    return f"[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{base64.b64encode(text.encode()).decode()}'))"


def _powershell(script: str, cancel, seconds: float = 20) -> dict:
    return _run(shell_argv("Windows", "$ErrorActionPreference='Stop';" + script), seconds, cancel)


def _linux_programs(wayland: list[list[str]], other: list[list[str]]) -> list[list[str]]:
    """The installed ones, best first. Wayland's programs are often installed but fail in an X11 session."""
    options = [*wayland, *other] if os.environ.get("WAYLAND_DISPLAY") else other
    return [o for o in options if shutil.which(o[0])] or options[-1:]


# Volume

def check_volume(args) -> str | None:
    if re.fullmatch(r"mute|unmute|up|down|100|[1-9]?[0-9]", args["change"]):
        return None
    return "change must be 0 to 100, up, down, mute or unmute"


_CORE_AUDIO = r"""
Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices;
[Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IVol { int a(); int b(); int c(); int d(); int SetLevel(float v, ref Guid g); int e(); int GetLevel(out float v);
  int f(); int h(); int i(); int j(); int SetMute([MarshalAs(UnmanagedType.Bool)] bool m, ref Guid g);
  int GetMute([MarshalAs(UnmanagedType.Bool)] out bool m); }
[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IDev { int Activate(ref Guid id, int ctx, IntPtr p, [MarshalAs(UnmanagedType.IUnknown)] out object o); }
[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IEnum { int a(); int GetDefault(int flow, int role, out IDev d); }
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class Enumerator { }
public static class Vol {
  static IVol Get() { IDev d; object o; Guid id = typeof(IVol).GUID;
    Marshal.ThrowExceptionForHR(((IEnum)(object)new Enumerator()).GetDefault(0, 1, out d));
    Marshal.ThrowExceptionForHR(d.Activate(ref id, 23, IntPtr.Zero, out o)); return (IVol)o; }
  public static int Level() { float v; Marshal.ThrowExceptionForHR(Get().GetLevel(out v)); return (int)Math.Round(v * 100); }
  public static bool Muted() { bool m; Marshal.ThrowExceptionForHR(Get().GetMute(out m)); return m; }
  public static void Set(int p) { Guid g = Guid.Empty;
    Marshal.ThrowExceptionForHR(Get().SetLevel(Math.Max(0, Math.Min(100, p)) / 100f, ref g)); }
  public static void Mute(bool m) { Guid g = Guid.Empty; Marshal.ThrowExceptionForHR(Get().SetMute(m, ref g)); }
}
'@
"""


def volume_argv(system: str, change: str) -> list[str]:
    if system == "Windows":
        action = {"mute": "[Vol]::Mute($true)", "unmute": "[Vol]::Mute($false)", "up": "[Vol]::Set([Vol]::Level()+10)",
                  "down": "[Vol]::Set([Vol]::Level()-10)"}.get(change) or f"[Vol]::Set({int(change)})"
        return shell_argv(system, f"$ErrorActionPreference='Stop';{_CORE_AUDIO}\n{action}\n"
                                  "\"volume $([Vol]::Level())%, muted: $([Vol]::Muted())\"")
    if system == "Darwin":
        now = "(output volume of (get volume settings))"
        script = {"mute": "with output muted", "unmute": "without output muted", "up": f"output volume ({now} + 10)",
                  "down": f"output volume ({now} - 10)"}.get(change) or f"output volume {int(change)}"
        return ["osascript", "-e", "set volume " + script]
    sink = "@DEFAULT_AUDIO_SINK@"
    if change in ("mute", "unmute"):
        return ["wpctl", "set-mute", sink, "1" if change == "mute" else "0"]
    return ["wpctl", "set-volume", "-l", "1.0", sink, {"up": "10%+", "down": "10%-"}.get(change) or f"{int(change)}%"]


def set_volume(args, settings, cancel):
    return _run(volume_argv(executor.OS, args["change"]), 20, cancel)


# Clipboard

def get_clipboard(args, settings, cancel):
    if executor.OS == "Windows":
        r = _powershell("Get-Clipboard -Raw", cancel)
    elif executor.OS == "Darwin":
        r = _run(["pbpaste"], 10, cancel)
    else:
        r = _run(_linux_programs([["wl-paste", "-n"]], [["xclip", "-selection", "clipboard", "-o"]])[0], 10, cancel)
    return {"ok": True, "text": r["stdout"]} if r["ok"] else r


def set_clipboard(args, settings, cancel):
    if executor.OS == "Windows":
        return _powershell(f"Set-Clipboard -Value ({_ps_text(args['text'])})", cancel)
    argv = ["pbcopy"] if executor.OS == "Darwin" else _linux_programs([["wl-copy"]], [["xclip", "-selection", "clipboard"]])[0]
    # The Linux programs stay running to own the clipboard, so their output can't be waited for.
    return _run(argv, 10, cancel, data=args["text"].encode(), quiet=True)


# Notifications

def notify_argv(system: str, title: str, message: str) -> list[str]:
    if system == "Windows":
        app = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
        return shell_argv(system, "$ErrorActionPreference='Stop';"
            "$m=[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime];"
            "$x=$m::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
            "$t=$x.GetElementsByTagName('text');"
            f"$null=$t.Item(0).AppendChild($x.CreateTextNode({_ps_text(title)}));"
            f"$null=$t.Item(1).AppendChild($x.CreateTextNode({_ps_text(message)}));"
            f"$m::CreateToastNotifier('{app}').Show([Windows.UI.Notifications.ToastNotification]::new($x))")
    if system == "Darwin":
        # The word "show" ends osascript's own options, so a title like -e can't turn the message into AppleScript.
        return ["osascript", "-e", "on run argv", "-e",
                "display notification (item 3 of argv) with title (item 2 of argv)", "-e", "end run", "show", title, message]
    return ["notify-send", "--", title, message]


def notify(args, settings, cancel):
    return _run(notify_argv(executor.OS, args["title"], args["message"]), 15, cancel)


# Timers and reminders: the gate saves them, waits, then calls notify()

UNITS = {"s": 1, "m": 60, "h": 3600}


def timer_seconds(text: str) -> int:
    """10 minutes, 90 s, 1 hour 30 min. Raises ValueError. A bare number is refused: a small model wrote 10 for 10 minutes, and
    that became ten seconds."""
    parts = re.findall(r"(\d{1,5}(?:\.\d{1,2})?)\s*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)", text.lower())
    if not parts or re.sub(r"[\s,]|and", "", text.lower()) != "".join(n + unit for n, unit in parts):
        raise ValueError(text)
    return round(sum(float(n) * UNITS[unit[0]] for n, unit in parts))


def check_timer(args) -> str | None:
    try:
        if 1 <= timer_seconds(args["after"]) <= 86_400:
            return None
    except ValueError:
        pass
    return "after must be a time with its unit, like 10 minutes, 45 seconds or 1 hour 30 minutes, and at most 24 hours"


def set_timer(args, settings, cancel):
    return {"ok": True, "note": "saved; it is shown if Laxmana is running then, or when it next starts"}


def reminder_time(text: str) -> float:
    """2026-12-31 18:30 in this computer's own time zone. Raises ValueError."""
    return time.mktime(time.strptime(text, "%Y-%m-%d %H:%M"))


def check_reminder(args) -> str | None:
    try:
        wait = reminder_time(args["at"]) - time.time()
    except (ValueError, OverflowError):
        return "at must look like 2026-12-31 18:30"
    if not 0 < wait <= 366 * 86_400:
        return "at must be in the future, within one year"
    return None


# Screenshot

def screenshot_argv(system: str, path: str) -> list[list[str]]:
    """Command lines to try in turn."""
    if system == "Windows":
        return [shell_argv(system, "$ErrorActionPreference='Stop';"
            "Add-Type -Name D -Namespace W -MemberDefinition '[DllImport(\"user32.dll\")] public static extern bool SetProcessDPIAware();';"
            "$null=[W.D]::SetProcessDPIAware();Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
            "$b=[Windows.Forms.SystemInformation]::VirtualScreen;$i=New-Object Drawing.Bitmap $b.Width,$b.Height;"
            "$g=[Drawing.Graphics]::FromImage($i);$g.CopyFromScreen($b.Location,[Drawing.Point]::Empty,$b.Size);"
            f"$i.Save({_ps_text(path)},[Drawing.Imaging.ImageFormat]::Png)")]
    if system == "Darwin":
        return [["screencapture", "-x", path]]
    # grim is refused by GNOME and KDE, so the others are tried after it.
    return _linux_programs([["grim", path]], [["gnome-screenshot", "-f", path], ["spectacle", "-b", "-n", "-o", path], ["scrot", path]])


def screenshot(args, settings, cancel, folder: Path | None = None):
    folder = folder or Path.home() / "Pictures" / "Laxmana"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / time.strftime("screenshot_%Y%m%d_%H%M%S.png")
    for argv in screenshot_argv(executor.OS, str(path)):
        r = _run(argv, 20, cancel)
        if r["ok"] and path.exists():
            break
        if cancel.is_set():
            return {**r, "ok": False}
    else:
        return {**r, "ok": False}
    return {"ok": True, "saved_to": str(path), "note": "saved for the user; you can't see the picture"}


# Typing. Text only ever goes to the window named in the approval.

KEYS = {"enter": 0x0D, "tab": 0x09, "esc": 0x1B, "space": 0x20, "backspace": 0x08, "delete": 0x2E, "home": 0x24,
        "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
        **{f"f{n}": 0x6F + n for n in range(1, 13)}, **{c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz0123456789"}}
MODIFIERS = {"ctrl": 0x11, "alt": 0x12, "shift": 0x10}
X11_NAMES = {"enter": "Return", "tab": "Tab", "esc": "Escape", "backspace": "BackSpace", "delete": "Delete", "home": "Home",
             "end": "End", "pageup": "Prior", "pagedown": "Next", "left": "Left", "up": "Up", "right": "Right", "down": "Down"}
EXTENDED = {0x2E, 0x24, 0x23, 0x21, 0x22, 0x25, 0x26, 0x27, 0x28}
WAIT_FOR_WINDOW = 10


def check_key(args) -> str | None:
    *mods, key = args["keys"].lower().replace(" ", "").split("+")
    if key in KEYS and all(m in MODIFIERS for m in mods) and len(set(mods)) == len(mods):
        return None
    return "keys must be one key, with ctrl, alt or shift before it if needed, e.g. ctrl+s"


class _Key(ctypes.Structure):
    _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("extra", ctypes.c_size_t)]


class _Mouse(ctypes.Structure):  # only here because it sets the size Windows expects
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("data", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _Either(ctypes.Union):
    _fields_ = [("key", _Key), ("mouse", _Mouse)]


class _Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _Either)]


def _send(events: list[tuple[int, int, int]]) -> bool:
    """events: (virtual key, scan code, flags). False if Windows refused, e.g. for an administrator window."""
    items = (_Input * len(events))(*[_Input(1, _Either(key=_Key(vk, scan, flags, 0, 0))) for vk, scan, flags in events])
    return ctypes.windll.user32.SendInput(len(items), items, ctypes.sizeof(_Input)) == len(items)


def _bring_forward(handle: int):
    """Best effort. Windows often refuses this, and then the user has to click the window."""
    if executor.OS == "Windows":
        ctypes.windll.user32.SetForegroundWindow(wintypes.HWND(handle))
    else:
        _run(["xdotool", "windowactivate", str(handle)], 5, threading.Event())


def _in_front(args) -> bool:
    now = app_control.front_window()
    if not now or now.id != args["window id"] or now.off_limits:
        return False
    # In a browser the same window can switch to another tab, so there its title must stay the same too.
    return now.title == args["window title"] or not app_control.BROWSERS.fullmatch(now.program.lower())


def _wait_for_window(args, cancel) -> dict | None:
    target = app_control.recheck(args)
    if not _in_front(args):
        _bring_forward(target.handle)
    end = time.monotonic() + WAIT_FOR_WINDOW
    while not _in_front(args):
        if cancel.is_set() or time.monotonic() > end:
            return {"ok": False, "error": "the window did not come to the front, so nothing was typed"}
        time.sleep(0.1)
    return None


def prepare_text(args) -> dict:
    """Finds the window, and says which keys the text presses: the card must show all of what will happen."""
    text = re.sub(r"\r\n?", "\n", args["text"])
    if re.search(r"[\x00-\x08\x0b-\x1f\x7f]", text):
        raise app_control.Blocked("the text has invisible control characters. Use press_key for keys like Esc")
    found = {**app_control.prepare_window(args), "text": text}
    keys = [f"{name} ({n} times)" if n > 1 else name for name, n in (("Enter", text.count("\n")), ("Tab", text.count("\t"))) if n]
    if keys:
        found["also presses"] = " and ".join(keys) + (
            ". In a chat or a form, Enter can send what is there." if "\n" in text else "")
    return found


def type_text(args, settings, cancel):
    if problem := _wait_for_window(args, cancel):
        return problem
    done = 0
    # The window is checked again for every few letters. Enter and Tab go alone, because Enter can close the window or open
    # another one, and the rest must not land there.
    for piece in re.findall(r"[\n\t]|[^\n\t]{1,20}", args["text"]):
        if cancel.is_set() or not _in_front(args):
            return {"ok": False, "error": f"stopped after {done} characters because the window changed"}
        key = {"\n": "enter", "\t": "tab"}.get(piece)
        if executor.OS != "Windows":  # xdotool leaves out line breaks when it types
            sent = _run(["xdotool", "key", X11_NAMES[key]] if key else ["xdotool", "type", "--delay", "10", "--", piece],
                        10, cancel)["ok"]
        elif key:
            sent = _send([(KEYS[key], 0, 0), (KEYS[key], 0, 2)])
        else:
            raw = piece.encode("utf-16-le")
            units = [int.from_bytes(raw[i:i + 2], "little") for i in range(0, len(raw), 2)]
            sent = _send([(0, unit, flags) for unit in units for flags in (4, 4 | 2)])
        if not sent:
            return {"ok": False, "error": f"the system refused after {done} characters (is it an administrator window?)"}
        done += len(piece)
        time.sleep(0.15 if key == "enter" else 0.03)  # time for a window to close or open
    return {"ok": True, "typed": done}


def press_key(args, settings, cancel):
    if problem := _wait_for_window(args, cancel):
        return problem
    *mods, key = args["keys"].lower().replace(" ", "").split("+")
    if executor.OS != "Windows":
        return _run(["xdotool", "key", "+".join([*mods, X11_NAMES.get(key, key.upper() if key[0] == "f" and key[1:] else key)])], 5, cancel)
    codes = [*(MODIFIERS[m] for m in mods), KEYS[key]]
    flag = {c: 1 if c in EXTENDED else 0 for c in codes}
    ok = _send([*((c, 0, flag[c]) for c in codes), *((c, 0, flag[c] | 2) for c in reversed(codes))])
    return {"ok": True} if ok else {"ok": False, "error": "the system refused the key press"}


# Media keys

MEDIA = {"play_pause": (0xB3, "play-pause"), "next": (0xB0, "next"), "previous": (0xB1, "previous"), "stop": (0xB2, "stop")}


def check_media(args) -> str | None:
    return None if args["action"] in MEDIA else f"action must be one of {', '.join(MEDIA)}"


def media_control(args, settings, cancel):
    code, name = MEDIA[args["action"]]
    if executor.OS == "Windows":
        return {"ok": _send([(code, 0, 1), (code, 0, 3)])}
    if executor.OS == "Linux":
        return _run(["playerctl", name], 5, cancel)
    return {"ok": False, "error": "media keys are not supported on macOS yet"}
