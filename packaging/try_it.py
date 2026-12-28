"""Installs the finished download like a user would, uses it, updates it and removes it. For GitHub's computers only, because it
changes the computer it runs on:

    uv run --frozen --group page python packaging/try_it.py"""

import contextlib
import functools
import http.server
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
MAC = sys.platform == "darwin"
PORT = 47800
if MAC:
    APP = Path("/Applications/Laxmana.app")
    INSIDE, DATA = APP / "Contents" / "Resources", Path.home() / "Library" / "Application Support" / "Laxmana"
    PYTHON, EXE = INSIDE / "python" / "bin" / "python3", APP / "Contents" / "MacOS" / "Laxmana"
else:
    LOCAL = Path(os.environ["LOCALAPPDATA"])
    APP = INSIDE = LOCAL / "Programs" / "Laxmana"
    DATA, PYTHON, EXE = LOCAL / "Laxmana", INSIDE / "python" / "python.exe", APP / "Laxmana.exe"


def step(text):
    print(f"ok      {text}", flush=True)


def until(what, seconds=60, why=""):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := what():
            return found
        time.sleep(0.2)
    raise SystemExit(f"FAILED  waited {seconds} seconds: {why() if callable(why) else why}")


def answers(port=PORT) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def run(*argv, seconds=180) -> subprocess.CompletedProcess:
    return subprocess.run([str(a) for a in argv], timeout=seconds, capture_output=True, text=True, encoding="utf-8", errors="replace")


