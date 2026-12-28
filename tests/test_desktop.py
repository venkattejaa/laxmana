"""The tools moved over from Jarvis. Nothing here types, takes a screenshot, or changes the volume or clipboard."""

import asyncio
import base64
import threading
import time

import httpx
import pytest

from laxmana import app_control, desktop, executor, gate, readers, web_pages
from laxmana.config import Settings
from laxmana.store import Store

EVIL = "x'); Remove-Item C:\\ #\"$(id)`"
GO = threading.Event()


def script(argv):
    return base64.b64decode(argv[-1]).decode("utf-16-le")


def test_text_never_becomes_part_of_a_script():
    assert EVIL not in script(desktop.notify_argv("Windows", EVIL, EVIL))
    assert EVIL not in script(desktop.screenshot_argv("Windows", EVIL)[0])
    assert desktop.notify_argv("Linux", EVIL, "-x") == ["notify-send", "--", EVIL, "-x"]
    assert desktop.notify_argv("Darwin", EVIL, "m")[-2:] == [EVIL, "m"]


@pytest.mark.skipif(executor.OS != "Windows", reason="Windows only")
def test_encoded_text_arrives_unchanged():
    text = EVIL + " నమస్తే\nline 2"
    assert desktop._powershell(f"[Console]::Out.Write({desktop._ps_text(text)})", GO)["stdout"].replace("\r\n", "\n") == text


def test_longest_text_fits_on_a_windows_command_line():
    argv = executor.shell_argv("Windows", f"Set-Clipboard -Value ({desktop._ps_text('అ' * 1000)})")
    assert len(" ".join(argv)) < 32_000
    argv = executor.shell_argv("Windows", f"Set-Clipboard -Value ({desktop._ps_text('x' * 3000)})")
    assert len(" ".join(argv)) < 32_000


@pytest.mark.parametrize("tool,args,ok", [
    ("set_volume", {"change": "55"}, True), ("set_volume", {"change": "mute"}, True), ("set_volume", {"change": "101"}, False),
    ("set_volume", {"change": "5; calc"}, False), ("set_timer", {"after": "0 s", "message": "x"}, False),
    ("set_timer", {"after": "25 hours", "message": "x"}, False), ("set_timer", {"after": "-5 minutes", "message": "x"}, False),
    ("set_timer", {"after": "10", "message": "x"}, False), ("set_timer", {"after": "10 minutes; calc", "message": "x"}, False),
    ("set_timer", {"after": "10 minutes", "message": "x"}, True), ("set_timer", {"after": "24 hours", "message": "x"}, True),
    ("press_key", {"window": "Notepad", "keys": "Ctrl + Shift + S"}, True), ("press_key", {"window": "Notepad", "keys": "win+r"}, False),
    ("press_key", {"window": "Notepad", "keys": "ctrl"}, False), ("media_control", {"action": "eject"}, False),
    ("read_web_page", {"url": "file:///C:/x"}, False), ("read_web_page", {"url": "http://a@b.com/"}, False),
    ("read_web_page", {"url": "http://example.com:8080/"}, False), ("read_web_page", {"url": "https://example.com/a?b=c"}, True),
])
def test_arguments_are_checked_before_asking(tool, args, ok):
    assert (gate.TOOLS[tool].check(args) is None) == ok


# Typing

NOTEPAD = app_control.Window(5, 50, "a.txt - Notepad", "notepad.exe")
OTHER = app_control.Window(6, 60, "a.txt - Notepad", "chrome.exe")  # a web page can copy the title
APPROVED = {"window": "notepad", "window title": NOTEPAD.title, "window id": NOTEPAD.id}


@pytest.fixture
def typing(monkeypatch):
    state = {"front": OTHER, "target": NOTEPAD, "sent": []}
    monkeypatch.setattr(executor, "OS", "Windows")
    monkeypatch.setattr(desktop, "WAIT_FOR_WINDOW", 0.3)
    monkeypatch.setattr(app_control, "front_window", lambda: state["front"])
    monkeypatch.setattr(app_control, "_describe", lambda handle: state["target"])
    monkeypatch.setattr(desktop, "_bring_forward", lambda handle: None)
    monkeypatch.setattr(desktop, "_send", lambda events: state["sent"].append(events) or True)
    return state


