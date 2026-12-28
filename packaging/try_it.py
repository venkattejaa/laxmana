"""Installs the finished download like a user would, uses it, updates it and removes it. For GitHub's computers only, because it
changes the computer it runs on:

    uv run --frozen python packaging/try_it.py"""

import json
import os
import socket
import subprocess
import sys
import tempfile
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
    raise SystemExit(f"FAILED  waited {seconds} seconds: {why}")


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
    step("an update keeps the data")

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
