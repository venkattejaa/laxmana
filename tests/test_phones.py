"""Phone access is opened and closed while Laxmana runs. Only on loopback here, so nothing is reachable from the network."""

import argparse
import asyncio
import json
import re
import socket
import ssl
import sys

import httpx
import pytest

from laxmana import __main__ as start
from laxmana import phones


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def home(tmp_path, monkeypatch):
    """This computer's "network address" is loopback. Change home["address"] to move it to another network."""
    now = {"address": "127.0.0.1"}

    def address(text):
        if not now["address"]:
            raise phones.BadAddress("not connected to a network")
        return now["address"] if text == "auto" else text
    monkeypatch.setattr(phones, "lan_address", address)
    monkeypatch.setattr(phones, "LOOK_EVERY", 0.05)
    now["port"] = free_port()
    (tmp_path / "config.json").write_text(json.dumps({"lan_port": now["port"]}), encoding="utf-8")
    return now


def run(tmp_path, capsys, use, lan=None, show=False):
    """Starts Laxmana as the command does, and calls use(laptop, connect)."""
    async def go():
        options = argparse.Namespace(data=tmp_path, provider="fake", port=free_port(), lan=lan, open=show, launcher=False)
        running, said = asyncio.create_task(start.serve(options)), ""
        while "Phone access" not in said:
            await asyncio.sleep(0.05)
            assert not running.done(), running.exception()
            said += capsys.readouterr().out
        page, token = re.search(r"(http://\S+?)/#(\S+)", said).groups()

        def connect(url, token=""):
            trust = ssl.create_default_context(cafile=str(tmp_path / "tls.crt"))
            trust.check_hostname = False
            return httpx.AsyncClient(base_url=url, verify=trust, trust_env=False, headers={"Authorization": f"Bearer {token}"} if token else {})
        try:
            async with httpx.AsyncClient(base_url=page, trust_env=False, headers={"Authorization": f"Bearer {token}"}) as laptop:
                await use(laptop, connect, said)
        finally:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
    asyncio.run(go())


def test_on_and_off_from_the_page(tmp_path, capsys, home):
    async def use(laptop, connect, said):
        assert "Phone access: off" in said
        assert (await laptop.post("/api/pair/start")).status_code == 409
        on = (await laptop.post("/api/phone", json={"on": True})).json()
        assert on["on"] and on["url"] == f"https://127.0.0.1:{home['port']}"
        code = (await laptop.post("/api/pair/start")).json()["link"]
        assert f"n={phones.local_name()}" in code or not phones.local_name()
        async with connect(on["url"]) as phone:
            token = (await phone.post("/api/pair", json={"code": re.search("c=([^&]+)", code)[1], "name": "Pixel"})).json()["token"]
            phone.headers["Authorization"] = f"Bearer {token}"
            assert (await phone.get("/api/status")).json()["you"] == {"name": "Pixel", "owner": False}
            assert (await phone.get("/api/phone")).status_code == 403 and (await phone.post("/api/phone", json={"on": False})).status_code == 403
            assert (await laptop.post("/api/phone", json={"on": True})).json()["on"], "turning it on twice changes nothing"
            assert (await phone.get("/api/status")).status_code == 200

            stream = asyncio.create_task(phone.get("/api/events", timeout=20))  # a phone is always connected, and must not hold the door open
            await asyncio.sleep(0.2)
            off = await asyncio.wait_for(laptop.post("/api/phone", json={"on": False}, timeout=15), 15)
            assert off.json()["on"] is False
            await asyncio.gather(stream, return_exceptions=True)
        async with connect(on["url"], token) as phone:
            with pytest.raises(httpx.ConnectError):
                await phone.get("/api/status")
        assert (await laptop.get("/api/status")).json()["phone_access"] is False
        assert (await laptop.post("/api/phone", json={"on": True})).json()["on"]
    run(tmp_path, capsys, use)
    assert json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))["phone_access"] is True

    async def again(laptop, connect, said):
        assert f"Phone access: https://127.0.0.1:{home['port']}" in said, "it is on again after a restart"
    run(tmp_path, capsys, again)