def install():
    if MAC:
        image = next((ROOT / "dist").glob("*.dmg"))
        with tempfile.TemporaryDirectory() as there:
            r = run("hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", there, image)
            assert r.returncode == 0, r.stderr
            assert os.readlink(Path(there) / "Applications") == "/Applications"
            assert run("ditto", Path(there) / "Laxmana.app", APP).returncode == 0
            run("hdiutil", "detach", "-force", there)
        r = run("codesign", "--verify", "--deep", "--strict", APP)
        assert r.returncode == 0, r.stderr
    else:
        setup, log = next((ROOT / "dist").glob("*-Setup.exe")), ROOT / "build" / "setup.log"
        r = run(setup, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", f"/LOG={log}")
        assert r.returncode == 0, log.read_text(encoding="utf-8", errors="replace")[-4000:]


def open_app():
    if MAC:
        assert run("open", APP, "--args", "--background").returncode == 0
    else:
        subprocess.Popen([EXE, "--background"])
    until(answers, why="the app did not start its server")


def use_the_server(folder: Path):
    """Asks for an action over the page's own interface, says yes, and sees the result."""
    port = 47910
    server = subprocess.Popen([PYTHON, "-E", "-s", "-B", "-X", "utf8", INSIDE / "app" / "start.py", "serve", "--launcher", "--port", str(port),
                               "--data", folder], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    link = next(line for line in server.stdout if line.startswith("LINK "))[5:].strip()
    page, _, token = link.partition("#")
    with httpx.Client(base_url=page, headers={"Authorization": f"Bearer {token}"}, trust_env=False, timeout=30) as c:
        assert "Laxmana" in c.get("/").text and c.get("/app.js").status_code == c.get("/app.css").status_code == 200
        assert httpx.get(page + "api/status", trust_env=False).status_code == 401
        assert c.post("/api/chat", json={"session_id": "main", "text": "run: echo it-works"}).status_code == 202
        asked = until(lambda: c.get("/api/approvals").json(), why="no question")[0]
        assert "echo it-works" in json.dumps(asked)
        assert c.post(f"/api/approvals/{asked['id']}", json={"digest": asked["digest"], "approve": True}).status_code == 200
        until(lambda: not c.get("/api/status").json()["busy"], why="it never finished")
        said = c.get("/api/sessions/main/messages").json()
        assert "it-works" in said[-1]["content"], said
    step("asks before a command, and runs it after a yes")
    server.stdin.close()
    assert server.wait(20) == 0
    server.stdout.close()


def use_the_python(folder: Path):
    """The parts that need more than a page: packages with their own machine code, and the tool that runs Python programs."""
    code = f'''
import sys, threading
from pathlib import Path
sys.path.insert(0, {str(INSIDE / "app")!r})
from laxmana import config, executor, phones
settings = config.Settings(data_dir=Path({str(folder)!r}))
r = executor.run_python({{"code": "import sys, json; print(sys.executable, 6 * 7)"}}, settings, threading.Event())
assert r["ok"] and r["stdout"].endswith(" 42"), r
assert Path(r["stdout"][:-3]).resolve() == Path(sys.executable).resolve(), r
assert len(phones.certificate(Path({str(folder)!r}))[2]) == 64
import keyring
print("passwords go to", keyring.get_keyring())
assert "fail" not in type(keyring.get_keyring()).__module__, "no password store"
if sys.platform == "win32":
    from laxmana import app_control
    print(app_control.list_windows({{}}, None, None))
'''
    r = run(PYTHON, "-E", "-s", "-B", "-X", "utf8", "-c", code)
    print(r.stdout, end="")
    assert r.returncode == 0, r.stderr
    step("Python programs, certificates and the password store work with what is inside")
    program = INSIDE / "app" / "llama" / ("llama-server" if MAC else "llama-server.exe")
    r = run(program, "--list-devices")
    print(f"        llama.cpp says: {' '.join(r.stdout.split())[:300]}")
    assert r.returncode == 0, r.stderr
    step("llama.cpp is inside, and starts")


WINDOWS = """
import CoreGraphics
import Foundation
let all = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? []
for w in all where w[kCGWindowOwnerName as String] as? String == "Laxmana" && w[kCGWindowLayer as String] as? Int == 0 {
    let size = w[kCGWindowBounds as String] as? [String: Any] ?? [:]
    print(w[kCGWindowNumber as String]!, size["Width"]!, size["Height"]!)
}
"""


def opens_as_an_app():
    """A double click, as a person does it: a window of its own with the page in it, an icon in the Dock, and no browser."""
    look = ROOT / "build" / "windows"
    look.with_suffix(".swift").write_text(WINDOWS, encoding="utf-8")
    r = run("swiftc", "-o", look, look.with_suffix(".swift"))
    assert r.returncode == 0, r.stderr
    log = DATA / "laxmana.log"
    began = time.monotonic()
    assert run("open", APP).returncode == 0
    number, *size = until(lambda: run(look).stdout.split(), 30, "no window of its own")[:3]
    print(f"        a window of {' x '.join(size)} after {time.monotonic() - began:.1f} s")
    kind = run("lsappinfo", "info", "-only", "ApplicationType", "app.laxmana.mac").stdout
    try:
        until(lambda: log.exists() and "own window opened the page" in log.read_text(encoding="utf-8", errors="replace"), 60,
              "the window did not show the page")
        print(f"        the page was in it after {time.monotonic() - began:.1f} s; {kind.strip()}")
    finally:
        time.sleep(3)  # until everything is drawn
        for name, only in (("window", ["-o", "-l", number]), ("screen", [])):
            r = run("screencapture", "-x", *only, ROOT / "build" / f"{name}.png")
            if r.returncode:
                print("        no picture:", r.stderr.strip())
    assert "Foreground" in kind, "no icon in the Dock"
    quit_app()
    step("opens in a window of its own")


@contextlib.contextmanager
def window_with(options: str):
    """Starts the window's browser with these options. GitHub runs everything as administrator, and then WebView2 listens only to a
    policy for the whole computer, not to an environment variable."""
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Policies\Microsoft\Edge\WebView2\AdditionalBrowserArguments", 0,
                            winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY) as k:
        winreg.SetValueEx(k, EXE.name, 0, winreg.REG_SZ, options)
        try:
            yield
        finally:
            winreg.DeleteValue(k, EXE.name)


def reachable(port: int) -> bool:
    with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), 1):
        return True
    return False


