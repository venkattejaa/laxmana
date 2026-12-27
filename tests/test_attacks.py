"""Attacks that worked once, or nearly did. Each test tries one again, so that the hole stays closed. Everything stays on this computer."""

import asyncio
import ipaddress
import os
import re
import socket
import stat
import sys

import httpx
import psutil
import pytest

from laxmana import __main__ as start
from laxmana import config, executor, gate, paths, readers, web_pages
from laxmana.config import Settings
from test_phones import home, run  # noqa: F401
from test_server import bearer, server  # noqa: F401

SECRET = "hunter2hunter2"


@pytest.fixture
def s(tmp_path):
    (tmp_path / "docs").mkdir()
    return Settings(data_dir=tmp_path / "data", roots=[tmp_path / "docs"])


def test_a_stranger_cannot_fill_the_memory(tmp_path, capsys, home):  # noqa: F811
    """Pairing is the only door without a key. It used to take a message of any size."""
    async def use(laptop, connect, said):
        me = psutil.Process()
        before, most = me.memory_info().rss, 0

        async def endless():
            nonlocal most
            for _ in range(500):
                yield b"A" * 100_000
                most = max(most, me.memory_info().rss)
        async with httpx.AsyncClient(base_url=laptop.base_url, trust_env=False, timeout=20) as stranger:
            try:
                assert (await stranger.post("/api/pair", content=endless(), headers={"Content-Type": "application/json"})).status_code == 413
            except httpx.TransportError:
                pass  # the server had hung up already
            assert (await stranger.post("/api/pair", json={"code": "x" * 5000, "name": "x"})).status_code == 413
            assert (await stranger.post("/api/pair", json={"code": "WRONG", "name": "x"})).status_code == 403
        assert most - before < 25_000_000, "50 MB were sent, and it kept them"
        assert (await laptop.post("/api/chat", json={"session_id": "main", "text": "x" * 2_000_000})).status_code == 413
        assert (await laptop.post("/api/chat", json={"session_id": "main", "text": "\u0c30" * 20_000})).status_code == 202, "the longest message fits"
    run(tmp_path, capsys, use)


def test_a_phone_cannot_pose_as_the_laptop_in_the_audit_log(server):  # noqa: F811
    state, _, client = server
    client.post("/api/pair/start", headers=bearer(state.owner_token))
    token = client.post("/api/pair", json={"code": state.pair_code, "name": "lap\u200btop\n"}).json()["token"]
    assert state.store.devices()[0]["name"] == "lap<U+200B>top"
    seen = []
    state.gate.answer = lambda id, digest, approve, who: seen.append(who) or "ok"
    for who in (token, state.owner_token):
        client.post("/api/approvals/x", json={"digest": "", "approve": True}, headers=bearer(who))
    assert seen == ["phone: lap<U+200B>top", "laptop"]


@pytest.mark.parametrize("c", "\u3164\u115f\u1160\uffa0\u2800\u034f\ufe01\U000e0101\u17b4\u180b\u200b\u202e\U000e0041\ufeff\u00ad\u2028\r")
def test_nothing_invisible_in_a_request(c):
    assert gate.visible(f"a{c}b") == f"a<U+{ord(c):04X}>b"


def test_empty_lines_cannot_push_a_command_out_of_sight():
    for gap in ("\n" * 300, "\n \t \n" * 100, "\n\u2003" * 200 + "\n"):
        shown = gate.visible(f"echo hello{gap}format C:")
        assert shown.count("\n") == 2 and "empty lines>" in shown and shown.endswith("format C:")
    assert gate.visible("one\n\n\ntwo \u2764\ufe0f \u0c30\u0c3e\u0c2e") == "one\n\n\ntwo \u2764\ufe0f \u0c30\u0c3e\u0c2e"


@pytest.mark.parametrize("url", ['https://x.example/" -profile C:\\evil "', "https://x.example/ --load-extension=C:\\evil", "https://x.example/\u202egpj.exe",
                                 "https://bank.example@evil.example/", "http://x.example\r\n", "file:///C:/Windows/system32/calc.exe", "https://", "ms-settings:"])
def test_a_link_is_only_a_link(s, url, monkeypatch):
    monkeypatch.setattr(executor, "_open", lambda target: pytest.fail("opened " + ascii(target)))
    assert gate.TOOLS["open_url"].check({"url": url}) and not executor.open_url({"url": url}, s, None)["ok"]


@pytest.mark.parametrize("url", ["https://example.com", "http://localhost:3000/a?b=c&d=%20#top", "https://medium.com/@someone/x", "http://192.168.1.1/",
                                 "https://te.wikipedia.org/wiki/\u0c24\u0c46\u0c32\u0c41\u0c17\u0c41"])
