"""Laxmana's desktop tools on a real Linux desktop and a real Mac, and the clipboard and typing on Windows.

They change the volume and the clipboard, open windows and type, so they run only on GitHub's computers, or with
LAXMANA_DESKTOP=1. Each test looks at what really happened, not only at whether a program said it was fine.
"""

import asyncio
import ctypes
import json
import os
import re
import struct
import subprocess
import tempfile
import threading
import time
import wave
import zlib
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import unquote

import psutil
import pytest

from laxmana import app_control, executor, gate
from laxmana.config import Settings
from laxmana.store import Store

LINUX, MAC = executor.OS == "Linux", executor.OS == "Darwin"
pytestmark = pytest.mark.skipif(not os.environ.get("LAXMANA_DESKTOP"), reason="uses the real desktop: set LAXMANA_DESKTOP=1")
not_windows = pytest.mark.skipif(not (LINUX or MAC), reason="tried by hand on Windows")
not_mac = pytest.mark.skipif(MAC, reason="not built for macOS yet")
linux_only = pytest.mark.skipif(not LINUX, reason="for Linux: not built for macOS yet, and changes nothing that can be seen on Windows")
TELUGU = "నమస్తే Asha"
# Parts of the titles of two windows. A title that starts with "Laxmana" would be off limits, like its own page.
TERMINAL, NOTE = "secret terminal", "note-for-asha"


def ask(*argv) -> str:
    return subprocess.run(argv, capture_output=True, text=True, timeout=20).stdout.strip()


def explain() -> str:
    """What is open and running, for the log"""
    lines = []
    if LINUX:
        for more in (["--onlyvisible"], []):
            r = subprocess.run(["xdotool", "search", *more, "--name", "."], capture_output=True, text=True, timeout=20)
            lines.append(f"xdotool search {more}: code {r.returncode}, {r.stderr.strip()!r}")
            lines += [f"  {w}: {ask('xdotool', 'getwindowname', w)!r}" for w in r.stdout.split()]
        lines.append("browser: " + ask("xdg-mime", "query", "default", "x-scheme-handler/http"))
    elif not MAC:
        lines += [f"window: {w.title!r} ({w.program})" for w in app_control.open_windows()]
    me = psutil.Process().username()
    lines += sorted({" ".join(p.info["cmdline"] or [p.info["name"]])[:200]
                     for p in psutil.process_iter(["name", "cmdline", "username"]) if p.info["username"] == me})
    return "\n".join(lines)


def until(what, seconds=30):
    """Waits until what() gives something, and returns it."""
    end = time.monotonic() + seconds
    while not (found := what()):
        if time.monotonic() > end:
            pytest.fail("it did not happen in time\n" + explain(), pytrace=False)
        time.sleep(0.2)
    return found


@pytest.fixture(scope="module", autouse=True)
def desktop_session():
    """On Linux: a window manager, notifications and sound, on the screen and bus that the workflow started."""
    if not LINUX:
        yield
        return
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        os.environ["XDG_RUNTIME_DIR"] = folder
        if os.environ["LAXMANA_DESKTOP"] == "wayland":
            os.environ |= {"WLR_BACKENDS": "headless", "WLR_LIBINPUT_NO_DEVICES": "1", "WLR_RENDERER": "pixman"}
            sway = subprocess.Popen(["sway", "-c", "/dev/null"])
            os.environ["WAYLAND_DISPLAY"] = until(lambda: [p.name for p in Path(folder).glob("wayland-?")])[0]
            yield
            sway.kill()
            sway.wait()
            return
        started = [subprocess.Popen([p]) for p in ("openbox", "dunst", "pipewire")]
        until(lambda: "id: 0" in ask("pw-cli", "info", "0"))
        started.append(subprocess.Popen(["wireplumber"]))
        # GitHub's computers have no loudspeaker, so sound goes to one that only pretends.
        subprocess.run(["pw-cli", "create-node", "adapter", "{ factory.name=support.null-audio-sink node.name=pretend "
                        "media.class=Audio/Sink object.linger=true audio.position=[ FL FR ] }"], check=True)
        until(lambda: "Volume" in ask("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"))
        yield
        for p in started:
            p.kill()
            p.wait()


