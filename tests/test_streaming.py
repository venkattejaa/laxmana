"""Answers that are shown while they are written. A stand-in server cuts them into small pieces, as real ones do."""

import asyncio
import json

import httpx
import pytest

from laxmana import agent, gate, providers
from laxmana.config import Settings
from laxmana.providers import OpenAIProvider
from laxmana.server import Bus
from laxmana.store import Store


def chunks(message, reason="stop", size=3):
    """The parts of a streamed answer. Text and arguments come a few letters at a time."""
    text = message.get("content") or ""
    out = [{"role": "assistant", "content": None}] + [{"content": text[i:i + size]} for i in range(0, len(text), size)]
    for n, c in enumerate(message.get("tool_calls") or []):
        args = c["function"]["arguments"]
        out.append({"tool_calls": [{"index": n, "id": c["id"], "function": {"name": c["function"]["name"], "arguments": ""}}]})
        out += [{"tool_calls": [{"index": n, "function": {"arguments": args[i:i + size]}}]} for i in range(0, len(args), size)]
    lines = [{"choices": [{"delta": d, "finish_reason": None}]} for d in out]
    if reason:
        lines += [{"choices": [{"delta": {}, "finish_reason": reason}]}, {"choices": [], "usage": {"total_tokens": 1}}]
    return lines


def sse(lines, done=True, breaks=False, network=7):
    """A streamed response. The network cuts it at any byte, also inside a letter."""
    data = "".join(f"data: {json.dumps(x, ensure_ascii=False)}\n\n" for x in lines) + ("data: [DONE]\n\n" if done else "")
    data = ": hello\n\n".encode() + data.encode()

    async def send():
        for i in range(0, len(data), network):
            await asyncio.sleep(0)  # as on a real network, others get a turn between the pieces
            yield data[i:i + network]
        if breaks:
            raise httpx.ReadError("gone")
    return httpx.Response(200, headers={"content-type": "text/event-stream; charset=utf-8"}, content=send())


def ask(*responses, text_calls=False, **options):
    """What the user was shown, and the reply."""
    left, shown = list(responses), []

    def server(request):
        body = json.loads(request.content)
        r = left.pop(0)
        return r(body) if callable(r) else r
    p = OpenAIProvider("http://model.test/v1", "m", text_calls=text_calls, retry_wait=0, transport=httpx.MockTransport(server), **options)
    return shown, asyncio.run(p.complete([{"role": "user", "content": "hi"}], [], shown.append))


@pytest.fixture(autouse=True)
def show_everything(monkeypatch):
    monkeypatch.setattr(providers, "SHOW_EVERY", 0)


def call(name, args, id="a"):
    return {"id": id, "function": {"name": name, "arguments": json.dumps(args)}}


def test_the_answer_grows_and_ends_the_same():
    text = "మీ రైలు శుక్రవారం.\u2028Next line\x85, and `code` 🚆"
    shown, reply = ask(sse(chunks({"content": text})))
    assert reply.text == text and not reply.calls
    assert len(shown) > 5 and all(text.startswith(s) for s in shown)
    assert [len(s) for s in shown] == sorted(len(s) for s in shown)


def test_without_someone_watching_nothing_is_streamed():
    def server(request):
        assert "stream" not in json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "whole"}}]})
    p = OpenAIProvider("http://model.test/v1", "m", transport=httpx.MockTransport(server))
    assert asyncio.run(p.complete([{"role": "user", "content": "hi"}], [])).text == "whole"


def test_private_thinking_and_calls_written_as_text_are_never_shown():
    text = '<think>the user is rude</think>I will look. 1 < 2.\n<tool_call>{"name": "read_file", "arguments": {"path": "a"}}</tool_call>'
    shown, reply = ask(sse(chunks({"content": text}, size=1)), text_calls=True)
    assert shown[-1] == "I will look. 1 < 2." and reply.calls[0].name == "read_file"
    assert not any(bad in s for s in shown for bad in ("think", "rude", "<t", "tool", "{"))
    shown, _ = ask(sse(chunks({"content": "<think>half a thought"}, size=1)))
    assert not any(shown)


