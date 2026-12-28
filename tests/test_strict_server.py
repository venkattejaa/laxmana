"""Drives the real agent and the real provider against a stand-in server as strict as the strictest real ones.

Real servers and chat templates differ in what they accept. This one refuses everything that some of them refuse.
"""

import asyncio
import json
import re
import time

import httpx
import pytest

from laxmana import agent, gate, providers
from laxmana.config import Settings
from laxmana.providers import OpenAIProvider
from laxmana.store import Store
from test_streaming import chunks, sse


def problem(body: dict) -> str | None:
    messages, names, seen_ids = body["messages"], {t["function"]["name"] for t in body["tools"]}, set()
    if not names or len(names) != len(body["tools"]):
        return "tool names repeat"
    if messages[0]["role"] != "system" or any(m["role"] == "system" for m in messages[1:]):
        return "system must be first and only once"
    if len(messages) < 2 or messages[1]["role"] != "user":
        return "the first message must be from the user"
    if messages[-1]["role"] == "assistant":
        return "the last message is from the assistant"
    waiting: list[str] = []
    before = "system"
    for m in messages[1:]:
        role = m["role"]
        if set(m) - {"role", "content", "tool_calls", "tool_call_id"} or not isinstance(m["content"], str):
            return "odd message"
        if role == "tool":
            if not waiting or m["tool_call_id"] != waiting.pop(0):
                return "a tool result does not follow its call"
        elif waiting:
            return "a call has no result"
        elif role == before:
            return f"two {role} messages in a row"
        if role == "assistant":
            if not m["content"].strip() and not m.get("tool_calls"):
                return "empty assistant message"
            if "<tool_call>" in m["content"]:
                return "the call is there twice"
            for c in m.get("tool_calls", []):
                if c["id"] in seen_ids or not re.fullmatch(r"[A-Za-z0-9_\-:.]{1,64}", c["id"]):
                    return f"bad or repeated id {c['id']!r}"
                seen_ids.add(c["id"])
                waiting.append(c["id"])
                if not re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", c["function"]["name"]):
                    return "bad function name"
                if not isinstance(json.loads(c["function"]["arguments"]), dict):
                    return "arguments must be an object"
        before = role
    return "a call has no result" if waiting else None


class Server:
    streams = False  # a server that doesn't know "stream" just sends the whole answer

    def __init__(self, *replies):
        self.replies, self.bodies = list(replies), []

    def __call__(self, request):
        body = json.loads(request.content)
        self.bodies.append(body)
        if why := problem(body):
            return httpx.Response(400, text=why)
        r = self.replies.pop(0)
        message = {"content": r} if isinstance(r, str) else r
        if self.streams and body.get("stream"):
            return sse(chunks(message))
        return httpx.Response(200, json={"choices": [{"message": message}]})


def calls(*wanted, content="", ids=None):
    return {"content": content, "tool_calls": [
        {"id": (ids or {}).get(i, "call_0"), "type": "function", "function": {"name": n, "arguments": a if isinstance(a, str) else json.dumps(a)}}
        for i, (n, a) in enumerate(wanted)]}


@pytest.fixture(params=[False, True], ids=["whole", "streamed"])
def world(tmp_path, request, monkeypatch):
    monkeypatch.setattr(Server, "streams", request.param)
    (tmp_path / "docs").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "docs/a.txt").write_text("hello")
    store, events, hooks = Store(tmp_path / "data/t.db"), [], {}
    g = gate.Gate(Settings(data_dir=tmp_path / "data", roots=[tmp_path / "docs"], approval_seconds=5), store, lambda e: on(e))

    def on(e):
        events.append(e)
        if e["type"] == "approval":
            hooks.get("approval", lambda a: g.answer(a["id"], a["digest"], False, "me"))(e["approval"])

    def start(server, text_calls=False):
        p = OpenAIProvider("http://model.test/v1", "m", text_calls=text_calls, retry_wait=0, transport=httpx.MockTransport(server))
        return agent.Agent(p, g, store, on)
    yield start, store, hooks
    store.close()


READ = ("read_file", {"path": "a.txt"})


def test_servers_that_reuse_ids_or_leave_them_out(world):
    start, _, _ = world
    server = Server(calls(READ, READ), calls(READ), calls(READ, ids={0: None}), calls(READ, ids={0: "x" * 99}), "done")
    assert asyncio.run(start(server).turn("s", "read")) == "done"
    assert [json.loads(m["content"])["text"] for m in server.bodies[-1]["messages"] if m["role"] == "tool"] == ["hello"] * 5