def test_ordinary_links_still_open(s, url, monkeypatch):
    monkeypatch.setattr(executor, "_open", lambda target: {"ok": target == url})
    assert gate.TOOLS["open_url"].check({"url": url}) is None and executor.open_url({"url": url}, s, None)["ok"]


@pytest.mark.parametrize("path", ["WindowsPowerShell/profile.ps1", "PowerShell/Modules/x/x.psm1", "code/Microsoft.PowerShell_profile.ps1", "code/.git/hooks/pre-commit",
                                  "code/.git/config", "code/.GIT/config", "code/.vscode/settings.json", "desktop.ini", "a/Notes.lnk", "a/b.url", "a/b.scf"])
def test_files_that_run_by_themselves_are_not_written(s, path):
    with pytest.raises(paths.Blocked, match="by themselves"):
        paths.resolve(path, s, write=True)
    paths.resolve("code/PowerShell/build.ps1", s, write=True)
    paths.resolve("code/.github/workflows/tests.yml", s, write=True)
    paths.resolve("code/.gitignore", s, write=True)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
@pytest.mark.parametrize("name", ["CON", "nul.txt", "a/COM1", "Aux", "LPT9.log", "com\u00b9"])
def test_device_names_are_not_files(s, name):
    with pytest.raises(paths.Blocked):
        paths.resolve(name, s)


@pytest.mark.skipif(sys.platform == "win32", reason="not on Windows")
def test_a_pipe_does_not_stop_a_search(s):
    os.mkfifo(s.roots[0] / "pipe")
    (s.roots[0] / "a.txt").write_text("needle")
    assert len(readers.search_text({"query": "needle"}, s, None)["matches"]) == 1


@pytest.mark.parametrize("text", [
    f"DB_PASS={SECRET}", f"postgres://admin:{SECRET}@db.example/x", f"Authorization: Bearer {SECRET}xx", f"authorization: basic {SECRET}", f"PASSPHRASE: {SECRET}",
    f"pwd={SECRET}", f"npm_{SECRET}", f"glpat-{SECRET}", f"AWS_SESSION_TOKEN={SECRET}", f"bot_token: {SECRET}", f"PRIVATE_KEY={SECRET}", f"My wifi password is {SECRET}",
    f"<password>{SECRET}</password>", f"xapp-1-{SECRET}", f"SG.{SECRET}.{SECRET}", f"password = 'two words, {SECRET}'", f'{{"client_secret": "a;b {SECRET}"}}'])
def test_more_ways_to_write_a_secret(text):
    assert "hunter2" not in paths.redact(text), paths.redact(text)


@pytest.mark.parametrize("text", ["tests_passed: 12", "max_tokens: 512", "The password is not correct.", "see https://example.com:8080/a@b", "cwd: C:\\work",
                                  "a bearer of good news", "Pass: 3, Fail: 0", "tokens = tokenizer(text)", "https://example.com/?q=a:b"])
def test_ordinary_text_stays_as_it_is(text):
    assert paths.redact(text) == text


@pytest.mark.parametrize("ip", ["64:ff9b::c0a8:101", "2002:c0a8:101::1", "::ffff:192.168.1.1", "::192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "fe80::1", "ff02::1"])
def test_no_detour_into_the_home_network(ip, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", (ip, 80))])
    with pytest.raises(web_pages.Refused, match="private network"):
        web_pages._public_ip("x.example", 80)


def test_a_public_site_works_on_a_mobile_network(monkeypatch):
    ip = str(ipaddress.ip_address(int(ipaddress.ip_address("64:ff9b::")) + int(ipaddress.ip_address("93.184.215.14"))))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", (ip, 80))])
    assert web_pages._public_ip("x.example", 80) == ip


@pytest.mark.skipif(sys.platform == "win32", reason="Windows shows a program's command line only to the same user")
def test_other_users_of_this_computer_never_see_the_link(tmp_path, capsys, home, monkeypatch):  # noqa: F811
    opened = []
    monkeypatch.setattr(start.webbrowser, "open", lambda address: opened.append(address) or True)

    async def use(laptop, connect, said):
        while not opened:
            await asyncio.sleep(0.02)
        page = tmp_path / "open.html"
        assert opened == [page.resolve().as_uri()] and stat.S_IMODE(page.stat().st_mode) == 0o600
        assert re.search(r"http://\S+/#\S+", said).group() in page.read_text(encoding="utf-8")
    run(tmp_path, capsys, use, show=True)
    assert "http" not in (tmp_path / "open.html").read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_documents_in_onedrive_are_found(monkeypatch, tmp_path):
    import winreg
    for value, found in ((r"%USERPROFILE%\OneDrive\Documents", tmp_path / "OneDrive" / "Documents"), (r"\\server\me\Documents", config.Path.home() / "Documents")):
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        monkeypatch.setattr(winreg, "QueryValueEx", lambda key, name, value=value: (value, 2))
        assert config.documents_folder() == (found if "server" not in value else tmp_path / "Documents")
