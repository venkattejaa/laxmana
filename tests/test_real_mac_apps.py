"""The real NOCA on a real Mac, with TextEdit, Calculator and Safari. Set LAXMANA_MAC_APPS=1 to run it: it downloads 77 MB, and it opens,
uses and closes those apps on the Mac it runs on. GitHub's Macs do this after every push (.github/workflows/mac.yml).

It prints much of what it sees, because GitHub rarely has a Mac free: one run should be enough to find out what is wrong."""

import asyncio
import json
import os
import plistlib
import subprocess
import time
from pathlib import Path

import pytest

from laxmana import gate, noca
from laxmana.app_control import Window
from laxmana.config import Settings
from laxmana.store import Store

pytestmark = pytest.mark.skipif(not os.environ.get("LAXMANA_MAC_APPS"), reason="needs LAXMANA_MAC_APPS=1 and a Mac with Apple silicon")


def tell(*command) -> str:
    r = subprocess.run(command, capture_output=True, text=True, timeout=60)
    out = (r.stdout + r.stderr).strip()
    print(f"\n$ {' '.join(command)[:200]} -> {r.returncode}\n{out[:3000]}")
    return out


def start(app: str, *files: str):
    """Not with check=True alone: on GitHub's Mac, opening Chrome once took 20 minutes, until the whole run was stopped."""
    subprocess.run(["open", "-a", app, *files], check=True, timeout=60)


def give_permission():
    """GitHub's own Macs are thrown away after the run, and nobody is there to press the switch in the settings. So this writes what the
    switch writes. It never does that on anybody's own Mac."""
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        return
    database = "/Library/Application Support/com.apple.TCC/TCC.db"
    tell("csrutil", "status")
    tell("sudo", "-n", "sqlite3", database, "INSERT OR REPLACE INTO access(service, client, client_type, auth_value, auth_reason, auth_version, "
         f"indirect_object_identifier, flags) VALUES('kTCCServiceAccessibility', '{noca.helper.program}', 1, 2, 4, 1, 'UNUSED', 0)")
    tell("sudo", "-n", "sqlite3", database, "SELECT client, auth_value FROM access WHERE service = 'kTCCServiceAccessibility'")


def log(helper) -> str:
    files = [helper.folder / "noca.log", *(helper.folder / "logs").glob("*")]
    return "\n".join(f"--- {f.name}\n{f.read_text(errors='replace')}" for f in files if f.is_file())


@pytest.fixture(scope="module")
def helper():
    assert noca.possible(), "this needs a Mac with Apple silicon"
    tell("sw_vers")
    noca.helper.turn_off()
    began = time.monotonic()
    noca.helper.turn_on()
    while noca.helper.getting is not None:
        time.sleep(0.2)
    assert not noca.helper.problem and noca.helper.program.is_file(), noca.helper.problem
    print(f"\ninstalled in {time.monotonic() - began:.0f} s, sha256 of the program: {noca._digest(noca.helper.program)}")
    tell("vtool", "-show-build", str(noca.helper.program))  # the oldest macOS it is made for
    tell("codesign", "-dv", str(noca.helper.program))
    yield noca.helper
    noca.helper.turn_off()
    assert subprocess.run(["launchctl", "print", f"{noca.helper.domain}/{noca.LABEL}"], capture_output=True).returncode, "it still runs"


@pytest.fixture(scope="module")
def first(helper):
    """What it says before macOS allows anything."""
    began = time.monotonic()
    now = helper.state()
    print(f"\nstarted in {time.monotonic() - began:.1f} s: {now}\n{log(helper)[-3000:]}")
    return now


@pytest.fixture(scope="module")
def after(helper, first):
    """What it says once macOS allows it."""
    give_permission()
    end = time.monotonic() + 20
    while (now := helper.state())["state"] != "on" and time.monotonic() < end:
        time.sleep(1)
    if now["state"] != "on":
        helper.stop()  # a program may have to start again to notice it
        now = helper.state()
        print("\nit needed a new start:", now)
    if now["state"] != "on" and helper.client:
        print(json.dumps(helper.ask("GET", "/health/ready"), indent=1)[:6000], log(helper)[-3000:])
    return now


@pytest.fixture
def do(after, tmp_path):
    if after["state"] != "on":
        pytest.skip("macOS did not allow the helper to use other apps, see the test about that")
    store = Store(tmp_path / "t.db")
    g = gate.Gate(Settings(data_dir=tmp_path, approval_seconds=20), store, lambda e: e["type"] == "approval" and g.answer(
        e["approval"]["id"], e["approval"]["digest"], True, "test"))
    yield lambda tool, **args: asyncio.run(g.dispatch("s", tool, args))
    store.close()


def wait_for(do, title):
    end = time.monotonic() + 40
    while time.monotonic() < end:
        r = do("list_windows")
        if any(title in w for w in r.get("windows", [])):
            return r
        time.sleep(1)
    pytest.fail(json.dumps(r) + json.dumps(noca.helper.ask("GET", "/accessibility/roots", params={"include_transient": "true", "limit": 500}))[:6000])


def raw(helper, title) -> list[dict]:
    """The window as NOCA describes it."""
    root = next(r for r in helper.windows() if title in r.get("title", ""))
    print("\n", json.dumps(root))
    nodes = helper.ask("POST", "/accessibility/snapshot", json={"scope": {"type": "root", "root_id": root["root_id"]}, "view": "tree"})["state"]
    print(json.dumps(nodes["truncation"]))
    for n in nodes["outline"][:80]:
        print("  " * n["depth"], n["role"], {k: n[k].get("value") for k in ("name", "description", "value") if n[k].get("status") == "present"},
              n["states"], n["actions"])
    return nodes["outline"]