def test_calls_written_as_text_are_sent_back_once(world):
    start, _, _ = world
    text = 'I will look.\n<tool_call>{"name":"read_file","arguments":{"path":"a.txt"}}</tool_call>'
    server = Server(text, text, "done")
    assert asyncio.run(start(server, text_calls=True).turn("s", "read")) == "done"
    assert server.bodies[1]["messages"][2]["content"] == "I will look."


def test_a_broken_text_call_is_returned_to_the_model_not_shown_to_the_user(world):
    start, _, _ = world
    server = Server('<tool_call>{"name": "read_file", "argum</tool_call>', '<tool_call>{"name":"read_file"', "sorry, done")
    assert asyncio.run(start(server, text_calls=True).turn("s", "read")) == "sorry, done"


def test_odd_names_and_arguments(world):
    start, _, _ = world
    server = Server(calls(("read file!", {}), ("", {}), ("read_file", "{bad"), ("read_file", "[1]"), ("read_file", "")), "done")
    assert asyncio.run(start(server).turn("s", "read")) == "done"


def without_clock(text):
    return re.sub(r"\n\n<background>\nThe time now: \d\d:\d\d\n</background>", "", text)


def test_the_rules_are_the_same_in_the_next_minute(world, monkeypatch):
    """A model on this computer reads everything after the first changed word again. That can take a minute."""
    start, _, _ = world
    server, real = Server("ok", "ok"), time.strftime
    for minute in ("09:59", "10:00"):
        monkeypatch.setattr(agent.time, "strftime", lambda f, *a: minute if f == "%H:%M" else real(f, *a))
        asyncio.run(start(server).turn("s", "hello"))
    first, second = (b["messages"] for b in server.bodies)
    assert first[0] == second[0] and "09:59" in first[1]["content"] and "10:00" in second[-1]["content"]


def test_after_a_stopped_turn(world):
    start, store, _ = world
    for text in ("first", "second"):  # both turns were stopped, so nothing answered them
        store.add_message("s", "user", text)
    server = Server("ok")
    asyncio.run(start(server).turn("s", "third"))
    assert without_clock(server.bodies[0]["messages"][1]["content"]) == "first\n\nsecond\n\nthird"
    assert [m["content"] for m in store.messages("s")] == ["first", "second", "third", "ok"]  # the saved chat is unchanged


def test_reminders_and_a_long_chat_that_starts_with_an_answer(world):
    start, store, _ = world
    store.add_message("main", "assistant", "Reminder: call home")
    store.add_message("main", "assistant", "Reminder: tea")
    server = Server("ok", "ok")
    asyncio.run(start(server).turn("main", "what were they?"))
    assert "call home" in json.dumps(server.bodies[0]) and "tea" in json.dumps(server.bodies[0])
    for i in range(41):
        store.add_message("main", "assistant" if i % 2 else "user", f"m{i}")
    asyncio.run(start(server).turn("main", "and now?"))


def test_a_new_message_during_a_request(world):
    start, _, hooks = world
    server = Server(calls(("run_command", {"command": "x"}), READ), calls(READ), "done")
    a = start(server)
    hooks["approval"] = lambda approval: a.steer("s", "never mind, read it")
    assert asyncio.run(a.turn("s", "run")) == "done"
    assert server.bodies[1]["messages"][-1] == {"role": "user", "content": "never mind, read it"}


def test_two_new_messages_while_thinking(world):
    start, _, _ = world
    server = Server("late", "done")
    a = start(server)
    real, first = a.provider.complete, []

    async def slow(*request):
        if not first:
            first.append(1)
            a.steer("s", "two")
            a.steer("s", "three")
            await asyncio.sleep(5)
        return await real(*request)
    a.provider.complete = slow
    assert asyncio.run(a.turn("s", "one")) in ("late", "done")
    assert without_clock(server.bodies[-1]["messages"][-1]["content"]) == "one\n\ntwo\n\nthree"


def test_a_very_long_turn_still_makes_sense_after_shortening(world):
    start, _, _ = world
    server = Server(*[calls(READ, ("list_dir", {"path": "."}))] * 11, "done")
    a = start(server)
    a.provider.room = 3600
    assert asyncio.run(a.turn("s", "work")) == "done"