@pytest.fixture
def do(tmp_path):
    """Calls a tool through the real gate, and says yes to its question."""
    def publish(e):
        if e["type"] == "approval":
            a = e["approval"]
            assert g.answer(a["id"], a["digest"], True, "test") == "ok"
    store = Store(tmp_path / "test.db")
    g = gate.Gate(Settings(data_dir=tmp_path, roots=[tmp_path], protected=[], approval_seconds=5), store, publish)
    yield lambda tool, **args: asyncio.run(g.dispatch("s", tool, args))
    store.close()


def test_clipboard(do):
    for text in (TELUGU, "-e $(whoami) 'two'\n\"lines\" 100 %"):
        assert do("set_clipboard", text=text)["ok"]
        assert do("get_clipboard") == {"ok": True, "text": text}


def volume() -> tuple[int, bool]:
    if LINUX:
        text = ask("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@")  # Volume: 0.40 [MUTED]
        return round(float(text.split()[1]) * 100), "MUTED" in text
    text = ask("osascript", "-e", "get volume settings")
    return int(re.search(r"output volume:(\d+)", text)[1]), "output muted:true" in text


@not_windows
def test_volume(do):
    if MAC and "output volume:missing value" in ask("osascript", "-e", "get volume settings"):
        pytest.skip("this Mac has no loudspeaker whose volume can be changed")
    for change, expected in (("40", 40), ("up", 50), ("down", 40), ("100", 100), ("up", 100), ("0", 0), ("30", 30)):
        result = do("set_volume", change=change)
        assert result["ok"], result
        assert abs(volume()[0] - expected) <= 2, change
    for change in ("mute", "unmute"):
        assert do("set_volume", change=change)["ok"]
        assert volume()[1] == (change == "mute")


@not_windows
def test_notification(do):
    title, message = f"-e {TELUGU}", "--help\n<b>Tea</b> is ready"
    result = do("notify", title=title, message=message)
    assert result["ok"], result
    if LINUX:  # a Mac doesn't say what it showed
        ask("dunstctl", "close-all")  # moves it to the history, which can be read
        shown = json.loads(until(lambda: ask("dunstctl", "history")))["data"][0][0]
        assert shown["summary"]["data"] == title
        assert "Tea" in shown["body"]["data"] and "--help" in shown["body"]["data"]


def picture(path) -> tuple[int, int, int]:
    """Width, height and number of different byte values of a PNG"""
    raw, at, data = Path(path).read_bytes(), 8, b""
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    while at < len(raw):
        length, kind = struct.unpack(">I4s", raw[at:at + 8])
        if kind == b"IDAT":
            data += raw[at + 8:at + 8 + length]
        at += length + 12
    return (*struct.unpack(">II", raw[16:24]), len(set(zlib.decompress(data))))


def running(name) -> list[psutil.Process]:
    return [p for p in psutil.process_iter(["name", "status"])
            if (p.info["name"] or "").lower() == name.lower() and p.info["status"] != psutil.STATUS_ZOMBIE]


@not_windows
def test_open_and_close_an_app_and_take_a_picture(do):
    app = "Mousepad" if LINUX else "TextEdit"
    assert not running(app)
    result = do("open_app", name=app)
    assert result == {"ok": True, "app": app}
    until(lambda: running(app))
    time.sleep(3)  # until its window is drawn

    for _ in range(5):  # GitHub's Mac sometimes has no display to photograph for a moment
        if (result := do("screenshot"))["ok"]:
            break
        time.sleep(2)
    assert result["ok"], result
    width, height, colours = picture(result["saved_to"])
    print("picture:", width, height, colours)
    assert width >= 640 and height >= 480 and colours > 20

    assert do("close_app", process=app) == {"ok": True, "closed": 1}
    until(lambda: not running(app))
    assert not do("close_app", process=app)["ok"]


@not_windows
def test_open_a_web_page(do):
    asked = []

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"hello")

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/laxmana?a=1&b=$(whoami)"
    result = do("open_url", url=url)
    assert result["ok"], result

    def browsers():
        """Those started with this address. A new Chrome on Linux shows its terms before it loads the page."""
        return [p for p in psutil.process_iter(["name", "cmdline"]) if LINUX and url in (p.info["cmdline"] or [])
                and p.info["name"] != "xdg-open"]
    until(lambda: browsers() or [p for p in asked if p.startswith("/laxmana")], 60)
    for page in asked:
        if page.startswith("/laxmana"):
            assert unquote(page) == "/laxmana?a=1&b=$(whoami)"
    for p in browsers():
        p.kill()
    server.shutdown()


