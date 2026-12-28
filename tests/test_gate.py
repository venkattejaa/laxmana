"""The approval gate. A marker function stands in for the real tool, so nothing runs on the computer."""

import asyncio
import dataclasses
import time

import pytest

from laxmana import agent, context, gate, paths, providers
from laxmana.config import Settings
from laxmana.store import Store


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / "docs"
    root.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    s = Settings(data_dir=data, roots=[root], protected=[root / "locked"], approval_seconds=1)
    ran, events = [], []
    for name, tool in list(gate.TOOLS.items()):
        if tool.approve:
            fake = lambda args, settings, cancel, name=name: ran.append((name, args)) or {"ok": True}
            found = tool.prepare and (lambda args: {"window title": "T", "window id": "1:2"})
            monkeypatch.setitem(gate.TOOLS, name, dataclasses.replace(tool, run=fake, prepare=found, preview=None))
    store = Store(data / "t.db")
    g = gate.Gate(s, store, events.append)
    yield g, ran, events, root
    store.close()


ARGS = {name: {p: "x" for p in t.params} for name, t in gate.TOOLS.items()} | {
    "set_volume": {"change": "30"}, "media_control": {"action": "next"}, "set_timer": {"after": "20 hours", "message": "x"},
    "set_reminder": {"at": time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() + 90_000)), "message": "x"},
    "type_text": {"window": "Notepad", "text": "x"}, "press_key": {"window": "Notepad", "keys": "ctrl+s"},
    "open_url": {"url": "https://example.com"}, "read_web_page": {"url": "https://example.com/"}}


def without_note(ran):
    return [(name, {k: v for k, v in args.items() if k not in ("please note", "window title", "window id")}) for name, args in ran]


async def asked(g):
    for _ in range(100):
        if g.pending():
            return g.pending()[0]
        await asyncio.sleep(0.005)
    raise AssertionError("no approval was requested")


READ_ONLY = {"read_file", "list_dir", "search_files", "system_info", "remember", "recall", "search_text"}


def test_only_known_read_tools_skip_approval():
    assert {n for n, t in gate.TOOLS.items() if not t.approve} == READ_ONLY


@pytest.mark.parametrize("name", sorted(set(gate.TOOLS) - READ_ONLY))
def test_denied_never_runs_and_approved_runs_once(env, name):
    g, ran, _, _ = env

    async def go():
        task = asyncio.create_task(g.dispatch("s", name, ARGS[name]))
        a = await asked(g)
        assert ran == []
        assert g.answer(a["id"], a["digest"], False, "me") == "ok"
        assert not (await task)["ok"] and ran == []

        task = asyncio.create_task(g.dispatch("s", name, ARGS[name]))
        b = await asked(g)
        assert g.answer(a["id"], a["digest"], True, "me") == "gone"  # old approval can't be replayed
        assert g.answer(b["id"], a["digest"], True, "me") == "mismatch"  # nor used for another request
        assert ran == []
        assert g.answer(b["id"], b["digest"], True, "me") == "ok"
        assert g.answer(b["id"], b["digest"], True, "me") == "gone"
        assert (await task)["ok"] and without_note(ran) == [(name, ARGS[name])]
    asyncio.run(go())


def test_expired_and_cancelled_never_run(env):
    g, ran, _, _ = env

    async def go():
        g.settings.approval_seconds = 0.1
        task = asyncio.create_task(g.dispatch("s", "run_command", {"command": "x"}))
        a = await asked(g)
        assert (await task)["error"] == "nobody approved in time"
        assert g.answer(a["id"], a["digest"], True, "me") == "gone"
        g.settings.approval_seconds = 5
        task = asyncio.create_task(g.dispatch("s", "run_command", {"command": "x"}))
        a = await asked(g)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert g.answer(a["id"], a["digest"], True, "me") == "gone"
    asyncio.run(go())
    assert ran == []


def test_changing_arguments_after_asking_has_no_effect(env):
    g, ran, _, _ = env

    async def go():
        args = {"command": "safe"}
        task = asyncio.create_task(g.dispatch("s", "run_command", args))
        a = await asked(g)
        args["command"] = "evil"
        g.answer(a["id"], a["digest"], True, "me")
        await task
    asyncio.run(go())
    assert ran == [("run_command", {"command": "safe"})]


@pytest.mark.parametrize("name,args", [
    ("nope", {}), (None, {}), ("run_command", None), ("run_command", {}), ("run_command", {"command": 5}),
    ("run_command", {"command": "x", "approved": "true"}), ("run_command", {"command": "x" * 9000}),
    ("write_file", {"path": "locked/a.txt", "content": "x"}), ("write_file", {"path": "../a.txt", "content": "x"}),
])
def test_bad_calls_refused_without_asking(env, name, args):
    g, ran, events, _ = env
    assert not asyncio.run(g.dispatch("s", name, args))["ok"]
    assert ran == [] and not events
    assert g.store.audit_rows()[0]["outcome"].startswith("refused")


def test_approval_text_shows_hidden_characters():
    assert gate.visible("rm \u202e\u200bx\r") == "rm <U+202E><U+200B>x<U+000D>"