def test_nothing_is_typed_into_the_wrong_window(typing):
    assert not desktop.type_text({**APPROVED, "text": "hi"}, None, GO)["ok"]
    assert not desktop.press_key({**APPROVED, "keys": "enter"}, None, GO)["ok"]
    typing["target"] = typing["front"] = app_control.Window(5, 50, "other.txt - Notepad", "notepad.exe")
    with pytest.raises(app_control.Blocked):  # it changed between the approval and now
        desktop.type_text({**APPROVED, "text": "hi"}, None, GO)
    assert typing["sent"] == []


def test_typing_stops_when_the_window_changes(typing, monkeypatch):
    typing["front"] = NOTEPAD

    def send(events):
        typing["sent"].append(events)
        typing["front"] = OTHER
        return True
    monkeypatch.setattr(desktop, "_send", send)
    r = desktop.type_text({**APPROVED, "text": "y" * 100}, None, GO)
    assert not r["ok"] and "20 characters" in r["error"] and len(typing["sent"]) == 1


def test_typed_events(typing):
    typing["front"] = NOTEPAD
    assert desktop.type_text({**APPROVED, "text": "é\n😀"}, None, GO)["typed"] == 3
    letter, enter, smiley = typing["sent"]
    assert letter == [(0, 0xE9, 4), (0, 0xE9, 6)] and enter == [(0x0D, 0, 0), (0x0D, 0, 2)]
    assert smiley == [(0, 0xD83D, 4), (0, 0xD83D, 6), (0, 0xDE00, 4), (0, 0xDE00, 6)]
    desktop.press_key({**APPROVED, "keys": "ctrl+s"}, None, GO)
    assert typing["sent"][3] == [(0x11, 0, 0), (0x53, 0, 0), (0x53, 0, 2), (0x11, 0, 2)]


def test_nothing_is_typed_after_enter_closed_the_window(typing, monkeypatch):
    typing["front"] = NOTEPAD

    def send(events):
        typing["sent"].append(events)
        if events[0][0] == 0x0D:
            typing["front"] = OTHER
        return True
    monkeypatch.setattr(desktop, "_send", send)
    r = desktop.type_text({**APPROVED, "text": "hi\nthere"}, None, GO)
    assert not r["ok"] and "3 characters" in r["error"] and len(typing["sent"]) == 2


# Web pages