@pytest.mark.parametrize("parts", [
    # one piece each, without a number: some servers leave it out
    [{"id": "a", "function": {"name": "one", "arguments": '{"x": 1}'}}, {"id": "b", "function": {"name": "two", "arguments": '{"x": 2}'}}],
    [{"function": {"name": "one", "arguments": '{"x": 1}'}}, {"function": {"name": "two", "arguments": '{"x": 2}'}}],
    # the same number for every call
    [{"index": 0, "id": "a", "function": {"name": "one", "arguments": '{"x": 1}'}}, {"index": 0, "id": "b", "function": {"name": "two", "arguments": '{"x": 2}'}}],
    # a new id on every piece
    [{"index": 0, "id": "a", "function": {"name": "one"}}, {"index": 0, "id": "q", "function": {"arguments": '{"x":'}},
     {"index": 0, "id": "r", "function": {"arguments": " 1}"}}, {"index": 1, "id": "b", "function": {"name": "two", "arguments": '{"x": 2}'}}],
    # two calls written at the same time
    [{"index": 0, "id": "a", "function": {"name": "one", "arguments": '{"x"'}}, {"index": 1, "id": "b", "function": {"name": "two", "arguments": '{"x"'}},
     {"index": 0, "function": {"arguments": ": 1}"}}, {"index": 1, "function": {"arguments": ": 2}"}}],
    # the name on every piece
    [{"index": 0, "id": "a", "function": {"name": "one", "arguments": '{"x"'}}, {"index": 0, "id": "a", "function": {"name": "one", "arguments": ": 1}"}},
     {"index": 1, "id": "b", "function": {"name": "two", "arguments": '{"x": 2}'}}],
])
def test_calls_in_pieces_are_put_together(parts):
    lines = [{"choices": [{"delta": {"tool_calls": [p]}, "finish_reason": None}]} for p in parts]
    _, reply = ask(sse([*lines, {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}]))
    assert [(c.name, c.args) for c in reply.calls] == [("one", {"x": 1}), ("two", {"x": 2})]


def test_a_call_that_stops_part_way_never_runs():
    half = chunks({"tool_calls": [call("run_command", {"command": "Remove-Item old.txt"})]}, reason=None)[:-4]
    # Complete JSON is no proof either: without an end, more calls may have been on their way.
    full = chunks({"tool_calls": [call("run_command", {"command": "x"})]}, reason=None)
    for lines in (half, full):
        for breaks in (False, True):
            with pytest.raises(RuntimeError, match="kept dropping"):
                ask(*[sse(lines, done=False, breaks=breaks) for _ in range(3)])


def test_after_a_drop_the_answer_starts_again():
    shown, reply = ask(sse(chunks({"content": "The first try"}, reason=None), done=False, breaks=True), sse(chunks({"content": "Second"})))
    assert reply.text == "Second"
    again = shown.index("")
    assert shown[again - 1].startswith("The first") and not any("first" in s for s in shown[again:])


def test_an_error_in_the_middle_is_reported_without_secrets():
    for lines in ([{"error": {"message": "out of memory, nvapi-abcdEFGH1234567890zz"}}], [{"error": "out of memory, nvapi-abcdEFGH1234567890zz"}]):
        with pytest.raises(RuntimeError, match="out of memory") as e:
            ask(sse([*chunks({"content": "Hel"}, reason=None), *lines]))
        assert "abcdEFGH" not in str(e.value)
    with pytest.raises(RuntimeError, match="can't read"):
        ask(sse([[1, 2]]))


def test_running_out_of_room_is_reported():
    assert "cut short" in ask(sse(chunks({"content": "partial"}, "length")))[1].text
    with pytest.raises(RuntimeError, match="used all its room"):
        ask(sse(chunks({"tool_calls": [call("run_command", {"command": "x"})]}, "length")))