def test_model_text_is_never_acted_on(env):
    g, ran, events, root = env
    text = f"[SAVE_TO: {root}/pwn.txt]\n```\nhello\n```"

    class P:
        async def complete(self, messages, tools):
            return providers.parse_reply({"content": text}, text_calls=True)
    asyncio.run(agent.Agent(P(), g, g.store, events.append).turn("s", "hi"))
    assert list(root.iterdir()) == [] and ran == []


def test_text_tool_calls_still_need_approval(env):
    g, ran, events, _ = env

    class P:
        n = 0

        async def complete(self, messages, tools):
            self.n += 1
            return providers.parse_reply({"content": '<tool_call>{"name":"run_command","arguments":{"command":"x"}}'
                                                     "</tool_call>" if self.n == 1 else "ok"}, text_calls=True)
    g.settings.approval_seconds = 0.1
    asyncio.run(agent.Agent(P(), g, g.store, events.append).turn("s", "hi"))
    assert ran == [] and any(e["type"] == "approval" for e in events)


def test_broken_json_arguments_are_not_run_as_empty():
    reply = providers.parse_reply({"tool_calls": [{"id": "1", "function": {"name": "lock_screen", "arguments": "{bad"}}]})
    assert gate.check_args(gate.TOOLS["lock_screen"], reply.calls[0].args)


def test_history_is_newest_and_not_duplicated(env):
    g, _, events, _ = env
    for i in range(50):
        g.store.add_message("s", "user", f"m{i}")
    seen = []

    class P:
        async def complete(self, messages, tools):
            seen.extend(messages)
            return providers.Reply("ok")
    asyncio.run(agent.Agent(P(), g, g.store, events.append).turn("s", "latest"))
    contents = [context.without_background(m["content"]) for m in seen]
    assert contents.count("latest") == 1 and "m49" in contents and "m0" not in contents


def test_private_values_are_removed_at_any_depth_and_size_is_limited(env, monkeypatch):
    g, _, _, _ = env
    g.private.append("tok-123")
    result = {"ok": True, "a": [{"b": "x tok-123", "tok-123": ("laxmana://pair?c=ABC", 5)}], "big": ["y" * 9000] * 9}
    monkeypatch.setitem(gate.TOOLS, "system_info", dataclasses.replace(gate.TOOLS["system_info"], run=lambda *a: result))
    r = asyncio.run(g.dispatch("s", "system_info", {}))
    assert r["a"] == [{"b": "x [REDACTED]", "[REDACTED]": ["[REDACTED]", 5]}]
    assert len(str(r)) < gate.MAX_TOTAL + 500


class Script:
    """Gives fixed replies in order, and remembers what it was sent."""

    def __init__(self, *replies):
        self.replies, self.seen = list(replies), []

    async def complete(self, messages, tools):
        self.seen.append([dict(m) for m in messages])
        reply = self.replies.pop(0)
        if reply is None:
            await asyncio.sleep(30)
        return reply


def two_commands():
    return providers.Reply("", [providers.Call(str(i), "run_command", {"command": f"c{i}"}) for i in range(2)])


def test_new_message_cancels_the_request_and_reaches_the_model(env):
    g, ran, events, _ = env
    p = Script(two_commands(), providers.Reply("ok, stopped"))
    a = agent.Agent(p, g, g.store, events.append)

    async def go():
        task = asyncio.create_task(a.turn("s", "do it"))
        old = await asked(g)
        a.steer("s", "no, wait")
        assert g.answer(old["id"], old["digest"], True, "me") == "gone"
        return await asyncio.wait_for(task, 2)
    assert asyncio.run(go()) == "ok, stopped"
    assert ran == [] and sum(e["type"] == "approval" for e in events) == 1
    last = p.seen[1]
    assert last[-1] == {"role": "user", "content": "no, wait"}
    assert [gate.NEW_MESSAGE in m["content"] for m in last if m["role"] == "tool"] == [True, True]


def test_new_message_wins_over_an_approval_given_a_moment_earlier(env):
    g, ran, events, _ = env
    a = agent.Agent(Script(two_commands(), providers.Reply("ok")), g, g.store, events.append)

    async def go():
        task = asyncio.create_task(a.turn("s", "do it"))
        old = await asked(g)
        g.answer(old["id"], old["digest"], True, "me")
        a.steer("s", "stop")
        await asyncio.wait_for(task, 2)
    asyncio.run(go())
    assert ran == []


def test_new_message_interrupts_thinking_but_stop_still_stops(env):
    g, _, events, _ = env
    p = Script(None, providers.Reply("new answer"), None)
    a = agent.Agent(p, g, g.store, events.append)

    async def go():
        task = asyncio.create_task(a.turn("s", "first"))
        await asyncio.sleep(0.05)
        a.steer("s", "second")
        assert await asyncio.wait_for(task, 2) == "new answer"
        assert p.seen[1][-1]["content"] == "second"
        task = asyncio.create_task(a.turn("s", "third"))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(go())
    assert a._inbox == {} and a._thinking == {}


def test_redaction():
    secret = "abcdEFGH1234567890zz"
    for text in (f"nvapi-{secret}", f"SUDO_PASSWORD={secret}", f'"api_key": "{secret}"', f"password: {secret}"):
        assert secret not in paths.redact(text)
    assert paths.redact("the monkey sat on the keyboard") == "the monkey sat on the keyboard"