def test_the_apps_on_this_mac_have_the_names_that_the_rules_expect():
    seen = {}
    for folder in ("/System/Applications", "/System/Applications/Utilities", "/Applications", "/System/Library/CoreServices", "/System/Cryptexes/App/System/Applications"):
        for info in sorted(Path(folder).glob("*.app/Contents/Info.plist")):
            try:
                bundle = plistlib.loads(info.read_bytes()).get("CFBundleIdentifier", "")
            except (plistlib.InvalidFileException, OSError):
                continue
            seen[info.parts[-3][:-4]] = (bundle, Window("r", 1, "Title", "App", bundle).off_limits)
    for app, (bundle, off) in seen.items():
        print("off limits" if off else "can be used", app, bundle)
    fine = {"TextEdit", "Notes", "Reminders", "Safari", "Mail", "Calendar", "Calculator", "Finder", "Preview", "Photos", "Messages", "Contacts", "Music"}
    never = {"Terminal", "System Settings", "Shortcuts", "Script Editor", "Automator", "Passwords", "Activity Monitor", "Keychain Access", "Console", "PowerShell",
             "Disk Utility", "Visual Studio Code", "Xcode"}
    wrong = {app: seen[app] for app in seen if app in fine and seen[app][1] or app in never and not seen[app][1]}
    assert not wrong and len(fine & seen.keys()) > 8 and len(never & seen.keys()) > 4, (wrong, fine - seen.keys(), never - seen.keys())


def test_it_starts_and_says_what_macos_allows(helper, first):
    assert first["state"] in ("blocked", "on"), first  # on: somebody allowed it on this Mac before
    listening = tell("lsof", "-nP", f"-iTCP:{helper.client.base_url.port}", "-sTCP:LISTEN")
    assert "127.0.0.1:" in listening and "*:" not in listening


def test_macos_permission_is_noticed(after):
    assert after["state"] == "on", after


def test_textedit(helper, do, tmp_path):
    file = tmp_path / "laxman trip.txt"
    file.write_text("first line")
    start("TextEdit", str(file))
    try:
        print("\n", wait_for(do, "laxman trip"))
        raw(helper, "laxman trip")
        r = do("read_window", window="laxman trip")
        print(r)
        assert r["ok"] and "first line" in r["controls"], r
        r = do("do_steps", window="laxman trip", steps=[
            {"do": "set_text", "type": "textbox", "name": "", "id": noca.ONLY, "text": "Dosa \u0c28\u0c2e \"x\""}])
        print(r)
        assert r["ok"] and "Dosa \u0c28\u0c2e" in r["controls"], r
    finally:
        subprocess.run(["killall", "TextEdit"], timeout=30)


def test_calculator(helper, do):
    start("Calculator")
    try:
        wait_for(do, "Calculator")
        raw(helper, "Calculator")
        r = do("read_window", window="Calculator")
        print(r)
        assert r["ok"] and "button" in r["controls"], r
        seven = next(line for line in r["controls"].splitlines() if line.startswith(('button "7"', 'button "Seven"', 'button "seven"')))
        r = do("do_steps", window="Calculator", steps=[{"do": "click", "type": "button", "name": seven.split('"')[1]}] * 3)
        print(r)
        assert r["ok"] and "777" in r["controls"], r
    finally:
        subprocess.run(["killall", "Calculator"], timeout=30)


def the_page_is_known_by_its_title(helper, do, tmp_path, browser):
    """Laxmana's own page is off limits also when it is only one of two pages in a window. That needs the title of each page."""
    if browser != "Safari" and not Path(f"/Applications/{browser}.app").exists():
        pytest.skip(f"no {browser} here")
    page = tmp_path / "page.html"
    page.write_text("<!doctype html><title>Dosa prices</title><h1>Today</h1><button onclick=\"document.title='Idli prices'\">Next</button>")
    start(browser, str(page))
    try:
        wait_for(do, "Dosa prices")
        time.sleep(2)
        nodes = raw(helper, "Dosa prices")
        pages = [n for n in nodes if n["role"] in ("web_area", "document")]
        if not pages and browser != "Safari":
            assert not any(n["role"] == "button" and noca._said(n, "name") == "Next" for n in nodes)
            pytest.skip("it shows nothing of a page to helpers like this, so nothing in a page can be used either")
        assert any("Dosa prices" in (noca._said(n, "name"), noca._said(n, "description")) for n in pages), pages
        r = do("do_steps", window="Dosa prices", steps=[{"do": "click", "type": "button", "name": "Next"}])
        print(r)
        assert r["ok"], r
        page.write_text("<!doctype html><title>Request</title><button>Allow once</button>")
        start(browser, str(page))
        time.sleep(4)
        r = do("read_window", window="Request")
        assert not r["ok"] and "off limits" in r["error"], r
    finally:
        subprocess.run(["killall", browser], timeout=30)


def test_safari(helper, do, tmp_path):
    the_page_is_known_by_its_title(helper, do, tmp_path, "Safari")


def test_terminal_is_off_limits(helper, do):
    start("Terminal")
    try:
        time.sleep(5)
        seen = [(r.get("title"), r.get("bundle_id")) for r in helper.windows()]
        print("\n", seen)
        assert any(b == "com.apple.Terminal" for _, b in seen) and not any("Terminal" in w for w in do("list_windows")["windows"]), seen
    finally:
        subprocess.run(["killall", "Terminal"], timeout=30)


def test_looking_is_quick_enough(helper, do):
    began = time.monotonic()
    helper.windows()
    took = time.monotonic() - began
    print(f"\nlisting took {took:.2f} s")
    assert took < 10


def test_chrome(helper, do, tmp_path):  # last, because it is the one that got stuck
    the_page_is_known_by_its_title(helper, do, tmp_path, "Google Chrome")
