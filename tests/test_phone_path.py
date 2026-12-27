"""The phone's whole conversation with the real server, over real TLS, on loopback. No Android code is involved."""

import json
import socket
import ssl
import threading
import time

import httpx
import pytest
import uvicorn

from laxmana.phones import certificate
from laxmana.config import Settings
from laxmana.providers import FakeProvider
from laxmana.server import State, create_app


def wait_for(condition, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return
        time.sleep(0.05)
    raise AssertionError("timed out")


@pytest.fixture
def server(tmp_path):
    crt, key, fingerprint = certificate(tmp_path)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"https://127.0.0.1:{port}"
    state = State(Settings(data_dir=tmp_path), FakeProvider(), {"url": url, "fingerprint": fingerprint})
    uv = uvicorn.Server(uvicorn.Config(create_app(state, {"127.0.0.1"}), host="127.0.0.1", port=port, log_level="error",
                                       ssl_certfile=str(crt), ssl_keyfile=str(key), timeout_graceful_shutdown=2))
    thread = threading.Thread(target=uv.run)
    thread.start()
    wait_for(lambda: uv.started)
    trust = ssl.create_default_context(cafile=str(crt))
    trust.check_hostname = False  # like the app: this one certificate is trusted, whatever the address
    yield state, url, trust
    uv.should_exit = True
    thread.join(10)
    state.store.close()


def test_pair_chat_approve_then_revoke(server):
    state, url, trust = server
    with httpx.Client(base_url=url, verify=trust, timeout=30) as laptop, httpx.Client(base_url=url, verify=trust, timeout=30) as phone:
        laptop.headers["Authorization"] = f"Bearer {state.owner_token}"
        assert laptop.post("/api/pair/start").status_code == 200
        token = phone.post("/api/pair", json={"code": state.pair_code, "name": "Test phone"}).json()["token"]
        phone.headers["Authorization"] = f"Bearer {token}"

        events, closed = [], threading.Event()

        def listen():
            with httpx.Client(base_url=url, verify=trust, timeout=30, headers=dict(phone.headers)) as c:
                with c.stream("GET", "/api/events") as stream:
                    for line in stream.iter_lines():
                        if line == "event: ready":
                            events.append({"type": "ready"})
                        elif line.startswith('data: {"'):
                            events.append(json.loads(line[6:]))
            closed.set()
        threading.Thread(target=listen, daemon=True).start()
        seen = lambda kind: [e for e in events if e["type"] == kind]
        wait_for(lambda: seen("ready"))

        assert phone.post("/api/chat", json={"session_id": "main", "text": "run: echo 42"}).status_code == 202
        wait_for(lambda: seen("approval"))
        a = seen("approval")[0]["approval"]
        assert phone.post(f"/api/approvals/{a['id']}", json={"digest": a["digest"], "approve": True}).status_code == 200
        wait_for(lambda: seen("idle"), 20)
        assert seen("message")[-1]["content"] == "The command ran and printed:\n42"
        assert [(r["outcome"], r["who"]) for r in laptop.get("/api/audit").json()] == [
            ("ok", "phone: Test phone"), ("started", "phone: Test phone")]

        device = laptop.get("/api/devices").json()[0]
        assert laptop.delete(f"/api/devices/{device['id']}").status_code == 200
        before = len(events)
        laptop.post("/api/chat", json={"session_id": "main", "text": "private message"})
        assert closed.wait(10), "a removed phone kept its live stream"
        assert len(events) == before, "a removed phone still received an event"
        assert phone.get("/api/status").status_code == 401
