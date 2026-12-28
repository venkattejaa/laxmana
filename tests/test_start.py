"""Starting Laxmana from the command line, on this computer only."""

import argparse
import asyncio
import os
import re
import socket
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

import httpx
import pytest

from laxmana import __main__ as start


@pytest.fixture
def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def options(tmp_path, port, **more):
    return argparse.Namespace(**{"data": tmp_path, "provider": "fake", "port": port, "lan": None, "open": False, "launcher": False, **more})


def test_a_second_start_says_why_and_never_claims_to_run(tmp_path, free_port, capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["laxmana", "serve", "--provider", "fake", "--port", str(free_port), "--data", str(tmp_path)])
    with socket.create_server(("127.0.0.1", free_port)):
        with pytest.raises(SystemExit) as e:
            start.main()
    assert f"Port {free_port} is already in use" in str(e.value) and "--port" in str(e.value)
    assert capsys.readouterr().out == ""


def test_an_address_of_another_computer(tmp_path, free_port):
    with pytest.raises(RuntimeError, match="not an address of this computer"):
        asyncio.run(start.serve(options(tmp_path, free_port, lan="100.127.255.254")))


@pytest.mark.parametrize("opens", [True, False])
def test_open_shows_the_page_with_a_link_that_works(tmp_path, free_port, capsys, monkeypatch, opens):
    links = []
    monkeypatch.setattr(start.webbrowser, "open", lambda link: links.append(link) or opens)

    async def go():
        running = asyncio.create_task(start.serve(options(tmp_path, free_port, open=True)))
        for _ in range(200):
            await asyncio.sleep(0.05)
            if links:
                break
        link = links[0]
        if os.name != "nt":  # the browser gets a private file, because others could read a link in the list of programs
            door = Path(url2pathname(urlsplit(link).path))
            assert "#" not in link and door.stat().st_mode & 0o077 == 0
            link = re.search(r"url=([^\"]+)", door.read_text(encoding="utf-8")).group(1)
        page, _, token = link.partition("#")
        async with httpx.AsyncClient(base_url=page, trust_env=False) as client:
            assert (await client.get("/")).status_code == 200
            assert (await client.get("/api/status", headers={"Authorization": f"Bearer {token}"})).status_code == 200
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
        if os.name != "nt":
            assert token not in door.read_text(encoding="utf-8")
        return link
    link = asyncio.run(go())
    out = capsys.readouterr().out
    assert re.search(r"http://127\.0\.0\.1:\d+/#\S+", out).group() == link
    assert ("open the link yourself" in out) != opens


def test_without_open_no_browser_is_started(tmp_path, free_port, monkeypatch):
    monkeypatch.setattr(start.webbrowser, "open", lambda link: pytest.fail("opened"))

    async def go():
        running = asyncio.create_task(start.serve(options(tmp_path, free_port)))
        await asyncio.sleep(1)
        assert not running.done()
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
    asyncio.run(go())


def launched(tmp_path, port):
    return subprocess.Popen([sys.executable, "-m", "laxmana", "serve", "--launcher", "--port", str(port), "--data", str(tmp_path)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")


def said(server, word):
    for line in server.stdout:
        if line.startswith(word + " "):
            return line.strip().removeprefix(word + " ")
    pytest.fail(f"it ended without {word}")


def test_the_installed_app_starts_it_and_stops_it(tmp_path, free_port):
    first = launched(tmp_path / "one", free_port)
    try:
        page, _, token = said(first, "LINK").partition("#")
        r = httpx.get(page + "api/status", headers={"Authorization": f"Bearer {token}"}, trust_env=False)
        assert r.status_code == 200

        second = launched(tmp_path / "two", free_port)
        problem = said(second, "ERROR")
        assert f"Port {free_port} is already in use" in problem and "config.json" in problem
        assert second.wait(10) == 1
        second.communicate()

        with httpx.stream("GET", page + "api/events", headers={"Authorization": f"Bearer {token}"}, trust_env=False) as open_page:
            assert next(open_page.iter_lines()) == "event: ready"
            first.stdin.close()  # what the app does, and what happens if it crashes
            assert first.wait(15) == 0
    finally:
        first.kill()
        first.stdout.close()
    with socket.create_server(("127.0.0.1", free_port)):
        pass
    assert (tmp_path / "one" / "laxmana.log").read_text(encoding="utf-8") == "", "an open page makes no trouble"


def test_the_installed_app_hears_when_a_request_waits(tmp_path, free_port):
    """Its window may be closed, and a request that nobody sees counts as no after two minutes."""
    server = launched(tmp_path, free_port)
    try:
        page, _, token = said(server, "LINK").partition("#")
        with httpx.Client(base_url=page, headers={"Authorization": f"Bearer {token}"}, trust_env=False) as c:
            for answer in (False, True):
                assert c.post("/api/chat", json={"session_id": "main", "text": "run: echo hello"}).status_code == 202
                assert said(server, "WAITING") == "1"
                asked = c.get("/api/approvals").json()[0]
                assert c.post(f"/api/approvals/{asked['id']}", json={"digest": asked["digest"], "approve": answer}).status_code == 200
                assert said(server, "WAITING") == "0"
                while c.get("/api/status").json()["busy"]:
                    pass
        server.stdin.close()
        assert server.wait(15) == 0
    finally:
        server.kill()
        server.stdout.close()