def asks_about_the_microphone(app: subprocess.Popen, port: int):
    """In Laxmana's words, again after a no, and not again after a yes. The microphone is one that Edge plays."""
    import ctypes
    from ctypes import wintypes

    from playwright.sync_api import sync_playwright
    user32 = ctypes.windll.user32
    user32.SendMessageW.argtypes = user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_void_p]
    user32.GetDlgItem.argtypes, user32.GetDlgItem.restype = [wintypes.HWND, ctypes.c_int], wintypes.HWND

    def question():
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def each(window, _):
            pid, kind, text = wintypes.DWORD(), ctypes.create_unicode_buffer(50), ctypes.create_unicode_buffer(500)
            user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
            user32.GetClassNameW(window, kind, 50)
            if pid.value == app.pid and kind.value == "#32770" and user32.IsWindowVisible(window):
                user32.SendMessageW(user32.GetDlgItem(window, 0xFFFF), 13, 500, text)  # what it says
                found.append((window, text.value))
            return True
        user32.EnumWindows(each, 0)
        return found and found[0]

    until(lambda: reachable(port), 30, "the window's browser did not open its port for tests")
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        page = browser.contexts[0].pages[0]
        ask = """() => { window.heard = ""; navigator.mediaDevices.getUserMedia({ audio: true }).then(
                 (s) => { s.getTracks().forEach((t) => t.stop()); window.heard = "yes"; }, (e) => { window.heard = e.name; }); }"""
        for answer, button in (("NotAllowedError", 7), ("yes", 6)):
            page.evaluate(ask)
            window, text = until(question, 20, lambda: "no question about the microphone. The page heard: " + repr(page.evaluate("window.heard")))
            assert "May Laxmana use the microphone?" in text and "127.0.0.1" not in text, text
            user32.PostMessageW(window, 0x111, button, None)
            assert until(lambda: page.evaluate("window.heard"), 20, "the answer did not arrive") == answer
        page.evaluate(ask)
        assert until(lambda: page.evaluate("window.heard"), 20, "it asked again after a yes") == "yes" and not question()
        browser.close()  # only the connection
    step("asks about the microphone in its own words")


def opens_in_its_window():
    """The same on Windows. The server writes into the log which window opened the page."""
    began, port = time.monotonic(), 47930
    with window_with(f"--remote-debugging-port={port} --use-fake-device-for-media-stream"):
        app = subprocess.Popen([EXE])
        until(lambda: "own window opened the page" in (DATA / "laxmana.log").read_text(encoding="utf-8", errors="replace")
              if (DATA / "laxmana.log").exists() else False, 90, "the window did not show the page")
        print(f"        the page was in the window after {time.monotonic() - began:.1f} s")
        asks_about_the_microphone(app, port)
        quit_app()
    step("opens in a window of its own")


PRESS = """

async def _press(self):  # what the owner does on the page, in About
    await self.look()
    await self.install(self.version)
Updates.run = _press
"""


def not_replaced() -> str:
    """Where an update got stuck: what lies around, and on a Mac what the app is doing."""
    left = [str(p) for p in (*(DATA / "updates").glob("*"), *APP.parent.glob("Laxmana*"))]
    doing = run("sample", "Laxmana", "1", "-mayDie").stdout[:6000] if MAC else ""
    return f"it was not replaced: {left}\n{doing}"


