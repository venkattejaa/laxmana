"""A pretend Linux desktop and a pretend Mac.

Laxmana's real tools run through the real gate, but every program they start is answered by a model of that program,
which accepts only what I understand the real one to accept. This finds wrong commands and wrong assumptions. It is not
proof: the models are written from documentation, and file paths are still this computer's own.
"""

import asyncio
import ctypes
import json
import os
import re
import signal
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from laxmana import app_control, desktop, executor, gate, noca, paths
from laxmana.config import Settings
from laxmana.store import Store

TELUGU = "నమస్తే Asha"
KEYSYMS = {"Return", "Tab", "Escape", "BackSpace", "Delete", "Home", "End", "Prior", "Next", "Left", "Up", "Right", "Down",
           "space", *(f"F{n}" for n in range(1, 13)), *"abcdefghijklmnopqrstuvwxyz0123456789"}
INSTALLED = {"Linux": {"wpctl", "playerctl", "notify-send", "xclip", "wl-copy", "wl-paste", "xdotool", "grim", "scrot",
                       "gtk-launch", "xdg-open", "loginctl", "pkexec", "/bin/sh"},
             "Darwin": {"osascript", "pbcopy", "pbpaste", "screencapture", "open", "pmset", "/bin/sh"}}


class Clock:
    """The real time module, except that waiting for a pretend program takes no real time."""
    skipped = 0.0

    def __getattr__(self, name):
        return getattr(time, name)

    def monotonic(self):
        return time.monotonic() + self.skipped

    def sleep(self, seconds):
        self.skipped += seconds


