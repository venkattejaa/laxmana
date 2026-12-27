"""Connecting a model from the page, against stand-in servers that really listen on this computer."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient

from laxmana import config, connect, providers, vault
from laxmana.config import Settings
from laxmana.server import NVIDIA_KEY, State, create_app

KEY = "nvapi-" + "made-up-key" * 4


@pytest.fixture
def model_server():
    """start(models) -> port. Answers like Ollama and NVIDIA do."""
    running = []

    def start(models, key="", gone=()):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.reply(200, {"data": [{"id": m} for m in models]} if isinstance(models, list) else models)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                server.asked.append(body)
                if key and self.headers.get("Authorization") != f"Bearer {key}":
                    return self.reply(401, {"detail": "no"})
                if body["model"] in gone:
                    return self.reply(410, {"detail": "end of life"})
                if "no-tools" in body["model"]:
                    return self.reply(400, {"error": {"message": f"{body['model']} does not support tools"}})
                self.reply(200, {"choices": [{"message": {"content": "hello from " + body["model"]}}]})

        server = HTTPServer(("127.0.0.1", 0), Handler)
        server.asked = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        running.append(server)
        return server
    yield start
    for server in running:
        server.shutdown()
        server.server_close()


@pytest.fixture
def page(tmp_path, monkeypatch):
    saved = {}
    monkeypatch.delenv(NVIDIA_KEY, raising=False)
    monkeypatch.setattr(vault.keyring, "get_password", lambda service, name: saved.get(name))
    monkeypatch.setattr(vault.keyring, "set_password", lambda service, name, value: saved.update({name: value}))
    monkeypatch.setattr(vault.keyring, "delete_password", lambda service, name: saved.pop(name))
    s = Settings(data_dir=tmp_path, roots=[tmp_path])
    state = State(s, providers.make(s))
    with TestClient(create_app(state, {"127.0.0.1"}), base_url="http://127.0.0.1") as c:
        c.headers["Authorization"] = f"Bearer {state.owner_token}"
        yield c, state, saved
    state.store.close()


def test_scan_finds_running_servers_and_ignores_the_rest(page, model_server, monkeypatch):
    c, *_ = page
    ollama, other = model_server(["qwen3:8b", "nomic-embed-text"]), model_server({"hello": "not a model server"})
    monkeypatch.setattr(connect, "LOCAL", {"Ollama": ollama.server_port, "LM Studio": 9, "Jan": other.server_port})
    assert c.get("/api/models/local").json() == [
        {"name": "Ollama", "url": f"http://127.0.0.1:{ollama.server_port}/v1", "models": ["qwen3:8b"]}]
    assert ollama.asked == []  # looking never loads a model


def test_a_found_model_is_used_and_remembered(page, model_server):
    c, state, _ = page
    server = model_server(["qwen3:8b"])
    found = c.get("/api/models/local", params={"address": f"localhost:{server.server_port}"}).json()[0]
    r = c.post("/api/model", json={"provider": "local", "model": "qwen3:8b", "url": found["url"]})
    assert r.json() == {"provider": "local", "model": "qwen3:8b", "name": "This computer: qwen3:8b"}
    assert c.get("/api/status").json()["model"] == r.json()
    again = config.load(state.settings.data_dir)
    assert (again.provider, again.local_model, again.local_url) == ("local", "qwen3:8b", found["url"])
    assert talk(c, state) == "hello from qwen3:8b"


def talk(c, state):
    said = []
    publish = state.bus.publish
    state.bus.publish = state.agent.publish = lambda e: (said.append(e), publish(e))
    c.post("/api/chat", json={"session_id": "s", "text": "hi"})
    for _ in range(300):
        if any(e["type"] == "idle" for e in said):
            break
        threading.Event().wait(0.02)
        c.get("/api/status")
    return next(e.get("content") or e["detail"] for e in said if e.get("role") == "assistant" or e["type"] == "error")


def test_problems_are_said_in_plain_words(page, model_server):
    c, state, _ = page
    server = model_server(["no-tools"])
    c.post("/api/model", json={"provider": "local", "model": "no-tools", "url": f"127.0.0.1:{server.server_port}"})
    assert talk(c, state) == "no-tools can't use tools, so it can't run Laxmana. Choose another model."
    c.post("/api/model", json={"provider": "local", "model": "x", "url": "127.0.0.1:9"})
    assert talk(c, state).startswith("Could not connect to the model server.")


def test_a_proxy_never_sees_the_local_model(page, model_server, monkeypatch):
    c, state, _ = page
    server, proxy = model_server(["m"]), model_server(["m"])
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.server_port}")
    monkeypatch.setenv("NO_PROXY", "")
    c.post("/api/model", json={"provider": "local", "model": "m", "url": f"127.0.0.1:{server.server_port}"})
    assert talk(c, state) == "hello from m" and server.asked and not proxy.asked


@pytest.mark.parametrize("address", ["http://example.com", "https://127.0.0.1:1", "192.168.1.5:8000", "127.0.0.1.evil.com",
                                     "http://127.0.0.1@evil.com", "127.0.0.1:8000/admin", "127.0.0.1:8000/v1?x=1",
                                     "127.0.0.1:99999", "file:///etc/passwd", "http://[::1"])
def test_only_addresses_on_this_computer(page, address):
    c, state, _ = page
    assert c.get("/api/models/local", params={"address": address}).status_code == 422
    assert c.post("/api/model", json={"provider": "local", "model": "m", "url": address}).status_code == 422
    assert state.settings.provider == "fake"


def test_nvidia_key_is_checked_saved_and_never_sent_back(page, model_server):
    c, state, saved = page
    good = config.Settings.model
    server = model_server([good, "old/gone", "nvidia/embed-1b", "nvidia/nemotron-3.5-decision-8b", "fastino/gliner2-pii"], key=KEY, gone={"old/gone"})
    state.settings.nvidia_url = f"http://127.0.0.1:{server.server_port}/v1"
    assert c.post("/api/model", json={"provider": "nvidia", "model": good}).status_code == 409  # no key yet
    wrong = c.post("/api/keys/nvidia", json={"key": KEY + "x"})
    assert wrong.status_code == 409 and "did not accept" in wrong.json()["detail"] and not saved
    assert c.post("/api/keys/nvidia", json={"key": "short"}).status_code == 422
    r = c.post("/api/keys/nvidia", json={"key": f" {KEY}\n"})
    assert r.json() == {"key_saved": True} and saved == {NVIDIA_KEY: KEY}
    info = c.get("/api/models/nvidia")
    assert info.json()["key_saved"] and info.json()["models"] == sorted([good, "old/gone"]) and KEY not in info.text
    gone = c.post("/api/model", json={"provider": "nvidia", "model": "old/gone"})
    assert gone.status_code == 409 and "does not offer old/gone" in gone.json()["detail"]
    assert c.post("/api/model", json={"provider": "nvidia", "model": good}).json()["provider"] == "nvidia"
    assert KEY not in (state.settings.data_dir / "config.json").read_text() and KEY not in state.gate._hide(f"x {KEY}")
    assert all(b["messages"] == [{"role": "user", "content": "hi"}] for b in server.asked)  # nothing of the user's is sent
    after = c.delete("/api/keys/nvidia").json()
    assert after["key_saved"] is False and after["model"]["provider"] == "fake" and not saved


def test_a_phone_cannot_touch_models_or_keys(page):
    c, state, _ = page
    phone = {"Authorization": f"Bearer {state.store.add_device('p')}"}
    for method, path, body in (("GET", "/api/models/local", None), ("GET", "/api/models/nvidia", None),
                               ("POST", "/api/model", {"provider": "fake"}), ("POST", "/api/keys/nvidia", {"key": KEY}),
                               ("DELETE", "/api/keys/nvidia", None)):
        assert c.request(method, path, json=body, headers=phone).status_code == 403, path


def test_no_password_store_is_explained(page, model_server, monkeypatch):
    c, state, _ = page
    server = model_server([config.Settings.model])
    state.settings.nvidia_url = f"http://127.0.0.1:{server.server_port}/v1"

    def broken(*a):
        raise vault.keyring.errors.NoKeyringError()
    monkeypatch.setattr(vault.keyring, "set_password", broken)
    r = c.post("/api/keys/nvidia", json={"key": KEY})
    assert r.status_code == 409 and "environment variable" in r.json()["detail"]
