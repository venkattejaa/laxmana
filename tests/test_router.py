"""Many keys and backups, against stand-in services that really listen on this computer."""

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from test_connect import page, talk  # noqa: F401

from laxmana import __main__, config, connect, context, providers, services
from laxmana.router import Rests, Route, Router, Unavailable


@pytest.fixture
def cloud(page, monkeypatch):  # noqa: F811
    """NVIDIA and Groq, both on this computer. says[key] is how a key is answered: a text, or a status with headers."""
    c, state, saved = page
    says, asked = {}, []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, status, body, headers=None):
            data = json.dumps(body).encode()
            self.send_response(status)
            for name, value in {"Content-Length": str(len(data)), **(headers or {})}.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            key = self.headers.get("Authorization", "").removeprefix("Bearer ")
            if self.path.startswith("/groq") and key not in says:
                return self.reply(401, {"error": "bad key"})
            self.reply(200, {"data": [{"id": "big"}, {"id": "small"}]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            key = self.headers.get("Authorization", "").removeprefix("Bearer ")
            if body.get("max_tokens") == 1:  # only trying the key
                return self.reply(200 if key in says else 401, {})
            asked.append((self.path.split("/")[1], key, body))
            answer = says.get(key, (401, {}))
            if isinstance(answer, str):
                return self.reply(200, {"choices": [{"message": {"content": answer}}]})
            self.reply(answer[0], {"error": f"no for {key}, {answer[2] if len(answer) > 2 else 'sorry'}"}, answer[1])

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = f"http://127.0.0.1:{server.server_port}"
    state.settings.nvidia_url = root + "/nvidia"
    monkeypatch.setitem(services.SERVICES, "groq", services.Service("Groq", root + "/groq", "GROQ_API_KEY", "https://console.groq.com"))
    for name in ("GROQ_API_KEY", "NVIDIA_NIM_KEY_2"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(providers.OpenAIProvider, "retry_wait", 0)

    def add(service, *letters):
        for letter in letters:
            says.setdefault(KEYS[letter], f"from {letter}")
            assert c.post(f"/api/keys/{service}", json={"key": KEYS[letter]}).status_code == 200
    yield c, state, saved, says, asked, add
    server.shutdown()
    server.server_close()


KEYS = {x: "made-up-" + x * 24 for x in "abcdefg"}


def use(c, provider="nvidia", model="big", backups=()):
    assert c.post("/api/model", json={"provider": provider, "model": model}).status_code == 200
    r = c.post("/api/backups", json={"backups": list(backups)})
    assert r.status_code == 200, r.text
    return r.json()


def test_the_next_key_answers_when_one_reaches_its_limit(cloud):
    c, state, saved, says, asked, add = cloud
    add("nvidia", "a", "b", "c")
    assert list(saved) == ["NVIDIA_NIM_KEY_1", "NVIDIA_NIM_KEY_2", "NVIDIA_NIM_KEY_3"]
    use(c)
    says[KEYS["a"]] = 429, {"Retry-After": "300"}
    started = time.monotonic()
    assert talk(c, state) == "from b" and time.monotonic() - started < 2  # at once, without waiting for the first
    assert talk(c, state) == "from b"
    assert [k[-1] for _, k, _ in asked] == ["a", "b", "b"]  # the first one is left alone until its limit ends
    state.rests.until = {k: (time.monotonic() - 1, sure) for k, (_, sure) in state.rests.until.items()}
    says[KEYS["a"]] = "a is back"
    assert talk(c, state) == "a is back"


def test_another_service_takes_over_and_the_user_hears_it(cloud):
    c, state, _, says, asked, add = cloud
    add("nvidia", "a")
    add("groq", "d")
    now = use(c, backups=[{"provider": "groq", "model": "small"}])
    assert now["name"] == "NVIDIA: big" and [b["name"] for b in now["backups"]] == ["Groq: small"]
    notices = []
    publish = state.bus.publish
    state.bus.publish = lambda e: (notices.append(e["detail"]) if e["type"] == "notice" else None, publish(e))
    says[KEYS["a"]] = 503, {}
    assert talk(c, state) == "from d"
    assert notices == ["NVIDIA: big is not answering. Now answering: Groq: small."]
    assert asked[-1][2]["model"] == "small"
    again = config.load(state.settings.data_dir)
    assert again.backups == [{"provider": "groq", "model": "small"}]


def test_a_refused_key_is_skipped_and_its_value_stays_out_of_every_message(cloud):
    c, state, _, says, asked, add = cloud
    add("nvidia", "a", "b")
    use(c)
    says[KEYS["a"]] = 401, {}
    assert talk(c, state) == "from b"
    says[KEYS["b"]] = 401, {}
    said = talk(c, state)
    assert "did not accept the key" in said and KEYS["a"] not in said and KEYS["b"] not in said
    says[KEYS["b"]] = 400, {}
    said = talk(c, state)
    assert "[REDACTED]" in said and KEYS["b"] not in said


def test_when_everyone_rests_the_answer_says_until_when(cloud):
    c, state, _, says, asked, add = cloud
    add("nvidia", "a", "b")
    use(c)
    says[KEYS["a"]] = 429, {"Retry-After": "7200"}
    says[KEYS["b"]] = 429, {"Retry-After": "600"}
    assert "reached its limit" in talk(c, state)
    asked.clear()
    assert "NVIDIA: big is free again in 10 minutes" in talk(c, state) and not asked


def test_a_chat_that_is_too_long_is_not_sent_around(cloud):
    c, state, _, says, asked, add = cloud
    add("nvidia", "a", "b")
    use(c)
    says[KEYS["a"]] = 400, {}, "this is over the maximum context length"
    assert "too long" in talk(c, state) and len(asked) == 1
    says[KEYS["a"]] = 413, {}, "rate_limit_exceeded: request too large for tokens per minute"  # Groq's word for a limit
    assert talk(c, state) == "from b"


def test_a_local_chat_never_goes_to_a_cloud_that_is_not_in_the_list(cloud, monkeypatch):
    c, state, _, says, asked, add = cloud
    add("nvidia", "a")
    add("groq", "d")

    async def unknown(*a):
        return None
    monkeypatch.setattr(connect, "context_length", unknown)
    r = c.post("/api/model", json={"provider": "local", "model": "tiny", "url": "127.0.0.1:9"})
    assert r.json()["backups"] == []
    assert talk(c, state).startswith("Could not connect") and not asked
    c.post("/api/backups", json={"backups": [{"provider": "groq", "model": "small"}]})
    assert talk(c, state) == "from d"  # now the user has asked for it


def test_going_from_a_cloud_to_a_local_model_turns_its_cloud_backups_off(cloud):
    c, state, _, says, asked, add = cloud
    add("nvidia", "a")
    use(c, backups=[{"provider": "nvidia", "model": "small"}, {"provider": "local", "model": "tiny", "url": "127.0.0.1:9"}])
    r = c.post("/api/model", json={"provider": "local", "model": "other", "url": "127.0.0.1:9"}).json()
    assert [b["model"] for b in r["backups"]] == ["tiny"]


def test_keys_can_be_added_and_removed_one_by_one(cloud):
    c, state, saved, says, asked, add = cloud
    add("groq", *"abcdef")
    assert len(saved) == 6 and c.post("/api/keys/groq", json={"key": KEYS["a"]}).status_code == 409  # already there
    assert c.post("/api/keys/groq", json={"key": KEYS["g"]}).status_code == 409  # Groq says no
    listed = c.get("/api/services")
    groq = next(s for s in listed.json() if s["id"] == "groq")
    assert [k["ends"] for k in groq["keys"]] == [x * 4 for x in "abcdef"] and not any(k in listed.text for k in KEYS.values())
    assert KEYS["c"] not in state.gate._hide("x " + KEYS["c"])
    use(c, "groq", "small")
    for name in ("GROQ_API_KEY", "GROQ_API_KEY_4"):
        assert c.delete("/api/keys/groq", params={"name": name}).json()["key_saved"]
    assert talk(c, state) == "from b"
    add("groq", "g")
    assert saved["GROQ_API_KEY"] == KEYS["g"]  # the free name is used again
    assert c.delete("/api/keys/groq").json()["model"]["provider"] == "fake" and not saved
    text = (state.settings.data_dir / "config.json").read_text()
    assert not any(k in text for k in KEYS.values())


def test_a_service_of_your_own(cloud, monkeypatch):
    c, state, saved, says, asked, add = cloud
    for wrong in ("http://example.com/v1", "https://me@example.com", "https://", "example.com", "https://example.com/v1?key=1"):
        assert c.post("/api/services", json={"url": wrong}).status_code == 422, wrong
    id = c.post("/api/services", json={"url": "https://api.example.com/v1/"}).json()["id"]
    assert id == "own-api-example-com-v1" and state.settings.services == {id: "https://api.example.com/v1"}

    async def good(*a):
        return None
    monkeypatch.setattr(connect, "check_key", good)
    add(id, "a")
    assert list(saved) == ["OWN_API_EXAMPLE_COM_V1_KEY"]
    assert use(c, id, "org/their-model")["name"] == "api.example.com: their-model"
    assert state.agent.provider.routes[0].provider.url == "https://api.example.com/v1/chat/completions"
    assert config.load(state.settings.data_dir).provider == id
    c.delete(f"/api/keys/{id}")
    c.delete(f"/api/services/{id}")
    assert not saved and state.settings.services == {} and c.delete("/api/services/nvidia").status_code == 404


def test_a_phone_cannot_see_or_change_any_of_this(cloud):
    c, state, *_ = cloud
    phone = {"Authorization": f"Bearer {state.store.add_device('p')}"}
    for method, path, body in (("GET", "/api/services", None), ("POST", "/api/services", {"url": "https://x.com"}),
                               ("DELETE", "/api/services/own-x", None), ("POST", "/api/backups", {"backups": []}),
                               ("POST", "/api/keys/groq", {"key": KEYS["a"]}), ("DELETE", "/api/keys/groq", None)):
        assert c.request(method, path, json=body, headers=phone).status_code == 403, path


def test_all_keys_of_an_old_env_file_come_along(page, tmp_path, capsys):  # noqa: F811
    c, state, saved = page
    env = tmp_path / "old.env"
    env.write_text("NVIDIA_NIM_KEY_1=one\nexport NVIDIA_NIM_KEY_2='two'\nNVIDIA_NIM_KEY_12=twelve\nGROQ_API_KEY=g\nSUDO_PASSWORD=no\n"
                   "NVIDIA_NIM_KEY_1_PASSWORD=no\nOTHER=no\n")
    __main__.import_keys(env, state.settings)
    assert saved == {"NVIDIA_NIM_KEY_1": "one", "NVIDIA_NIM_KEY_2": "two", "NVIDIA_NIM_KEY_12": "twelve", "GROQ_API_KEY": "g"}
    assert services.keys(config.load(state.settings.data_dir), "nvidia") == {
        "NVIDIA_NIM_KEY_1": "one", "NVIDIA_NIM_KEY_2": "two", "NVIDIA_NIM_KEY_12": "twelve"}
    assert "one" not in capsys.readouterr().out


def test_every_model_gets_the_conversation_at_its_own_size():
    class Model:
        def __init__(self, room, error=None):
            self.room, self.error, self.url = room, error, "x"

        async def complete(self, messages, tools, show=None):
            assert context.size(messages) <= self.room
            if self.error:
                raise self.error
            return providers.Reply(str(len(messages)))
    said = [{"role": "system", "content": "rules"}] + [{"role": r, "content": "word " * 200} for r in ("user", "assistant") * 20]
    routes = [Route("big", "x", "m", Model(100_000, Unavailable("busy", "limit"))), Route("small", "local", "m", Model(3000))]
    router = Router(routes, Rests())
    reply = asyncio.run(router.answer(lambda room: context.fit(said, room, len(said) - 1), []))
    assert int(reply.text) < 15


@pytest.mark.parametrize("header, seconds", [("12", 12), ("0.5", 0.5), ("-3", 0), ("999999", 86_400), ("soon", None), ("", None),
                                             ("nan", None), ("Wed, 21 Oct 2015 07:28:00 GMT", 0)])
def test_how_long_a_service_asks_to_wait(header, seconds):
    assert providers._wait(header) == seconds


def test_openai_gets_its_own_setting_names(cloud, monkeypatch):
    c, state, saved, *_ = cloud
    saved["OPENAI_API_KEY"] = KEYS["a"]
    state.settings.provider, state.settings.model = "openai", "gpt"
    limits = providers.make(state.settings).routes[0].provider.limits
    assert limits == {"max_completion_tokens": 8192}