class Computer:
    def __init__(self, system, wayland=False):
        self.system, self.wayland, self.clock = system, wayland, Clock()
        self.volume, self.muted, self.clip, self.locked = 50, False, "", False
        self.shown, self.ran, self.opened, self.admin, self.media = [], [], [], [], []
        self.alive: dict[int, str] = {}  # apps that were opened and still run
        self.windows = {101: [2001, "Notes", "gedit", ""], 102: [2002, "Build log", "xfce4-terminal", ""]}
        self.front, self.pids = 101, 5000
        self.after_enter = None  # the window that comes to the front when Enter is pressed

    # Each program returns (exit code, output), or "stays" if it runs until its app is closed.
    def answer(self, argv, data, env, piped):
        self.ran.append(argv)
        return getattr(self, "do_" + re.sub(r"\W", "_", argv[0]).strip("_"))(argv[1:], data, env, piped)

    def do_bin_sh(self, a, data, env, piped):
        assert a[0] == "-c" and len(a) == 2
        return 0, "ran: " + a[1]

    def do_pkexec(self, a, data, env, piped):
        assert a[:2] == ["/bin/sh", "-c"] and len(a) == 3
        self.admin.append(a[2])
        return 0, "done"

    def do_wpctl(self, a, data, env, piped):
        if a[0] == "set-mute":
            assert a[1] == "@DEFAULT_AUDIO_SINK@" and a[2] in ("0", "1", "toggle")
            self.muted = a[2] == "1"
            return 0, ""
        assert a[:4] == ["set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@"]
        number, sign = re.fullmatch(r"(\d+)%([+-]?)", a[4]).groups()
        self.volume = max(0, min(100, {"": 0, "+": self.volume, "-": self.volume}[sign] + int(number) * (-1 if sign == "-" else 1)))
        return 0, ""

    def do_playerctl(self, a, data, env, piped):
        assert a[0] in ("play", "pause", "play-pause", "stop", "next", "previous")
        self.media.append(a[0])
        return 0, ""

    def do_loginctl(self, a, data, env, piped):
        assert a == ["lock-session"]
        self.locked = True
        return 0, ""

    def do_notify_send(self, a, data, env, piped):
        assert a[0] == "--" and len(a) == 3  # without --, a title starting with - would be read as an option
        self.shown.append(tuple(a[1:]))
        return 0, ""

    # Clipboard and screenshots: Wayland's programs need Wayland, and the xclip owner keeps running
    def do_wl_copy(self, a, data, env, piped):
        if not self.wayland:
            return 1, "failed to connect to a Wayland server"
        self.clip = data.decode()
        return "stays" if piped else (0, "")

    def do_wl_paste(self, a, data, env, piped):
        assert a == ["-n"]
        return (0, self.clip) if self.wayland else (1, "failed to connect to a Wayland server")

    def do_xclip(self, a, data, env, piped):
        assert a[:2] == ["-selection", "clipboard"]
        if a[2:] == ["-o"]:
            return 0, self.clip
        self.clip = data.decode()
        return "stays" if piped else (0, "")

    def do_grim(self, a, data, env, piped):
        return 1, "compositor doesn't support wlr-screencopy-unstable-v1"  # true on GNOME and KDE, and without Wayland

    def do_scrot(self, a, data, env, piped):
        Path(a[0]).write_bytes(b"png")
        return 0, ""

    def do_screencapture(self, a, data, env, piped):
        assert a[0] == "-x"
        Path(a[1]).write_bytes(b"png")
        return 0, ""

    # Opening things
    def do_gtk_launch(self, a, data, env, piped):
        self._app(a[0])
        return "stays" if piped else (0, "")  # the app keeps the output it was given

    def do_xdg_open(self, a, data, env, piped):
        self.opened.append(a[0])
        self._app("browser")
        return "stays"  # when no browser is open yet, it becomes the browser

    def do_open(self, a, data, env, piped):
        assert len(a) == 1 and not a[0].startswith("-")
        self.opened.append(a[0])
        return 0, ""

    def _app(self, name):
        self.alive[self.pids] = name

    # Windows (X11)
    def do_xdotool(self, a, data, env, piped):
        what, rest = a[0], a[1:]
        if what == "search":
            assert rest == ["--onlyvisible", "--name", "."]
            return 0, "\n".join(map(str, self.windows))
        if what == "getactivewindow":
            return 0, str(self.front)
        if what in ("getwindowname", "getwindowpid", "windowactivate"):
            w = int(rest[0])
            if what == "windowactivate":
                self.front = w
                return 0, ""
            return 0, str(self.windows[w][1 if what == "getwindowname" else 0])
        if what == "type":
            assert rest[:3] == ["--delay", "10", "--"] and len(rest) == 4
            assert not set(rest[3]) & {"\n", "\t"}  # seen on a real Linux desktop: it leaves out line breaks
            self.windows[self.front][3] += rest[3]
            return 0, ""
        assert what == "key"
        *mods, key = rest[0].split("+")
        assert set(mods) <= {"ctrl", "alt", "shift"} and key in KEYSYMS, rest[0]
        self.windows[self.front][3] += f"<{rest[0]}>"
        if key == "Return" and self.after_enter:
            self.front = self.after_enter
        return 0, ""

    # Mac
    def do_pmset(self, a, data, env, piped):
        assert a == ["displaysleepnow"]
        return 0, ""

    @staticmethod
    def _utf8(env):
        return "UTF-8" in (env.get("LC_ALL") or env.get("LC_CTYPE") or env.get("LANG") or "")

    def do_pbcopy(self, a, data, env, piped):
        self.clip = data.decode("utf-8" if self._utf8(env) else "mac_roman")
        return 0, ""

    def do_pbpaste(self, a, data, env, piped):
        return 0, self.clip if self._utf8(env) else self.clip.encode("mac_roman", "replace").decode("mac_roman")

    def do_osascript(self, a, data, env, piped):
        script, i = [], 0
        while i < len(a) and a[i].startswith("-"):  # options end at the first ordinary word
            if a[i] == "-e":
                script.append(a[i + 1])
                i += 2
            else:
                return 1, f"osascript: illegal option {a[i]}"
        argv, item = a[i:], lambda m: a[i:][int(m) - 1]
        text = "\n".join(script)
        if m := re.fullmatch(r"set volume (with|without) output muted", text):
            self.muted = m[1] == "with"
        elif m := re.fullmatch(r"set volume output volume (\d+)", text):
            self.volume = int(m[1])
        elif m := re.fullmatch(r"set volume output volume \(\(output volume of \(get volume settings\)\) ([+-]) 10\)", text):
            self.volume = max(0, min(100, self.volume + (10 if m[1] == "+" else -10)))
        elif m := re.fullmatch(r"on run argv\ndisplay notification \(item (\d) of argv\) with title \(item (\d) of argv\)\nend run", text):
            self.shown.append((item(m[2]), item(m[1])))
        elif m := re.fullmatch(r"on run argv\ndo shell script \(item (\d) of argv\) with administrator privileges\nend run", text):
            self.admin.append(item(m[1]))
        else:
            pytest.fail(f"text became AppleScript code: {text!r} {argv}")
        return 0, ""