def local(*responses):
    """The same with a model on this computer: what it was asked, what the user was shown, and the reply."""
    asked, shown, left = [], [], list(responses)

    def server(request):
        asked.append(json.loads(request.content))
        return left.pop(0)
    p = providers.LocalProvider("http://model.test/v1", "Tiny", retry_wait=0, transport=httpx.MockTransport(server))
    try:
        return asked, shown, asyncio.run(p.complete([{"role": "user", "content": "hi"}], [], shown.append))
    except RuntimeError as e:
        return asked, shown, e


def test_whole_calls_before_a_cut_one_are_used_once():
    a, b = call("read_file", {"path": "a.txt"}, "1"), call("read_file", {"path": "b.txt"}, "2")
    cut = {"id": "4", "type": "function", "function": {"name": "write_file", "arguments": '{"path": "c.txt", "content": "Dear'}}
    reply = ask(sse(chunks({"content": "Let me look.", "tool_calls": [a, b, a, cut]}, "length")))[1]
    assert [(c.name, c.args) for c in reply.calls] == [("read_file", {"path": "a.txt"}), ("read_file", {"path": "b.txt"})]


@pytest.mark.parametrize("message", [
    {"content": "Sure. " + "\n" * 9000}, {"content": "Look: " + "and then the file " * 900},
    {"tool_calls": [{"id": "1", "function": {"name": "search_files", "arguments": '{"query": "' + "tesseract " * 900}}]}])
def test_a_model_that_repeats_itself_is_stopped_and_gets_one_more_try(message):
    stuck = chunks(message, "length")
    asked, shown, reply = local(sse(stuck), sse(chunks({"content": "It draws a cube."})))
    assert reply.text == "It draws a cube." and shown[-1] == "It draws a cube." and "" in shown
    assert "repeat_penalty" not in asked[0] and asked[1]["repeat_penalty"] > 1
    assert max(map(len, shown)) < 1500  # stopped long before the end
    asked, _, problem = local(sse(stuck), sse(stuck))
    assert len(asked) == 2 and "Tiny got stuck" in str(problem) and "Model button" in str(problem)


def test_the_same_call_again_and_again_counts_once():
    many = [call("list_dir", {"path": "Documents"}, str(n)) for n in range(200)]
    asked, _, reply = local(sse(chunks({"tool_calls": many}, "length")))
    assert [(c.name, c.args) for c in reply.calls] == [("list_dir", {"path": "Documents"})] and len(asked) == 1


def test_long_answers_are_not_taken_for_a_loop():
    table = "\n".join(f"| {n} | {n * n} | {'-' * 40} |" for n in range(200))
    for text in ("=" * 1100, table, "".join(f"def f{n}():\n    return {n}\n\n\n" for n in range(200))):
        assert local(sse(chunks({"content": text})))[2].text == text.strip()
    # A model from a service is not watched. It pays for its own mistakes, and big ones do not make this one.
    assert ask(sse(chunks({"content": "ha" * 2000})))[1].text == "ha" * 2000


def test_a_server_that_cannot_stream_with_tools_is_asked_again():
    asked = []

    def server(body):
        asked.append(body.get("stream"))
        return httpx.Response(500, json={"error": {"message": "Cannot use tools with stream"}}) if body.get("stream") else \
            httpx.Response(200, json={"choices": [{"message": {"content": "whole"}}]})
    assert ask(server, server)[1].text == "whole" and asked == [True, None]


def test_an_answer_that_never_ends_is_given_up():
    async def forever():
        while True:
            yield b'data: {"choices": [{"delta": {"content": "a"}}]}\n\n'
            await asyncio.sleep(0.01)
    with pytest.raises(RuntimeError, match="did not answer within"):
        ask(httpx.Response(200, headers={"content-type": "text/event-stream"}, content=forever()), seconds=0.3)


# In a chat

