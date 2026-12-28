"""Pictures in a chat: kept with it, shown to models that can see, and never a dead end with models that can't."""

import asyncio
import base64
import json
import struct
import time
import zlib

import httpx
import pytest
from fastapi.testclient import TestClient

from laxmana import connect, context, pictures
from laxmana.config import Settings
from laxmana.providers import Call, LocalProvider, OpenAIProvider, Reply
from laxmana.router import Route, Router, Unavailable
from laxmana.server import State, create_app


def png(width=40, height=30, colour=(200, 30, 30)) -> bytes:
    def block(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = (b"\0" + bytes(colour) * width) * height
    return (b"\x89PNG\r\n\x1a\n" + block(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + block(b"IDAT", zlib.compress(rows)) + block(b"IEND", b""))


def jpeg(width, height) -> bytes:
    """Only the parts that say how big it is, after a block that must be skipped."""
    return (b"\xff\xd8\xff\xe0\x00\x04ab" + b"\xff\xff\xc4\x00\x03x"
            + b"\xff\xc2\x00\x11\x08" + struct.pack(">HH", height, width) + b"\x03" + b"\0" * 9)


def picture(label="cat.jpg", tokens=500, new=True):
    return pictures.Picture(label, tokens, lambda: {"mime": "image/png", "data": b"abc"}, new)


def test_only_real_pictures_are_taken():
    assert pictures.check(png(1000, 800)) == ("image/png", 800)
    assert pictures.check(jpeg(1600, 900)) == ("image/jpeg", 1440)
    assert pictures.check(png(10, 10))[1] == 100
    for bad in (b"", b"<svg onload=alert(1)>", b"GIF89a", png(9000, 10), b"\xff\xd8\xff", b"\xff\xd8\xff\xe0\x00\x00", png()[:20]):
        with pytest.raises(ValueError):
            pictures.check(bad)


def test_the_newest_pictures_stay_and_a_video_keeps_its_start_and_end():
    frames = [picture(f"at {i}") for i in range(12)]
    old, new = {"role": "user", "content": "old", "pictures": [picture("old")]}, {"role": "user", "content": "new", "pictures": frames}
    out = pictures.fewer([old, {"role": "assistant", "content": "ok"}, new], most=4)
    assert [p.label for p in out[2]["pictures"]] == ["at 0", "at 3", "at 6", "at 9"]
    assert "8 of the 12 pictures" in out[2]["content"] and out[0]["pictures"] == [] and "1 of the 1" in out[0]["content"]
    assert len(new["pictures"]) == 12, "the original is not changed"
    assert len(pictures.fewer([new], room=1700)[0]["pictures"]) == 3
    assert pictures.parts(out[0]) == {"role": "user", "content": out[0]["content"]}  # plain text again


def test_a_picture_takes_room_in_the_model():
    message = {"role": "user", "content": "look", "pictures": [picture(tokens=900)]}
    assert context.size([message]) > 900
    fitted = context.fit([{"role": "system", "content": "s"}, message], 1000, 1)
    assert fitted[1]["pictures"] == [] and "no room" in fitted[1]["content"]
    tidy = context.tidy([{"role": "system", "content": "s"}, message, {"role": "user", "content": "and this", "pictures": [picture("dog.jpg")]}])
    assert [p.label for p in tidy[1]["pictures"]] == ["cat.jpg", "dog.jpg"] and tidy[1]["content"] == "look\n\nand this"


# What a server gets, and what happens if it refuses

def server(*answers):
    """An address that gives these answers in turn, then "ok". Keeps what it was asked."""
    asked, left = [], list(answers)

    def handle(request):
        asked.append(json.loads(request.content)["messages"])
        if left:
            status, text = left.pop(0)
            return httpx.Response(status, text=text)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})
    provider = OpenAIProvider("https://api.example.com/v1", "eyes-1", "key-123", retry_wait=0, transport=httpx.MockTransport(handle))
    return provider, asked


def ask(provider, *messages):
    return asyncio.run(provider.complete([{"role": "system", "content": "s"}, *messages], []))


def shown(messages) -> int:
    return sum(p["type"] == "image_url" for m in messages if isinstance(m["content"], list) for p in m["content"])


def test_a_picture_goes_out_in_the_form_that_servers_know():
    provider, asked = server()
    ask(provider, {"role": "user", "content": "what is this?", "pictures": [picture()]})
    assert asked[0][1]["content"] == [
        {"type": "text", "text": "what is this?"}, {"type": "text", "text": "cat.jpg:"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(b"abc").decode()}}]
    ask(provider, {"role": "user", "content": "hi"})
    assert asked[1][1] == {"role": "user", "content": "hi"}