def page(handler, url="https://example.com/a", ip="93.184.215.14", monkeypatch=None):
    monkeypatch.setattr(web_pages.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", (ip, 0))])
    return web_pages.read_web_page({"url": url}, None, threading.Event(), httpx.MockTransport(handler))


@pytest.mark.parametrize("ip", ["127.0.0.1", "192.168.1.1", "10.0.0.5", "169.254.169.254", "100.64.0.1", "0.0.0.0",
                                "::1", "fe80::1", "fd00::1", "::ffff:127.0.0.1", "224.0.0.1"])
def test_private_addresses_are_never_contacted(monkeypatch, ip):
    r = page(lambda q: pytest.fail("connected"), ip=ip, monkeypatch=monkeypatch)
    assert "private network" in r["error"]


def test_connects_to_the_checked_address_with_the_right_name(monkeypatch):
    seen = []
    html = ("<title>T &amp; x</title><script>bad()</script><p>Hello <b>world</b></p><svg/><p>End</p>"
            "<a href='/b'>b</a><a href='javascript:x'>j</a>")

    def ok(q):
        seen.append((q.url.host, q.headers["host"], q.extensions["sni_hostname"]))
        return httpx.Response(200, html=html)
    r = page(ok, monkeypatch=monkeypatch)
    assert seen == [("93.184.215.14", "example.com", "example.com")]
    assert (r["title"], r["text"], r["links"]) == ("T & x", "Hello world\nEnd\nbj", ["https://example.com/b"])


def test_redirects_stay_on_the_approved_site(monkeypatch):
    def go(to):
        return lambda q: httpx.Response(302, headers={"location": to}) if q.url.path == "/a" else httpx.Response(200, text="fine")
    assert page(go("https://www.example.com/b"), monkeypatch=monkeypatch)["text"] == "fine"
    assert "another site" in page(go("https://evil.test/?q=1"), monkeypatch=monkeypatch)["error"]
    assert not page(go("file:///etc/passwd"), monkeypatch=monkeypatch)["ok"]


def test_downloads_are_refused_and_large_pages_cut(monkeypatch):
    r = page(lambda q: httpx.Response(200, content=b"MZ", headers={"content-type": "application/octet-stream"}), monkeypatch=monkeypatch)
    assert "not a text page" in r["error"]
    r = page(lambda q: httpx.Response(200, text="x" * 3_000_000), monkeypatch=monkeypatch)
    assert len(r["text"]) == web_pages.MAX_BYTES


# Text search and timers

def test_search_text_skips_private_files(tmp_path):
    root = tmp_path / "docs"
    (root / "sub").mkdir(parents=True)
    (root / "sub/a.txt").write_text("one\nThe Needle here\n")
    (root / ".env").write_text("needle=1")
    (root / "b.bin").write_bytes(b"\0needle")
    s = Settings(data_dir=tmp_path / "data", roots=[root])
    r = readers.search_text({"query": "needle"}, s, None)
    assert r["complete"] and len(r["matches"]) == 1 and r["matches"][0].endswith("a.txt:2: The Needle here")


def test_timer_needs_approval_then_alerts_once(tmp_path, monkeypatch):
    events, shown, store = [], [], Store(tmp_path / "t.db")
    monkeypatch.setattr(desktop, "notify", lambda args, *a: shown.append(args["message"]) or {"ok": True})
    g = gate.Gate(Settings(data_dir=tmp_path, approval_seconds=5), store, events.append)

    async def go(approve):
        loop = asyncio.create_task(g.run_reminders())
        task = asyncio.create_task(g.dispatch("s", "set_timer", {"after": "1 second", "message": "tea"}))
        while not g.pending():
            await asyncio.sleep(0.01)
        a = g.pending()[0]
        g.answer(a["id"], a["digest"], approve, "me")
        await task
        await asyncio.sleep(1.5)
        loop.cancel()
    asyncio.run(go(False))
    assert shown == []
    asyncio.run(go(True))
    assert shown == ["Reminder: tea"] and [e["detail"] for e in events if e["type"] == "notice"] == ["Reminder: tea"]
    assert store.reminders() == [] and [m["content"] for m in store.messages("main")] == ["Reminder: tea"]
    store.close()


@pytest.mark.parametrize("fails", ["raises", "says no"])
def test_reminder_missed_while_off_is_kept_in_the_chat_even_if_nobody_is_connected(tmp_path, monkeypatch, fails):
    first = Store(tmp_path / "t.db")
    first.add_reminder(time.time() - 7200, "call home")
    first.add_reminder(time.time() + 7200, "later")
    first.close()

    def broken(*a):
        if fails == "raises":
            raise OSError("no notifications here")
        return {"ok": False, "error": "x"}
    monkeypatch.setattr(desktop, "notify", broken)
    events, store = [], Store(tmp_path / "t.db")

    async def go():
        loop = asyncio.create_task(gate.Gate(Settings(data_dir=tmp_path), store, events.append).run_reminders())
        await asyncio.sleep(0.3)
        assert not loop.done()  # a failed notification does not end the loop
        loop.cancel()
    asyncio.run(go())
    assert events[0]["detail"].startswith("Reminder: call home (was due ") and events[0]["alert"]
    assert "could not be shown" in events[1]["detail"]
    assert [r["message"] for r in store.reminders()] == ["later"]
    assert [(m["role"], m["content"]) for m in store.messages("main")] == [("assistant", events[0]["detail"])]
    store.close()


@pytest.mark.parametrize("at,ok", [("2020-01-01 10:00", False), ("tomorrow", False), ("2099-01-01 10:00", False),
                                   ("2026-13-01 10:00", False), ("", False),
                                   (time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() + 90_000)), True)])
def test_reminder_time_is_checked_before_asking(at, ok):
    assert (desktop.check_reminder({"at": at}) is None) == ok


def test_warning_is_part_of_what_is_approved(tmp_path):
    store = Store(tmp_path / "t.db")
    g = gate.Gate(Settings(data_dir=tmp_path, approval_seconds=0.2), store, lambda e: None)

    async def go():
        task = asyncio.create_task(g.dispatch("s", "get_clipboard", {}))
        await asyncio.sleep(0.05)
        shown = g.pending()[0]["args"]
        await task
        return shown
    assert "password" in asyncio.run(go())["please note"]
    store.close()


def test_how_long_a_timer_waits():
    for text, seconds in (("10 minutes", 600), ("90 s", 90), ("1 hour 30 minutes", 5400), ("1h30m", 5400), ("2 Hours and 5 min", 7500), ("1.5 hours", 5400)):
        assert desktop.timer_seconds(text) == seconds, text
    for text in ("10", "", "ten minutes", "10 days", "10 minutes ago", "-5 minutes", "5 minutes; calc", "1e3 s"):  # 10 for 10 minutes became ten seconds
        with pytest.raises(ValueError):
            desktop.timer_seconds(text)