def updates_itself():
    """What happens after a press on the button, for real: the installed app fetches a newer version, checks who signed it, installs it
    and starts it. Only GitHub and the maintainer's key are played, by a small server here and a key made now."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from describe import describe
    from sign_release import public, signed
    new, key, port = "99.0.0", Ed25519PrivateKey.generate(), 47920
    for name, line in (("pyproject.toml", 'version = "'), ("laxmana/__init__.py", '__version__ = "')):
        f = ROOT / name
        f.write_text(re.sub(f'^{line}[0-9.]+"', f'{line}{new}"', f.read_text(encoding="utf-8"), count=1, flags=re.M), encoding="utf-8")
    build = ROOT / "build"
    with tempfile.TemporaryDirectory() as t:  # it empties its folder first
        keep = [Path(shutil.copy2(f, t)) for f in (*build.glob("*.png"), build / "windows") if f.exists()]
        r = run("uv", "run", "--no-project", "--python", "3.12", "python", ROOT / "packaging" / "build.py", seconds=900)
        assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
        for f in keep:
            shutil.copy2(f, build)
    dist, root = ROOT / "dist", f"http://127.0.0.1:{port}/"
    (dist / "laxmana-update.json").write_text(signed(describe(dist), new, key), encoding="utf-8")
    (dist / "latest").write_text(json.dumps({"tag_name": f"v{new}", "body": "Newer", "assets": [
        {"name": f.name, "browser_download_url": root + f.name} for f in dist.iterdir()]}), encoding="utf-8")
    feed = http.server.ThreadingHTTPServer(("127.0.0.1", port), functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(dist)))
    threading.Thread(target=feed.serve_forever, daemon=True).start()

    inside = INSIDE / "app" / "laxmana"
    for old in (inside / "__pycache__").glob("updates.*"):  # it would be used without a look at the changed file
        old.unlink()
    text = (inside / "updates.py").read_text(encoding="utf-8")
    text = re.sub('^KEY = "[^"]*"', f'KEY = "{public(key)}"', re.sub('^FEED = "[^"]*"', f'FEED = "{root}latest"', text, flags=re.M), flags=re.M)
    (inside / "updates.py").write_text(text + PRESS, encoding="utf-8")

    def version() -> str:
        try:
            return (inside / "__init__.py").read_text(encoding="utf-8")
        except OSError:
            return ""  # just being replaced
    assert new not in version()
    began = time.monotonic()
    open_app()
    until(lambda: new in version(), 240, not_replaced)
    until(answers, 90, "the new version did not start by itself")
    print(f"        updated and running again after {time.monotonic() - began:.0f} s")
    assert public(key) not in (inside / "updates.py").read_text(encoding="utf-8")
    if MAC:
        r = run("codesign", "--verify", "--deep", "--strict", APP)
        assert r.returncode == 0, r.stderr
        until(lambda: run(build / "windows").stdout.split(), 30, "no window after the update")
    until(lambda: not list((DATA / "updates").glob("*")), 60, "the downloaded file stays behind")
    feed.shutdown()
    quit_app()
    step("installs an update by itself, and starts again")


def quit_app():
    if MAC:
        r = run("osascript", "-e", 'tell application id "app.laxmana.mac" to quit', seconds=60)
        if r.returncode:  # this computer may not allow it. Ending the app has to stop the server too.
            print("osascript:", r.stderr.strip())
            run("pkill", "-x", "Laxmana")
    else:
        assert run(EXE, "--quit", seconds=60).returncode == 0
    until(lambda: not answers(), 30, "the server went on without the app")


def main():
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("This installs and removes Laxmana. It is for GitHub's computers.")
    install()
    step("installs")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:
        use_the_server(Path(t))
        use_the_python(Path(t))

    if MAC:
        opens_as_an_app()
    else:
        opens_in_its_window()
    open_app()
    assert httpx.get(f"http://127.0.0.1:{PORT}/", trust_env=False).status_code == 200
    step("the app starts it")
    if not MAC:
        assert run(EXE, "--background", seconds=30).returncode == 0
        step("a second start hands over to the first")
    assert (DATA / "laxmana.log").exists(), list(DATA.iterdir())
    quit_app()
    step("quits, and takes the server with it")

    note = DATA / "note.txt"
    note.write_text("mine", encoding="utf-8")
    open_app()
    if MAC:
        quit_app()
        run("rm", "-rf", APP)
    install()  # on Windows over the running one
    if not MAC:
        until(lambda: not answers(), 30, "the old version still runs")
    open_app()
    quit_app()
    step("an update by hand keeps the data")
    updates_itself()
    assert note.read_text(encoding="utf-8") == "mine"

    if MAC:
        r = run("codesign", "--verify", "--deep", "--strict", APP)
        assert r.returncode == 0, "using it changed the app: " + r.stderr
        run("rm", "-rf", APP)
    else:
        run(APP / "unins000.exe", "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART")
        until(lambda: not APP.exists(), 60, f"left behind: {list(APP.rglob('*'))[:20] if APP.exists() else ''}")
    assert note.read_text(encoding="utf-8") == "mine"
    step("removing it keeps the data too")


if __name__ == "__main__":
    main()
