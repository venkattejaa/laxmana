"""Laxmana with a small real model in a real Ollama, over the same routes as the Model button.

This checks Laxmana's side, not how clever the model is. It runs on GitHub's computers (local-model.yml). To run it on yours,
quit Ollama first, because the test starts it itself with different settings, and set LAXMANA_OLLAMA=qwen3.5:0.8b.
"""

import os
import random
import subprocess
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from laxmana import context, pictures, providers
from laxmana.config import Settings
from laxmana.server import Bus, State, create_app
from test_pictures import png

MODEL, ROOT = os.environ.get("LAXMANA_OLLAMA", ""), "http://127.0.0.1:11434"
pytestmark = pytest.mark.skipif(not MODEL, reason="needs Ollama and a model: set LAXMANA_OLLAMA")


@pytest.fixture
def ollama():
    """start(tokens) runs Ollama with this much room for the model."""
    running = []

    def start(tokens):
        running.append(subprocess.Popen(["ollama", "serve"], env={**os.environ, "OLLAMA_CONTEXT_LENGTH": str(tokens)},
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        for _ in range(150):
            try:
                return httpx.get(ROOT + "/api/version").raise_for_status()
            except httpx.HTTPError:
                time.sleep(0.2)
        pytest.fail("Ollama did not start")
    yield start
    for p in running:
        p.terminate()
        p.wait()


class Desk:
    """What the page does: finds the model, chooses it, sends messages and answers questions."""

    def __init__(self, client, state, events):
        self.client, self.state, self.events = client, state, events
        self.client.headers["Authorization"] = f"Bearer {state.owner_token}"

    def choose(self):
        found = {f["name"]: f for f in self.client.get("/api/models/local").json()}
        assert MODEL in found["Ollama"]["models"]
        r = self.client.post("/api/model", json={"provider": "local", "model": MODEL, "url": found["Ollama"]["url"]})
        assert r.json()["name"] == f"This computer: {MODEL}"

    def say(self, text, approve=False, picture=None, chat="s") -> str:
        """The answer, or what went wrong"""
        self.events.clear()
        media = [self.client.post("/api/media", params={"session_id": chat}, content=picture).json()["id"]] if picture else []
        self.client.post("/api/chat", json={"session_id": chat, "text": text, "media": media}).raise_for_status()
        end = time.monotonic() + 600
        while not any(e["type"] == "idle" for e in list(self.events)):
            for a in self.client.get("/api/approvals").json():
                self.client.post(f"/api/approvals/{a['id']}", json={"digest": a["digest"], "approve": approve})
            assert time.monotonic() < end, "no answer"
            time.sleep(0.2)
        said = [e.get("content") or e.get("detail") for e in self.events if e.get("role") == "assistant" or e["type"] == "error"]
        print(f"> {text[:80]!r}\n< {said}")
        return said[-1]

    def ask_for(self, tool, task, approve=False):
        """Until the model asks to use this tool. A very small one sometimes talks about it instead, and that is not Laxmana's fault."""
        for n in range(4):
            self.say(task, approve=approve, chat=f"{tool}-{approve}-{n}")
            if self.cards() and self.cards()[0]["tool"] == tool:
                return
        raise AssertionError(f"it never asked to use {tool}")

    def cards(self):
        return [e["approval"] for e in self.events if e["type"] == "approval"]


@pytest.fixture
def desk(tmp_path, monkeypatch):
    events, publish = [], Bus.publish
    monkeypatch.setattr(Bus, "publish", lambda self, e: (events.append(e), publish(self, e))[1])
    (tmp_path / "files").mkdir()
    s = Settings(data_dir=tmp_path / "data", roots=[tmp_path / "files"], protected=[], owner="Asha")
    s.data_dir.mkdir()
    state = State(s, providers.make(s))
    with TestClient(create_app(state, {"127.0.0.1"}), base_url="http://127.0.0.1") as c:
        yield Desk(c, state, events)
    state.store.close()


def test_the_usual_size_is_too_small_and_the_user_hears_why(ollama, desk):
    ollama(4096)
    desk.choose()
    answer = desk.say("hello")
    assert "room for only 4,096 tokens" in answer and "context length" in answer


def test_answers_appear_while_they_are_written_and_a_no_counts(ollama, desk):
    ollama(8192)
    desk.choose()
    assert "paris" in desk.say("What is the capital of France, and what is it known for? Answer in two sentences.").lower()
    assert desk.state.agent.provider.room == 8192 - 1024
    assert len([e for e in desk.events if e["type"] == "draft" and e["content"]]) > 1

    file = desk.state.settings.roots[0] / "hello.txt"
    task = "Use write_file to create hello.txt with the text: hi"
    desk.ask_for("write_file", task)
    assert not file.exists()
    desk.ask_for("write_file", task, approve=True)  # in another chat: after a no, a small model may think it still counts
    assert file.read_text().strip() == "hi"


def test_a_picture_reaches_the_model(ollama, desk, monkeypatch):
    """Ollama leaves a picture out without a word if it comes in a form it doesn't know. Its token count tells. Whether the answer
    is right says more about this very small model, so the answers are only printed."""
    ollama(8192)
    desk.choose()
    sent, fit = [], context.fit
    monkeypatch.setattr(context, "fit", lambda *a: sent.append(fit(*a)) or sent[-1])
    for name, colour in {"red": (220, 20, 20), "green": (20, 160, 40), "blue": (20, 40, 220)}.items():
        print(name, "->", desk.say("What colour is this picture? Answer with one word.", picture=png(320, 240, colour), chat=name))

    def tokens(messages) -> int:
        body = {"model": MODEL, "messages": [pictures.parts(m) for m in messages], "max_tokens": 1}
        return httpx.post(ROOT + "/v1/chat/completions", json=body, timeout=600).raise_for_status().json()["usage"]["prompt_tokens"]
    shown = context.tidy(sent[0])
    assert shown[-1]["pictures"]
    with_it, without_it = tokens(shown), tokens([*shown[:-1], {k: v for k, v in shown[-1].items() if k != "pictures"}])
    print("tokens:", with_it, without_it)
    assert with_it - without_it > 50


def test_nothing_is_lost_when_a_long_chat_is_full_of_numbers(ollama, desk, monkeypatch):
    """When a chat is too long, Ollama leaves out the oldest messages without a word. Laxmana has to shorten it first."""
    ollama(8192)
    desk.choose()
    r = random.Random(1)
    for n in range(14):
        table = "\n".join(",".join(f"{r.uniform(0, 99999):.2f}" for _ in range(6)) for _ in range(15))
        desk.state.store.add_message("s", "user", f"Table {n}\n{table}")
        desk.state.store.add_message("s", "assistant", "Thank you, I have seen it.")
    sent, fit = [], context.fit
    monkeypatch.setattr(context, "fit", lambda *a: sent.append(fit(*a)) or sent[-1])
    desk.say("Thank you. Say OK.")
    messages = context.tidy(sent[0])
    assert len(messages) > 5 and "Table 13" in str(messages)

    def tokens(messages) -> int:
        body = {"model": MODEL, "messages": messages, "tools": tools, "max_tokens": 1}
        return httpx.post(ROOT + "/v1/chat/completions", json=body, timeout=600).raise_for_status().json()["usage"]["prompt_tokens"]
    from laxmana.gate import tool_schemas
    tools = tool_schemas(desk.state.gate.tools())
    whole, without_the_oldest = tokens(messages), tokens([messages[0], *messages[3:]])
    print("tokens:", whole, without_the_oldest, "guess:", context.size(messages) + context.size(tools))
    assert without_the_oldest < whole <= 8192 - 1024  # the same number would mean that Ollama had left it out already