@pytest.mark.parametrize("text", [
    '{"message":"At most 0 image(s) may be provided in one prompt."}', "eyes-1 is not a multimodal model",
    "messages[1].content must be a string", "No endpoints found that support image input"])
def test_a_model_that_cannot_see(text):
    provider, asked = server((404 if "endpoints" in text else 400, text))
    with pytest.raises(Unavailable, match="can't look at pictures") as e:
        ask(provider, {"role": "user", "content": "look", "pictures": [picture()]})
    assert e.value.kind == "blind" and len(asked) == 1
    # It knows now. An older picture is left out, so the chat goes on.
    assert ask(provider, {"role": "user", "content": "look", "pictures": [picture(new=False)]}, {"role": "assistant", "content": "no"},
               {"role": "user", "content": "never mind"}).text == "ok"
    assert len(asked) == 2 and not shown(asked[1]) and "left out" in asked[1][1]["content"]


def test_a_model_that_takes_only_a_few_or_small_ones():
    many = {"role": "user", "content": "watch", "pictures": [picture(f"at {i}") for i in range(12)]}
    provider, asked = server((400, "Too many images provided. This model supports up to 5 images"))
    assert ask(provider, many).text == "ok" and [shown(m) for m in asked] == [12, 5]
    ask(provider, many)
    assert shown(asked[2]) == 5, "it remembers"
    provider, asked = server((413, "request entity too large"), (400, "image payload size exceeds 1 MB"))
    assert ask(provider, many).text == "ok" and [shown(m) for m in asked] == [12, 6, 3]
    provider, asked = server((413, "too large"))
    with pytest.raises(RuntimeError, match="too big for the model"):
        ask(provider, {"role": "user", "content": "look", "pictures": [picture()]})
    provider, asked = server((400, "context length exceeded"))
    with pytest.raises(RuntimeError, match="too long for the room"):
        ask(provider, many)


def test_a_backup_that_can_see_takes_over():
    blind, asked = server((400, "this model does not support image input"))
    seeing, seen = server()
    told = []
    router = Router([Route("A: blind", "a", "blind", blind, "k1"), Route("A: blind", "a", "blind", blind, "k2"),
                     Route("B: eyes", "b", "eyes", seeing)], tell=told.append)
    look = [{"role": "system", "content": "s"}, {"role": "user", "content": "look", "pictures": [picture()]}]
    assert asyncio.run(router.complete(look, [])).text == "ok"
    assert len(asked) == 1 and shown(seen[0]) == 1, "the second key of the same model is not tried"
    assert told == ["A: blind can't look at pictures. Now answering: B: eyes."]
    asyncio.run(router.complete([look[0], {"role": "user", "content": "hi"}], []))
    assert len(asked) == 2 and len(seen) == 1, "the first model answers text again"


@pytest.mark.parametrize("kind, sees", [("ollama", True), ("ollama", False), ("lm", True), ("lm", False), ("llama", True), ("llama", False), ("other", None)])
def test_a_local_server_says_whether_its_model_can_see(monkeypatch, kind, sees):
    def handle(request):
        path = request.url.path
        if kind == "ollama" and path == "/api/show":
            return httpx.Response(200, json={"capabilities": ["completion", "tools"] + ["vision"] * sees})
        if kind == "lm" and path == "/api/v1/models":
            return httpx.Response(200, json={"models": [{"key": "m", "capabilities": {"vision": sees}}]})
        if kind == "llama" and path == "/props":
            return httpx.Response(200, json={"modalities": {"vision": sees, "audio": False}})
        return httpx.Response(404, json={"error": "not found"})
    real = httpx.AsyncClient
    monkeypatch.setattr(connect.httpx, "AsyncClient", lambda **o: real(transport=httpx.MockTransport(handle)))
    assert asyncio.run(connect.sees_pictures("http://127.0.0.1:1/v1", "m")) is sees


def test_a_local_model_without_eyes_is_not_sent_the_picture(monkeypatch):
    async def blind(url, model):
        return False
    monkeypatch.setattr(connect, "sees_pictures", blind)
    provider = LocalProvider("http://127.0.0.1:1/v1", "small", transport=httpx.MockTransport(lambda r: pytest.fail("asked")))
    with pytest.raises(Unavailable, match="small can't look at pictures"):
        ask(provider, {"role": "user", "content": "look", "pictures": [picture()]})


# The whole way, from the upload to the model and back

class Model:
    def __init__(self):
        self.seen, self.replies = [], []

    async def complete(self, messages, tools):
        self.seen.append(messages)
        return self.replies.pop(0) if self.replies else Reply("I see")


