"""Installs the finished download like a user would, uses it, updates it and removes it. For GitHub's computers only, because it
changes the computer it runs on:

    uv run --frozen --group page python packaging/try_it.py"""

import contextlib
import functools
import hashlib
import http.server
import json
import os
import re
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx

ROOT = Path(__file__).resolve().parent.parent
MAC = sys.platform == "darwin"
PORT = 47800
if MAC:
    APP = Path("/Applications/Laxmana.app")
    INSIDE, DATA = APP / "Contents" / "Resources", Path.home() / "Library" / "Application Support" / "Laxmana"
    PYTHON, EXE, SERVER = INSIDE / "python" / "bin" / "python3", APP / "Contents" / "MacOS" / "Laxmana", INSIDE / "app" / "laxmana"
else:
    LOCAL = Path(os.environ["LOCALAPPDATA"])
    APP = INSIDE = LOCAL / "Programs" / "Laxmana"
    DATA, PYTHON, EXE, SERVER = LOCAL / "Laxmana", INSIDE / "python" / "python.exe", APP / "Laxmana.exe", INSIDE / "app" / "laxmana.exe"
CARGO = ROOT / "rust" / "Cargo.toml"
VERSION = re.search(r'^version = "([\d.]+)"', CARGO.read_text(encoding="utf-8"), re.M).group(1)
PAGE = "https://github.com/venkattejaa/laxmana/releases/download/"
# The newest one in Python that was published for this system.
OLD, OLD_FILE, OLD_SHA256 = (("0.2.1", "Laxmana-0.2.1-Mac-AppleSilicon.dmg", "8a69b8768e42418b7321133301921f2b6eea327082a06e425e10bd8d3b9a5e9d") if MAC else
                             ("0.3.4", "Laxmana-0.3.4-Windows-Setup.exe", "2955f80a2509828cdaf8f16973cd729e05d326aef0e444da53dfeb42054e4655"))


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


def install(folder: Path = ROOT / "dist"):
    if MAC:
        image = next(folder.glob("*.dmg"))
        with tempfile.TemporaryDirectory() as there:
            r = run("hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", there, image)
            assert r.returncode == 0, r.stderr
            assert os.readlink(Path(there) / "Applications") == "/Applications"
            assert run("ditto", Path(there) / "Laxmana.app", APP).returncode == 0
            run("hdiutil", "detach", "-force", there)
        r = run("codesign", "--verify", "--deep", "--strict", APP)
        assert r.returncode == 0, r.stderr
    else:
        setup, log = next(folder.glob("*-Setup.exe")), ROOT / "build" / "setup.log"
        r = run(setup, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", f"/LOG={log}")
        assert r.returncode == 0, log.read_text(encoding="utf-8", errors="replace")[-4000:]


def open_app():
    if MAC:
        assert run("open", APP, "--args", "--background").returncode == 0
    else:
        subprocess.Popen([EXE, "--background"])
    until(answers, why="the app did not start its server")


class Server:
    """One that this file starts itself, to know its private link. It prints what the window's program reads."""

    def __init__(self, argv: list, folder: Path, port: int):
        self.process = subprocess.Popen([*argv, "serve", "--launcher", "--port", str(port), "--data", folder], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, text=True, encoding="utf-8")
        self.said: list[str] = []
        threading.Thread(target=lambda: self.said.extend(line.strip() for line in iter(self.process.stdout.readline, "")), daemon=True).start()
        self.link = until(lambda: next((s[5:] for s in list(self.said) if s.startswith("LINK ")), ""), 60, lambda: f"no link: {self.said}")
        self.page, _, token = self.link.partition("#")
        self.client = httpx.Client(base_url=self.page, headers={"Authorization": f"Bearer {token}"}, trust_env=False, timeout=30)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.client.close()
        self.process.stdin.close()
        try:
            assert self.process.wait(20) == 0
        finally:
            self.process.kill()

    def ask(self, text: str, chat="main") -> str:
        assert self.client.post("/api/chat", json={"session_id": chat, "text": text}).status_code == 202
        return chat

    def answer(self, chat="main") -> str:
        until(lambda: not self.client.get("/api/status").json()["busy"], why="it never finished")
        return self.client.get(f"/api/sessions/{chat}/messages").json()[-1]["content"]


def use_the_server(folder: Path):
    """Asks for an action over the page's own interface, says yes, and sees the result."""
    folder, mine = folder / "data", folder / "mine"  # apart, because Laxmana never writes into its own data for a model
    folder.mkdir()
    mine.mkdir()
    (folder / "config.json").write_text(json.dumps({"roots": [str(mine)]}), encoding="utf-8")
    assert run(SERVER, "--version").stdout.strip() == f"Laxmana {VERSION}"
    with Server([SERVER], folder, 47910) as s:
        c = s.client
        assert "Laxmana" in c.get("/").text and c.get("/app.js").status_code == c.get("/app.css").status_code == 200
        assert httpx.get(s.page + "api/status", trust_env=False).status_code == 401
        s.ask("write notes.txt: it works")
        asked = until(lambda: c.get("/api/approvals").json(), why="no question")[0]
        assert "it works" in json.dumps(asked) and not (mine / "notes.txt").exists()
        until(lambda: "WAITING 1" in s.said, 10, lambda: f"the window was not told: {s.said}")
        assert c.post(f"/api/approvals/{asked['id']}", json={"digest": asked["digest"], "approve": True}).status_code == 200
        until(lambda: "WAITING 0" in s.said, 10, lambda: f"the window was not told: {s.said}")
        print("        it said:", s.answer())
        assert (mine / "notes.txt").read_text(encoding="utf-8") == "it works"
        step("asks before it writes a file, and does it after a yes")
        assert c.get("/api/update").json()["now"] == VERSION
    step("ends when the window does")


def use_llama():
    program = INSIDE / "app" / "llama" / ("llama-server" if MAC else "llama-server.exe")
    r = run(program, "--list-devices")
    print(f"        llama.cpp says: {' '.join(r.stdout.split())[:300]}")
    assert r.returncode == 0, r.stderr
    if not MAC:  # GitHub's computers have them anyway, a new Windows does not
        assert {"msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"} <= {f.name.lower() for f in program.parent.iterdir()}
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


@contextlib.contextmanager
def published(key):
    """The finished download on a small server here, as GitHub would have it, and signed with a key made now."""
    from describe import describe
    from sign_release import signed
    dist, port = ROOT / "dist", 47920
    root = f"http://127.0.0.1:{port}/"
    (dist / "laxmana-update.json").write_text(signed(describe(dist), VERSION, key), encoding="utf-8")
    (dist / "latest").write_text(json.dumps({"tag_name": f"v{VERSION}", "body": "Newer", "assets": [
        {"name": f.name, "browser_download_url": root + f.name} for f in dist.iterdir()]}), encoding="utf-8")
    feed = http.server.ThreadingHTTPServer(("127.0.0.1", port), functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(dist)))
    threading.Thread(target=feed.serve_forever, daemon=True).start()
    try:
        yield root + "latest"
    finally:
        feed.shutdown()