@linux_only
def test_media_keys(do, tmp_path):
    songs = [tmp_path / "one.wav", tmp_path / "two.wav"]
    for song in songs:
        with wave.open(str(song), "wb") as f:
            f.setnchannels(1)
            f.setsampwidth(2)
            f.setframerate(8000)
            f.writeframes(bytes(2 * 8000 * 300))  # five minutes of silence
    player = subprocess.Popen(["mpv", "--no-video", "--no-terminal", "--ao=null", "--idle", *map(str, songs)])

    def press(action, *question):
        result = do("media_control", action=action)
        assert result["ok"], result
        return lambda expected: until(lambda: expected in ask("playerctl", *question))
    try:
        until(lambda: ask("playerctl", "status") == "Playing")
        press("play_pause", "status")("Paused")
        press("play_pause", "status")("Playing")
        press("next", "metadata", "xesam:url")("two.wav")
        press("previous", "metadata", "xesam:url")("one.wav")
        press("stop", "status")("Stopped")
    finally:
        player.kill()
        player.wait()


def window(title) -> int:
    """The Windows window with this in its title"""
    return until(lambda: [w.handle for w in app_control.open_windows() if title in w.title])[0]


def click(title):
    """What the user does: brings that window to the front"""
    if LINUX:
        ask("xdotool", "search", "--name", title, "windowactivate", "--sync")
        return
    user32, edges = ctypes.windll.user32, wintypes.RECT()
    user32.GetWindowRect(wintypes.HWND(window(title)), ctypes.byref(edges))
    user32.SetCursorPos((edges.left + edges.right) // 2, (edges.top + edges.bottom) // 2)
    for button in (2, 4):  # down, up
        user32.mouse_event(button, 0, 0, 0, 0)


@pytest.fixture
def notes(tmp_path):
    """An open text editor and, in front of it, an open terminal"""
    file = tmp_path / f"{NOTE}.txt"
    file.write_text("")
    if LINUX:
        # cat instead of a shell, because a shell gives the window its own title
        started = [subprocess.Popen(["mousepad", str(file)]), subprocess.Popen(["xterm", "-T", TERMINAL, "-e", "cat"])]
        for title in (NOTE, TERMINAL):
            until(lambda: ask("xdotool", "search", "--onlyvisible", "--name", title))
    else:
        started = [subprocess.Popen(["notepad.exe", str(file)]),
                   subprocess.Popen(f'conhost.exe cmd.exe /k "title {TERMINAL}"')]
        for title, left in ((NOTE, 0), (TERMINAL, 500)):  # side by side, so that both can be clicked
            ctypes.windll.user32.MoveWindow(wintypes.HWND(window(title)), left, 0, 480, 400, True)
    time.sleep(1)
    click(TERMINAL)
    yield file
    for p in started:
        p.kill()
        p.wait()


def user_clicks(title, seconds):
    """A moment later, unless that window is in front by then"""
    def work():
        time.sleep(seconds)
        if (now := app_control.front_window()) is None or title not in now.title:
            click(title)
    threading.Thread(target=work).start()


@not_mac
def test_typing_goes_only_to_the_chosen_window(do, notes):
    windows = do("list_windows")["windows"]
    assert [w for w in windows if NOTE in w and w.endswith("(mousepad)" if LINUX else "(notepad.exe)")], windows
    assert not [w for w in windows if "secret" in w.lower()]
    assert "off limits" in do("type_text", window=TERMINAL, text="whoami")["error"]

    text = "Hello, Asha! 100% sure: $(whoami) <b>\"yes\"</b>\n-- two --\n\t" + TELUGU
    if not LINUX:  # Windows may not let a program bring another one to the front, and then the card asks for a click
        user_clicks(NOTE, 2)
    result = do("type_text", window=NOTE, text=text)
    assert result == {"ok": True, "typed": len(text)}
    result = do("press_key", window=NOTE, keys="ctrl+s")
    assert result["ok"], result
    until(notes.read_bytes)
    assert notes.read_text(encoding="utf-8").rstrip("\n") == text


@not_mac
def test_typing_stops_when_another_window_comes_to_the_front(do, notes):
    click(NOTE)
    user_clicks(TERMINAL, 3)
    result = do("type_text", window=NOTE, text="0123456789" * 300)
    assert not result["ok"] and "because the window changed" in result["error"], result