@pytest.fixture
def chat(tmp_path):
    (tmp_path / "a.txt").write_text("hello")
    store, events, hooks = Store(tmp_path / "t.db"), [], []

    def on(e):
        events.append(e)
        for hook in hooks:
            hook(e)
    g = gate.Gate(Settings(data_dir=tmp_path / "data", roots=[tmp_path], approval_seconds=5), store, on)

    def start(*responses):
        left = list(responses)
        p = OpenAIProvider("http://model.test/v1", "m", retry_wait=0, transport=httpx.MockTransport(lambda request: left.pop(0)))
        return agent.Agent(p, g, store, on)
    yield start, store, events, hooks
    store.close()


def drafts(events):
    return [e["content"] for e in events if e["type"] == "draft"]


def test_text_before_a_tool_is_taken_back(chat):
    start, store, events, _ = chat
    first = chunks({"content": "Let me look.", "tool_calls": [call("read_file", {"path": "a.txt"})]}, "tool_calls")
    assert asyncio.run(start(sse(first), sse(chunks({"content": "It says hello."}))).turn("s", "read a.txt")) == "It says hello."
    kinds = [(e["type"], e.get("content")) for e in events]
    assert kinds.index(("draft", "")) < [k for k, _ in kinds].index("tool")
    assert drafts(events)[-1] == ""
    assert [m["content"] for m in store.messages("s")] == ["read a.txt", "It says hello."]


def test_a_new_message_takes_back_the_answer(chat):
    start, store, events, hooks = chat
    a = start(sse(chunks({"content": "A long wrong answer"})), sse(chunks({"content": "Right"})))
    hooks.append(lambda e: e.get("content") == "A long" and a.steer("s", "no, the other one"))
    assert asyncio.run(a.turn("s", "go")) == "Right"
    assert [m["content"] for m in store.messages("s")] == ["go", "no, the other one", "Right"]
    after = events[[e.get("content") for e in events].index("no, the other one"):]
    assert drafts(after)[0] == "" and not any("wrong" in d for d in drafts(after))


def test_stop_keeps_what_the_user_already_saw(chat):
    start, store, events, hooks = chat
    a = start(sse(chunks({"content": "First. Second. Third."})))

    async def go():
        task = asyncio.create_task(a.turn("s", "tell me"))
        hooks.append(lambda e: e["type"] == "draft" and e["content"].startswith("First. S") and task.cancel())
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(go())
    seen = max(drafts(events), key=len)
    last = [e for e in events if e["type"] == "message"][-1]
    assert last["content"] == store.messages("s")[-1]["content"] == f"{seen}\n\n[stopped]" and last["stopped"]
    assert "Third" not in last["content"] and drafts(events)[-1] == ""


def test_an_error_takes_back_the_answer(chat):
    start, store, events, _ = chat
    with pytest.raises(RuntimeError, match="out of memory"):
        asyncio.run(start(sse([*chunks({"content": "Hel"}, reason=None), {"error": "out of memory"}])).turn("s", "hi"))
    assert drafts(events)[-1] == "" and [m["role"] for m in store.messages("s")] == ["user"]


def test_a_long_answer_does_not_flood_the_page(chat, monkeypatch):
    monkeypatch.setattr(providers, "SHOW_EVERY", 0.15)
    start, _, events, _ = chat
    text = "word " * 4000
    assert asyncio.run(start(sse(chunks({"content": text}), network=500)).turn("s", "go")) == text.strip()
    assert 1 <= len(drafts(events)) < 100


def test_a_slow_page_misses_drafts_but_nothing_else():
    bus, page, phone = Bus(), asyncio.Queue(maxsize=200), asyncio.Queue(maxsize=200)
    bus.queues = {page: True, phone: False}
    for i in range(1000):
        bus.publish({"type": "draft", "session_id": "s", "content": "x" * (i + 1)})
    bus.publish({"type": "draft", "session_id": "s", "content": ""})
    bus.publish({"type": "message", "content": "done"})
    got = [page.get_nowait() for _ in range(page.qsize())]
    assert [e["content"] for e in got[-2:]] == ["", "done"] and len(got) < 50
    assert [phone.get_nowait()["type"] for _ in range(phone.qsize())] == ["message"]