def server_version() -> str:
    with contextlib.suppress(OSError, subprocess.SubprocessError):  # just being replaced
        return run(SERVER, "--version", seconds=20).stdout.strip().removeprefix("Laxmana ")
    return ""


def wait_for_the_new_one():
    began = time.monotonic()
    until(lambda: SERVER.exists() and server_version() == VERSION, 240, not_replaced)
    until(lambda: (DATA / "version.txt").read_text(encoding="utf-8").strip() == VERSION and answers(), 90, "the new version did not start by itself")
    print(f"        updated and running again after {time.monotonic() - began:.0f} s")
    until(lambda: not list((DATA / "updates").glob("*")), 60, "the downloaded file stays behind")


def follows_the_python_version(key):
    """Somebody has the last version that was written in Python, with a chat, something remembered and a paired phone. On Windows that
    version fetches and installs this one by itself. The one for the Mac could not do that yet, so there it is replaced by hand."""
    print(f"        getting {OLD_FILE}")
    data = httpx.get(f"{PAGE}v{OLD}/{OLD_FILE}", follow_redirects=True, timeout=120).raise_for_status().content
    assert hashlib.sha256(data).hexdigest() == OLD_SHA256
    with tempfile.TemporaryDirectory() as t:
        (Path(t) / OLD_FILE).write_bytes(data)
        install(Path(t))
    old = [PYTHON, "-E", "-s", "-B", "-X", "utf8", INSIDE / "app" / "start.py"]
    r = run(*old[:-1], "-c", f"import sys; sys.path.insert(0, {str(INSIDE / 'app')!r}); from pathlib import Path; from laxmana.store import Store; "
            f"p = Path({str(DATA)!r}); p.mkdir(parents=True, exist_ok=True); s = Store(p / 'laxmana.db'); "
            "s._db.execute(\"INSERT INTO memory VALUES('Likes masala dosa')\"); s._db.commit(); s.close()")
    assert r.returncode == 0, r.stderr
    with Server(old, DATA, PORT) as s:
        s.ask("hello from before")
        before = s.answer()
        r = s.client.post("/api/phone", json={"on": True})
        assert r.status_code == 200, r.text
        link = parse_qs(urlsplit(s.client.post("/api/pair/start").json()["link"]).query)
        phone, sign = link["u"][0], link["f"][0]
        with httpx.Client(base_url=phone, verify=False, trust_env=False, timeout=30) as c:
            token = c.post("/api/pair", json={"code": link["c"][0], "name": "Test phone"}).json()["token"]
    if MAC:
        run("rm", "-rf", APP)
        install()
        open_app()
        until(lambda: (DATA / "version.txt").exists() and (DATA / "version.txt").read_text(encoding="utf-8").strip() == VERSION, 60, "it did not start")
    else:
        with published(key) as feed:
            from sign_release import public
            inside = INSIDE / "app" / "laxmana"
            for f in (inside / "__pycache__").glob("updates.*"):  # it would be used without a look at the changed file
                f.unlink()
            text = (inside / "updates.py").read_text(encoding="utf-8")
            text = re.sub('^KEY = "[^"]*"', f'KEY = "{public(key)}"', re.sub('^FEED = "[^"]*"', f'FEED = "{feed}"', text, flags=re.M), flags=re.M)
            (inside / "updates.py").write_text(text + PRESS, encoding="utf-8")
            open_app()
            wait_for_the_new_one()
    assert not PYTHON.exists(), "the old Python stays behind"
    with httpx.Client(base_url=phone, headers={"Authorization": f"Bearer {token}"}, verify=False, trust_env=False, timeout=30) as c:
        def said():
            with contextlib.suppress(httpx.HTTPError):
                r = c.get("/api/sessions/main/messages")
                return [m["content"] for m in r.json()] if r.status_code == 200 else None
        assert until(said, 30, "the paired phone does not get in any more") == ["hello from before", before]
    host = urlsplit(phone)
    shown = ssl.PEM_cert_to_DER_cert(ssl.get_server_certificate((host.hostname, host.port)))
    assert hashlib.sha256(shown).hexdigest() == sign, "another certificate, so every phone would have to be paired again"
    quit_app()
    with contextlib.closing(sqlite3.connect(DATA / "laxmana.db")) as db:
        assert db.execute("SELECT fact FROM memory").fetchall() == [("Likes masala dosa",)]
    step(f"takes the place of {OLD}, with its chats, memory and paired phone")


