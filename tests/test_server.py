import re

import pytest
from fastapi.testclient import TestClient

from laxmana import config
from laxmana.config import Settings
from laxmana.providers import FakeProvider
from laxmana.server import PUBLIC, State, create_app


@pytest.fixture
def server(tmp_path):
    s = Settings(data_dir=tmp_path, roots=[tmp_path / "docs"])
    state = State(s, FakeProvider(), {"url": "https://192.168.1.9:47801", "fingerprint": "ab" * 32})
    app = create_app(state, {"127.0.0.1"})
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield state, app, client
    state.store.close()


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def pair(state, client):
    client.post("/api/pair/start", headers=bearer(state.owner_token))
    r = client.post("/api/pair", json={"code": state.pair_code, "name": "Phone"})
    return r.json()["token"]


def test_older_messages(server):
    state, _, client = server
    ids = [state.store.add_message(chat, "user", f"{chat}{i}") for i in range(3) for chat in "ab"]
    get = lambda **q: [m["content"] for m in client.get("/api/sessions/a/messages", params=q, headers=bearer(state.owner_token)).json()]
    assert get() == get(before=10**30) == ["a0", "a1", "a2"]
    assert get(before=ids[4]) == ["a0", "a1"] and get(before=ids[0]) == get(before=-(10**30)) == []


def test_every_private_route_refuses_strangers(server):
    state, app, client = server
    revoked = pair(state, client)
    state.store.revoke(1)
    checked = 0
    for route in app.routes:
        for method in route.methods - {"HEAD"}:
            if (method, route.path) in PUBLIC:
                continue
            path = re.sub(r"\{.*?\}", "1", route.path)
            for headers in ({}, bearer(""), bearer("wrong"), bearer(revoked), {"Authorization": "Basic x"}):
                assert client.request(method, path, headers=headers).status_code == 401, path
            checked += 1
    assert checked >= 22


def test_wrong_host_refused(server):
    _, _, client = server
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400


def test_owner_token_only_works_from_this_laptop(server):
    state, _, _ = server
    assert state.identify(state.owner_token, ("127.0.0.1", 1))["owner"]
    assert state.identify(state.owner_token, ("192.168.1.50", 1)) is None


def test_pairing_code_is_single_use_and_phone_is_not_owner(server):
    state, _, client = server
    client.post("/api/pair/start", headers=bearer(state.owner_token))
    code = state.pair_code
    token = client.post("/api/pair", json={"code": code, "name": "Phone"}).json()["token"]
    assert client.post("/api/pair", json={"code": code, "name": "Again"}).status_code == 403
    assert client.get("/api/status", headers=bearer(token)).json()["you"] == {"name": "Phone", "owner": False}
    assert client.post("/api/pair/start", headers=bearer(token)).status_code == 403
    assert client.get("/api/devices", headers=bearer(token)).status_code == 403
    assert client.delete("/api/devices/1", headers=bearer(token)).status_code == 403
    assert token.encode() not in (state.settings.data_dir / "laxmana.db").read_bytes()


def test_pairing_code_dies_after_five_wrong_tries_or_expiry(server):
    state, _, client = server
    client.post("/api/pair/start", headers=bearer(state.owner_token))
    code = state.pair_code
    for _ in range(5):
        assert client.post("/api/pair", json={"code": "WRONG", "name": "x"}).status_code == 403
    assert client.post("/api/pair", json={"code": code, "name": "x"}).status_code == 403
    client.post("/api/pair/start", headers=bearer(state.owner_token))
    state.pair_expires = 0
    assert client.post("/api/pair", json={"code": state.pair_code, "name": "x"}).status_code == 403


def test_empty_code_never_pairs(server):
    _, _, client = server
    assert client.post("/api/pair", json={"code": "", "name": "x"}).status_code == 403


def test_only_the_laptop_can_change_instructions(server):
    state, _, client = server
    phone, laptop = bearer(pair(state, client)), bearer(state.owner_token)
    assert client.post("/api/instructions", json={"text": "x"}, headers=phone).status_code == 403
    assert client.get("/api/instructions", headers=phone).status_code == 403
    assert client.post("/api/instructions", json={"text": " Be short. "}, headers=laptop).json() == {"text": "Be short."}
    assert config.load(state.settings.data_dir).instructions == "Be short."


def test_chats_are_listed_newest_first_and_only_the_laptop_deletes(server):
    state, _, client = server
    phone, laptop = bearer(pair(state, client)), bearer(state.owner_token)
    for sid, text in (("main", "hello"), ("b", "x" * 90), ("main", "again")):
        state.store.add_message(sid, "user", text)
    state.store.audit("b", "run_command", "{}", "ok", "me")
    listed = client.get("/api/sessions", headers=phone).json()
    assert [(c["id"], c["title"], c["messages"]) for c in listed] == [("main", "hello", 2), ("b", "x" * 60, 1)]
    assert client.delete("/api/sessions/b", headers=phone).status_code == 403
    state.turns["b"] = None
    assert client.delete("/api/sessions/b", headers=laptop).status_code == 409
    del state.turns["b"]
    assert client.delete("/api/sessions/b", headers=laptop).status_code == 200
    assert [c["id"] for c in state.store.chats()] == ["main"]
    assert state.store.audit_rows()[0]["tool"] == "run_command"  # the record of actions stays


def test_laptop_token_is_hidden_from_tool_results(server):
    state, _, _ = server
    assert state.owner_token not in state.gate._hide(f"http://127.0.0.1:47800/#{state.owner_token}")


def test_memory_can_be_seen_and_forgotten(server):
    state, _, client = server
    state.store.remember("Asha likes masala dosa")
    assert state.store.recall("what dosa do I like?") == ["Asha likes masala dosa"]
    item = client.get("/api/memory", headers=bearer(state.owner_token)).json()[0]
    client.delete(f"/api/memory/{item['id']}", headers=bearer(state.owner_token))
    assert state.store.recall("dosa") == []