class Stream:
    """One end of a pretend program: what it reads, or what it prints"""
    def __init__(self, read=None, closed=lambda data: None):
        self.read, self.closed, self.data = read, closed, b""

    def __enter__(self):
        return self

    def __exit__(self, *error):
        self.closed(self.data)

    def write(self, data):
        self.data += data

    def read1(self, size):
        self.data, before = self.read(), self.data
        return b"" if before else self.data


@pytest.fixture
def make(tmp_path, monkeypatch):
    stores = []

    def build(system, wayland=False):
        c = Computer(system, wayland)

        class Popen:
            def __init__(self, argv, stdin=None, stdout=None, stderr=None, cwd=None, env=None, **extra):
                assert extra == {"start_new_session": True}, "Windows options on another system"
                if argv[0] not in INSTALLED[system]:
                    raise FileNotFoundError(argv[0])
                self.argv, self.env, self.piped, self.args = argv, env, stdout == subprocess.PIPE, argv
                c.pids += 1
                self.pid, self.returncode, self.result, self.problem = c.pids, None, None, None
                self.began = threading.Event()  # it has read its input and done its work
                self.stdin = Stream(closed=self._go)
                self.stdout, self.stderr = (Stream(self._printed), Stream(lambda: b"")) if self.piped else (None, None)
                if stdin != subprocess.PIPE:
                    self._go(None)
                    self._check()

            def _go(self, data):
                try:
                    self.result = c.answer(self.argv, data, self.env, self.piped)
                except BaseException as e:  # may be in another thread, where nobody would see it
                    self.problem = e
                self.began.set()

            def _check(self):
                assert self.began.wait(5), "its input was never closed"
                if self.problem:
                    raise self.problem

            def _printed(self):
                self.began.wait(5)
                return b"" if self.problem or self.result == "stays" else self.result[1].encode()

            def _finish(self, timeout):
                self._check()
                if self.result == "stays" and self.returncode is None:
                    if timeout is None:  # a background thread waiting for the app to close
                        return
                    c.clock.skipped += timeout
                    raise subprocess.TimeoutExpired(self.argv, timeout)
                if self.returncode is None:
                    self.returncode = self.result[0]

            def wait(self, timeout=None):
                self._finish(timeout)
                return self.returncode

        def killpg(pid, sig):
            c.alive.clear()

        class Process:
            def __init__(self, pid=None):
                self.pid = pid

            def name(self):
                return next(w[2] for w in c.windows.values() if w[0] == self.pid)

        def no_windows(*a, **k):
            pytest.fail("used a Windows-only call")

        class NoWindll:
            def __getattr__(self, name):
                no_windows()

        home = tmp_path / "home"
        docs = home / "Documents"
        docs.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(executor, "OS", system)
        monkeypatch.setattr(executor, "subprocess", SimpleNamespace(**{**vars(subprocess), "Popen": Popen}))
        monkeypatch.setattr(executor, "time", c.clock)
        monkeypatch.setattr(desktop, "time", c.clock)
        monkeypatch.setattr(os, "killpg", killpg, raising=False)
        monkeypatch.setattr(signal, "SIGKILL", 9, raising=False)
        monkeypatch.setattr(os, "startfile", no_windows, raising=False)
        monkeypatch.setattr(ctypes, "windll", NoWindll(), raising=False)
        monkeypatch.setattr(app_control.psutil, "Process", Process)
        monkeypatch.setattr(noca, "platform", SimpleNamespace(machine=lambda: "arm64"))
        monkeypatch.setattr(executor.shutil, "which", lambda name, *a, **k: name if name in INSTALLED[system] else None)
        monkeypatch.setattr(Path, "home", lambda: home)
        for name in ("LANG", "LC_ALL", "LC_CTYPE", "WAYLAND_DISPLAY", "XDG_DATA_DIRS"):
            monkeypatch.delenv(name, raising=False)
        if wayland:
            monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
        apps = home / ".local/share/applications"
        apps.mkdir(parents=True, exist_ok=True)
        (apps / "org.gnome.TextEditor.desktop").write_text("[Desktop Entry]\nName=Text Editor\nExec=x\n")
        (home / "Applications/Text Editor.app").mkdir(parents=True, exist_ok=True)

        store = Store(tmp_path / f"{system}{wayland}.db")
        stores.append(store)
        cards = []

        def publish(e):
            if e["type"] == "approval":
                cards.append(e["approval"])
                assert g.answer(e["approval"]["id"], e["approval"]["digest"], True, "test") == "ok"
        data = tmp_path / "data"
        data.mkdir(exist_ok=True)
        g = gate.Gate(Settings(data_dir=data, roots=[docs], protected=[], approval_seconds=5), store, publish)
        c.do = lambda tool, **args: asyncio.run(g.dispatch("s", tool, args))
        c.cards, c.docs = cards, docs
        return c
    yield build
    for s in stores:
        s.close()


