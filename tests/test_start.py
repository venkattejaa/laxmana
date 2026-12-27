"""Starting Laxmana from the command line, on this computer only."""

import argparse
import asyncio
import re
import socket
import sys

import httpx
import pytest

from laxmana import __main__ as start


@pytest.fixture
def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def options(tmp_path, port, **more):
    return argparse.Namespace(**{"data": tmp_path, "provider": "fake", "port": port, "lan": None, "open": False, **more})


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
        page, _, token = links[0].partition("#")
        async with httpx.AsyncClient(base_url=page, trust_env=False) as client:
            assert (await client.get("/")).status_code == 200
            assert (await client.get("/api/status", headers={"Authorization": f"Bearer {token}"})).status_code == 200
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
    asyncio.run(go())
    out = capsys.readouterr().out
    assert re.search(r"http://127\.0\.0\.1:\d+/#\S+", out).group() == links[0]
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