def updates_itself(key):
    """What happens after a press on the button, for real: an older one fetches the finished download, checks who signed it, installs
    it and starts it. The older one is this one with a lower version, a server here in place of GitHub, and another key."""
    from build import flags
    from sign_release import public
    text = CARGO.read_text(encoding="utf-8")
    CARGO.write_text(re.sub('^version = "[^"]*"', 'version = "0.3.9"', text, count=1, flags=re.M), encoding="utf-8")
    with published(key) as feed:
        env = {**flags(), "LAXMANA_TEST_UPDATE_FEED": feed, "LAXMANA_TEST_UPDATE_KEY": public(key)}
        r = subprocess.run(["cargo", "build", "--release", "--bin", "laxmana"], cwd=ROOT / "rust", env=env, capture_output=True, text=True, encoding="utf-8")
        assert r.returncode == 0, r.stderr[-3000:]
        CARGO.write_text(text, encoding="utf-8")
        shutil.copy2(ROOT / "rust" / "target" / "release" / SERVER.name, SERVER)
        if MAC:
            for what in (SERVER, APP):
                r = run("codesign", "--force", "--sign", "-", *(["--identifier", "app.laxmana.mac"] if what == APP else []), what)
                assert r.returncode == 0, r.stderr
        assert server_version() == "0.3.9"
        open_app()
        wait_for_the_new_one()
    assert public(key).encode() not in SERVER.read_bytes()
    if MAC:
        r = run("codesign", "--verify", "--deep", "--strict", APP)
        assert r.returncode == 0, r.stderr
        until(lambda: run(ROOT / "build" / "windows").stdout.split(), 30, "no window after the update")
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
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    key = Ed25519PrivateKey.generate()
    follows_the_python_version(key)
    install()
    step("installs")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:
        use_the_server(Path(t))
    use_llama()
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
    updates_itself(key)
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
    try:
        main()
    except BaseException as e:  # as a note on the run, because the whole log can only be read by who is signed in
        where = " < ".join(f"{f.name}:{f.lineno}" for f in reversed(traceback.extract_tb(e.__traceback__)[-4:]))
        print(f"::error::{type(e).__name__} at {where}: {str(e)[-3000:]}".replace("%", "%25").replace("\r", "").replace("\n", "%0A"), flush=True)
        raise
