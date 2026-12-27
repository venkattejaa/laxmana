"""Speech, with a stand-in for the services: only the chosen one hears or reads, and only from the user's own words."""

import httpx
import pytest
from fastapi.testclient import TestClient

from laxmana import services, vault, voice
from laxmana.config import Settings, load
from laxmana.providers import FakeProvider
from laxmana.server import State, create_app

KEY, KEY_2 = "gsk_" + "a" * 40, "gsk_" + "b" * 40
WAV = voice.silence()


class Speech:
    """Answers like Groq or Speaches would. .answers holds other answers, to be given first."""

    def __init__(self):
        self.asked, self.answers = [], []

    def __call__(self, request):
        self.asked.append(request)
        if self.answers:
            a = self.answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a
        if request.url.path.endswith("/audio/transcriptions"):
            return httpx.Response(200, json={"text": " What is  on my list? "})
        if request.url.path.endswith("/audio/speech"):
            return httpx.Response(200, content=WAV, headers={"content-type": "text/html"})
        return httpx.Response(200, json={"data": [{"id": "whisper-small"}, {"id": "kokoro"}]})


@pytest.fixture
def speech(monkeypatch):
    one, real, options = Speech(), httpx.AsyncClient, []

    def client(**o):
        options.append(o)
        return real(transport=httpx.MockTransport(one))
    monkeypatch.setattr(voice.httpx, "AsyncClient", client)
    one.options = options
    return one


@pytest.fixture
def keys(monkeypatch):
    saved = {"GROQ_API_KEY": KEY}
    monkeypatch.setattr(vault, "get", saved.get)
    return saved


@pytest.fixture
def client(tmp_path, keys):
    state = State(Settings(data_dir=tmp_path, roots=[tmp_path]), FakeProvider())
    with TestClient(create_app(state, {"testserver"}), headers={"Authorization": f"Bearer {state.owner_token}"}) as c:
        c.state = state
        yield c
    state.store.close()


LOCAL = {"provider": "local", "model": "whisper-small", "url": "127.0.0.1:8000"}
GROQ = {"provider": "groq", "model": "whisper-large-v3-turbo"}


def test_nothing_is_chosen_at_first(client, speech):
    assert client.get("/api/status").json()["voice"] == {"listen": "", "speak": "", "piece": 500}
    r = client.post("/api/listen", content=WAV)
    assert r.status_code == 409 and "Choose first" in r.json()["detail"]
    assert client.post("/api/speak", json={"text": "hi"}).status_code == 409
    assert speech.asked == []


def test_an_app_on_this_computer(client, speech, tmp_path):
    assert client.get("/api/voice/models?address=127.0.0.1:8000").json() == ["kokoro", "whisper-small"]
    assert client.get("/api/voice/models?address=evil.example.com").json() == []
    assert client.post("/api/voice/listen", json={**LOCAL, "language": "te"}).json()["listen"] == "This computer"
    assert client.post("/api/listen", content=WAV).json() == {"text": "What is on my list?"}
    asked = speech.asked[-1]
    assert str(asked.url) == "http://127.0.0.1:8000/v1/audio/transcriptions" and "authorization" not in asked.headers
    assert b"whisper-small" in asked.content and b'name="language"\r\n\r\nte' in asked.content and WAV in asked.content
    assert not any(o["trust_env"] for o in speech.options), "never through a proxy"

    said = client.post("/api/voice/speak", json={"provider": "local", "model": "kokoro", "voice": "af_heart", "url": "127.0.0.1:8880"})
    assert said.json() == {"listen": "This computer", "speak": "This computer", "piece": 500}
    r = client.post("/api/speak", json={"text": "Good morning"})
    assert r.content == WAV and r.headers["content-type"] == "audio/wav", "the type comes from the sound itself"
    assert speech.asked[-1].url.port == 8880 and b"Good morning" in speech.asked[-1].content
    again = load(tmp_path)
    assert again.listen == {**LOCAL, "url": "http://127.0.0.1:8000/v1", "language": "te"} and again.speak["voice"] == "af_heart"