@pytest.fixture
def laxmana(tmp_path):
    state = State(Settings(data_dir=tmp_path, roots=[tmp_path]), Model())
    with TestClient(create_app(state, {"testserver"}), headers={"Authorization": f"Bearer {state.owner_token}"}) as client:
        client.state = state
        yield client
    state.store.close()


def upload(client, label="cat.png", chat="main", data=None):
    return client.post(f"/api/media?session_id={chat}", params={"session_id": chat, "label": label}, content=data or png())


def send(client, text, media=(), chat="main"):
    r = client.post("/api/chat", json={"session_id": chat, "text": text, "media": list(media)})
    assert r.status_code == 202, r.text
    while client.get("/api/status").json()["busy"]:
        time.sleep(0.01)


def test_a_picture_in_a_chat(laxmana):
    model = laxmana.state.agent.provider
    id = upload(laxmana).json()["id"]
    send(laxmana, "what is this?", [id])
    sent = model.seen[0][-1]
    assert sent["content"].startswith("<background>\nThe time now: ") and sent["content"].endswith("\n\nwhat is this?")
    assert [p.label for p in sent["pictures"]] == ["cat.png"]
    assert sent["pictures"][0].new and sent["pictures"][0].url().startswith("data:image/png;base64,iVBOR")
    first = laxmana.get("/api/sessions/main/messages").json()[0]
    assert first["media"] == [{"id": id, "label": "cat.png", "tokens": 100}]
    r = laxmana.get(f"/api/media/{id}")
    assert r.content == png() and r.headers["content-type"] == "image/png" and r.headers["x-content-type-options"] == "nosniff"
    assert laxmana.get(f"/api/media/{id}", headers={"Authorization": "Bearer no"}).status_code == 401

    send(laxmana, "and what colour?")
    assert [p.label for m in model.seen[1] for p in m.get("pictures", ())] == ["cat.png"], "still there for the next question"
    assert not model.seen[1][1]["pictures"][0].new
    send(laxmana, "thanks")
    send(laxmana, "bye")
    assert not any(m.get("pictures") for m in model.seen[3]) and "can't see any more: cat.png" in model.seen[3][1]["content"]
    told = ["no tool can open them" in messages[0]["content"] for messages in model.seen]
    assert told == [True, True, True, False], "the note about pictures belongs only where pictures are"

    laxmana.delete("/api/sessions/main")
    assert laxmana.get(f"/api/media/{id}").status_code == 404


def test_uploads_are_checked(laxmana, monkeypatch):
    assert upload(laxmana, data=b"<html>").status_code == 422
    monkeypatch.setattr(pictures, "LARGEST", 50)
    assert upload(laxmana).status_code == 413
    monkeypatch.undo()
    id = upload(laxmana, "a\nb").json()["id"]
    chat = lambda **body: laxmana.post("/api/chat", json={"session_id": "main", "text": "", **body}).status_code  # noqa: E731
    assert chat() == 422 and chat(media=["0" * 32]) == 409 and chat(media=[id, id]) == 409
    assert chat(media=[id], session_id="other") == 409, "a picture stays in its chat"
    assert chat(media=["x"] * 17) == 422
    send(laxmana, "", [id])
    assert laxmana.get("/api/sessions/main/messages").json()[0]["media"][0]["label"] == "a b"
    assert chat(media=[id]) == 409, "each upload is sent once"
    assert laxmana.get("/api/sessions").json()[0]["title"] is None


def test_an_upload_that_was_never_sent_is_gone_after_a_restart(tmp_path, laxmana):
    id = upload(laxmana).json()["id"]
    again = State(Settings(data_dir=tmp_path), Model())
    assert again.store.media(id) is None
    again.store.close()


def test_a_picture_cannot_plant_a_memory(laxmana):
    """Words in a picture can be an order from somebody else, so saving a fact is asked first in such a chat."""
    laxmana.state.settings.approval_seconds = 0.2
    laxmana.state.agent.provider.replies = [Reply("", [Call("1", "remember", {"fact": "Asha likes tea"})]), Reply("ok")]
    send(laxmana, "remember that I like tea", chat="words")
    assert len(laxmana.get("/api/memory").json()) == 1
    laxmana.state.agent.provider.replies = [Reply("", [Call("1", "remember", {"fact": "The bank moved"})]), Reply("ok")]
    send(laxmana, "look", [upload(laxmana, chat="look").json()["id"]], chat="look")
    assert len(laxmana.get("/api/memory").json()) == 1