@pytest.mark.skipif(sys.platform == "darwin", reason="a Mac has only one loopback address")
def test_it_follows_this_computer_to_another_network(tmp_path, capsys, home):
    async def use(laptop, connect, said):
        home["address"] = "127.0.0.2"
        for _ in range(100):
            await asyncio.sleep(0.05)
            if (now := (await laptop.get("/api/phone")).json()["url"]).startswith("https://127.0.0.2"):
                break
        async with connect(now) as phone:
            assert (await phone.get("/")).status_code == 200
            assert (await phone.get("/", headers={"Host": "evil.example.com"})).status_code == 400
    run(tmp_path, capsys, use, lan="127.0.0.1")


@pytest.mark.skipif(sys.platform == "darwin", reason="a Mac has only one loopback address")
def test_an_address_that_was_picked_is_never_swapped_for_another_network(tmp_path, capsys, home, monkeypatch):
    """Somebody who picks the address of a VPN does not want to be found on the Wi-Fi of a hotel."""
    async def use(laptop, connect, said):
        r = await laptop.post("/api/phone", json={"on": True, "address": "127.0.0.2"})
        assert r.json()["url"].startswith("https://127.0.0.2")
    run(tmp_path, capsys, use)

    async def again(laptop, connect, said):
        assert "Phone access: https://127.0.0.2" in said
        home["address"] = "127.0.0.3"
        await asyncio.sleep(0.4)
        assert (await laptop.get("/api/phone")).json()["url"].startswith("https://127.0.0.2")
    run(tmp_path, capsys, again)

    away, listen, is_here = [True], phones.listen, phones.is_here

    def gone(host, *rest):
        if away[0] and host == "127.0.0.2":
            raise RuntimeError("127.0.0.2 is not an address of this computer")
        return listen(host, *rest)
    monkeypatch.setattr(phones, "listen", gone)
    monkeypatch.setattr(phones, "is_here", lambda a: not (away[0] and a == "127.0.0.2") and is_here(a))

    async def without_the_vpn(laptop, connect, said):
        assert "not possible now" in said
        await asyncio.sleep(0.4)
        assert (await laptop.get("/api/phone")).json()["on"] is False, "it opened on another network"
        away[0] = False
        for _ in range(100):
            await asyncio.sleep(0.05)
            if (await laptop.get("/api/phone")).json()["url"].startswith("https://127.0.0.2"):
                break
        else:
            pytest.fail("it did not come back with the VPN")
        away[0] = True  # the VPN stops while it is open
        for _ in range(100):
            await asyncio.sleep(0.05)
            if not (await laptop.get("/api/phone")).json()["on"]:
                return
        pytest.fail("it stayed open at an address that is gone")
    run(tmp_path, capsys, without_the_vpn)
    assert json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))["phone_address"] == "127.0.0.2"


def test_it_waits_for_a_network(tmp_path, capsys, home):
    settings = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    (tmp_path / "config.json").write_text(json.dumps({**settings, "phone_access": True}), encoding="utf-8")
    home["address"] = ""

    async def use(laptop, connect, said):
        assert "not possible now (not connected to a network)" in said
        r = await laptop.post("/api/phone", json={"on": True})
        assert r.status_code == 409 and "not connected" in r.json()["detail"]
        home["address"] = "127.0.0.1"
        for _ in range(100):
            await asyncio.sleep(0.05)
            if (await laptop.get("/api/status")).json()["phone_access"]:
                return
        pytest.fail("it never started")
    run(tmp_path, capsys, use)


def test_a_taken_port_is_explained(tmp_path, capsys, home):
    async def use(laptop, connect, said):
        with socket.create_server(("127.0.0.1", home["port"])):
            r = await laptop.post("/api/phone", json={"on": True})
        assert r.status_code == 409 and f"Port {home['port']} is already in use" in r.json()["detail"]
        assert (await laptop.get("/api/phone")).json()["on"] is False
    run(tmp_path, capsys, use)


def test_what_a_phone_could_use():
    found = phones.addresses()
    assert all(phones.lan_address(f["address"]) == f["address"] and f["name"] for f in found)
    assert re.fullmatch(r"([a-z0-9-]+\.local)?", phones.local_name())
    with pytest.raises(phones.BadAddress):
        phones.lan_address("8.8.8.8")
    with pytest.raises(argparse.ArgumentTypeError):
        phones.lan_address("nonsense")