def test_a_cloud_service_with_two_keys(client, speech, keys):
    keys["GROQ_API_KEY_2"] = KEY_2
    client.state.settings.keys = {"groq": ["GROQ_API_KEY_2"]}
    assert client.post("/api/voice/listen", json=GROQ).json()["listen"] == "Groq"
    speech.asked.clear()
    speech.answers = [httpx.Response(429, text="limit")]
    assert client.post("/api/listen", content=WAV).json()["text"]
    assert [r.headers["authorization"][-3:] for r in speech.asked] == ["aaa", "bbb"]
    assert {r.url.host for r in speech.asked} == {"api.groq.com"}
    assert client.post("/api/voice/speak", json={**GROQ, "model": "canopylabs/orpheus-v1-english", "voice": "troy"}).json()["piece"] == 200
    shown = client.get("/api/voice")
    assert KEY not in shown.text and KEY_2 not in shown.text
    assert [s["id"] for s in shown.json()["services"]] == ["groq", "openai"]
    assert shown.json()["services"][0]["key_saved"] and not shown.json()["services"][1]["key_saved"]


@pytest.mark.parametrize("answer, words", [
    (httpx.Response(429, text="slow down"), "reached its limit"), (httpx.Response(401, text=f"bad key {KEY}"), "did not accept the key"),
    (httpx.Response(404, text="no model"), "no such model"), (httpx.Response(500, text="oops"), "answered 500"),
    (httpx.Response(200, text="<html>"), "not a text"), (httpx.ConnectError("x"), "Could not connect"),
    (httpx.ReadTimeout("x"), "did not answer"), (httpx.ReadError("x"), "broke off")])
def test_a_choice_that_does_not_work_is_not_kept(client, speech, answer, words):
    speech.answers = [answer]
    r = client.post("/api/voice/listen", json=GROQ)
    assert r.status_code == 409 and words in r.json()["detail"] and KEY not in r.text
    assert client.state.settings.listen == {}


def test_a_page_instead_of_a_sound(client, speech):
    speech.answers = [httpx.Response(200, text="<script>")]
    r = client.post("/api/voice/speak", json={**GROQ, "voice": "troy"})
    assert r.status_code == 409 and "not a sound" in r.json()["detail"]


def test_bad_choices_and_recordings(client, speech, monkeypatch):
    for body in ({"provider": "nowhere", "model": "m"}, {"provider": "groq", "model": " "}, {**LOCAL, "url": "192.168.1.5:8000"},
                 {**LOCAL, "language": "en; x"}):
        assert client.post("/api/voice/listen", json=body).status_code == 422
    r = client.post("/api/voice/listen", json={"provider": "openai", "model": "whisper-1"})
    assert r.status_code == 409 and "No OpenAI key" in r.json()["detail"]
    assert client.post("/api/listen", content=b"hello").status_code == 422
    monkeypatch.setattr(voice, "LONGEST", 100)
    assert client.post("/api/listen", content=WAV).status_code == 413
    assert client.post("/api/speak", json={"text": "a" * 1001}).status_code == 422
    assert speech.asked == []


def test_turning_it_off_and_losing_the_service(client, speech):
    client.post("/api/voice/listen", json=GROQ)
    assert client.post("/api/voice/listen", json={"provider": ""}).json()["listen"] == ""
    client.state.settings.services = {"own-a": "https://a.example.com/v1"}
    client.state.settings.speak = {"provider": "own-a", "model": "m", "voice": "v"}
    assert client.get("/api/status").json()["voice"]["speak"] == "a.example.com"
    client.state.settings.services = {}
    assert client.get("/api/status").json()["voice"]["speak"] == ""


def test_a_phone_can_talk_but_not_choose(client, speech):
    client.post("/api/voice/listen", json=LOCAL)
    phone = {"Authorization": f"Bearer {client.state.store.add_device('Pixel')}"}
    assert client.post("/api/listen", content=WAV, headers=phone).json()["text"]
    for method, path in (("GET", "/api/voice"), ("GET", "/api/voice/models"), ("POST", "/api/voice/listen"), ("POST", "/api/voice/speak")):
        body = {"json": LOCAL} if method == "POST" else {}
        assert client.request(method, path, headers=phone, **body).status_code == 403


def test_what_is_suggested_exists():
    assert set(voice.KNOWN) <= set(services.SERVICES)
    assert WAV[:4] == b"RIFF" and len(WAV) == 44 + 32_000