BOTH = pytest.mark.parametrize("system", ["Linux", "Darwin"])


@BOTH
def test_every_tool_gives_an_answer_and_never_a_windows_call(make, system):
    c = make(system)
    (c.docs / "a.txt").write_text("one two")
    calls = {
        "run_command": {"command": "ls"}, "run_admin": {"command": "ls"}, "write_file": {"path": "b.txt", "content": "x"},
        "edit_file": {"path": "a.txt", "old": "two", "new": "2"}, "restore_file": {"path": "a.txt"}, "delete_file": {"path": "b.txt"},
        "open_app": {"name": "Text Editor"}, "open_url": {"url": "https://example.com/"}, "lock_screen": {},
        "set_volume": {"change": "30"}, "media_control": {"action": "next"}, "get_clipboard": {}, "set_clipboard": {"text": "x"},
        "notify": {"title": "t", "message": "m"}, "screenshot": {}, "list_windows": {}, "read_window": {"window": "Notes"},
        "type_text": {"window": "Notes", "text": "x"}, "press_key": {"window": "Notes", "keys": "ctrl+s"},
        "do_steps": {"window": "Notes", "steps": json.dumps([{"do": "click", "type": "Button", "name": "OK"}])},
    }
    results = {name: c.do(name, **args) for name, args in calls.items()}
    refused = {name for name, r in results.items() if not r["ok"]}
    not_built = {"read_window", "do_steps"} | ({"media_control", "list_windows", "type_text", "press_key"} if system == "Darwin" else set())
    assert refused == not_built, {n: results[n] for n in refused ^ not_built}
    assert all(any(why in results[n]["error"] for why in ("only on Windows and Mac", "not supported on macOS", "turned off on this Mac"))
               for n in not_built), results


@BOTH
def test_volume(make, system):
    c = make(system)
    seen = [(c.do("set_volume", change=x)["ok"], c.volume, c.muted) for x in ("95", "up", "0", "down", "mute", "unmute")]
    assert seen == [(True, 95, False), (True, 100, False), (True, 0, False), (True, 0, False), (True, 0, True), (True, 0, False)]


@pytest.mark.parametrize("system,wayland", [("Linux", False), ("Linux", True), ("Darwin", False)])
def test_clipboard_keeps_telugu(make, system, wayland):
    c = make(system, wayland)
    assert c.do("set_clipboard", text=TELUGU)["ok"]
    assert c.clip == TELUGU
    assert c.do("get_clipboard")["text"] == TELUGU


@pytest.mark.parametrize("system,wayland", [("Linux", False), ("Linux", True), ("Darwin", False)])
def test_screenshot(make, system, wayland):
    r = make(system, wayland).do("screenshot")
    assert r["ok"] and Path(r["saved_to"]).exists(), r


@BOTH
def test_text_never_becomes_an_option_or_code(make, system):
    c = make(system)
    evil = 'do shell script "touch /tmp/pwned"'
    assert c.do("notify", title="-e", message=evil)["ok"]
    assert c.shown == [("-e", evil)]
    assert c.do("run_admin", command="-e " + evil)["ok"]
    assert c.admin == ["-e " + evil]


@BOTH
def test_opened_apps_are_not_killed(make, system):
    c = make(system)
    assert c.do("open_app", name="text editor")["ok"]
    assert c.do("open_url", url="https://example.com/")["ok"]
    if system == "Linux":
        assert sorted(c.alive.values()) == ["browser", "org.gnome.TextEditor"]
    assert "https://example.com/" in c.opened


def test_lock_on_a_mac_says_what_it_really_did(make):
    assert "password" in make("Darwin").do("lock_screen").get("note", "")


def test_linux_typing_reaches_only_the_named_window(make):
    c = make("Linux")
    c.front = 102
    assert c.do("type_text", window="Notes", text="a -- b\n\tc")["ok"]
    assert c.do("press_key", window="Notes", keys="ctrl+pagedown")["ok"]
    assert c.windows[101][3] == "a -- b<Return><Tab>c<ctrl+Next>" and c.windows[102][3] == ""


def test_the_card_says_which_keys_a_text_presses(make):
    c = make("Linux")
    assert c.do("type_text", window="Notes", text="one\r\ntwo\rthree\tfour")["ok"]
    card = c.cards[-1]["args"]
    assert card["text"] == "one\ntwo\nthree\tfour" and "Enter (2 times) and Tab. In a chat" in card["also presses"]
    assert c.windows[101][3] == "one<Return>two<Return>three<Tab>four"
    assert c.do("type_text", window="Notes", text="one line")["ok"] and "also presses" not in c.cards[-1]["args"]
    seen = len(c.cards)
    assert "control characters" in c.do("type_text", window="Notes", text="a\x1b:q")["error"] and len(c.cards) == seen


def test_nothing_is_typed_after_enter_opened_another_window(make):
    c = make("Linux")
    c.after_enter = 102
    r = c.do("type_text", window="Notes", text="hi\nrm -rf")
    assert not r["ok"] and "after 3 characters" in r["error"]
    assert c.windows[101][3] == "hi<Return>" and c.windows[102][3] == ""


@pytest.mark.parametrize("program", ["xfce4-terminal", "gnome-terminal-server", "gnome-terminal-", "ptyxis", "kgx", "tilix", "foot",
                                     "ghostty", "terminator", "konsole", "lxterminal", "mate-terminal", "qterminal", "urxvt",
                                     "st", "zsh", "fish", "code", "code-insiders", "codium", "1password", "keepassxc", "seahorse",
                                     "polkit-gnome-authentication-agent-1", "gcr-prompter", "Terminal", "iTerm2", "Keychain Access"])
def test_terminals_and_password_programs_are_off_limits(make, program):
    c = make("Linux")
    c.windows[102][2] = program
    r = c.do("type_text", window="Build log", text="rm -rf ~\n")
    assert not r["ok"] and c.windows[102][3] == "" and c.cards == []


@pytest.mark.parametrize("name", ["fish", "dash", "sway", "hyprland", "mutter", "cinnamon", "xfwm4", "gdm3", "sddm", "pipewire",
                                  "wireplumber", "dbus-daemon", "dbus-broker", "SystemUIServer", "ControlCenter", "WindowManager", "uvicorn"])
def test_desktop_parts_cannot_be_closed(make, name):
    r = make("Linux").do("close_app", process=name)
    assert r.get("error") == "that process may not be closed"


@pytest.mark.parametrize("program", ["chrome", "google-chrome", "chromium-browser", "firefox-esr", "firefox-bin", "brave-browser",
                                     "microsoft-edge", "msedge", "vivaldi-bin", "Google Chrome", "Safari"])
def test_browsers_are_recognised_on_every_system(program):
    assert app_control.BROWSERS.fullmatch(program.lower())


def test_mac_folders_match_however_the_letters_are_stored(monkeypatch):
    monkeypatch.setattr(paths.sys, "platform", "darwin")
    assert paths._fold("Résumé") == paths._fold("Re\u0301sume\u0301")  # the same folder on a Mac


def test_opened_programs_really_keep_running():
    """No pretending here: a real program that outlives the wait."""
    import sys
    began = time.monotonic()
    r = executor._start([sys.executable, "-c", "import time; time.sleep(9)"])
    assert r == {"ok": True} and time.monotonic() - began < 8
    assert not executor._start([sys.executable, "-c", "raise SystemExit(3)"])["ok"]
