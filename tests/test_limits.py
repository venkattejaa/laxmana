"""Model limits (mocked, no network) and honest reporting for admin commands (no real UAC prompt)."""

import asyncio
import json
import threading

import httpx
import pytest

from laxmana import executor
from laxmana.config import Settings
from laxmana.providers import OpenAIProvider


def ask(handler, **kw):
    p = OpenAIProvider("http://model.test/v1", "m", "k", transport=httpx.MockTransport(handler), **kw)
    return asyncio.run(p.complete([{"role": "user", "content": "hi"}], []))


def answer(message, reason="stop"):
    return lambda request: httpx.Response(200, json={"choices": [{"message": message, "finish_reason": reason}]})


def test_request_uses_the_settings():
    sent = []

    def handler(request):
        sent.append((json.loads(request.content), request.extensions["timeout"]["read"], request.headers["authorization"]))
        return answer({"content": "hello"})(request)
    assert ask(handler, seconds=77, max_tokens=555).text == "hello"
    assert sent[0][0]["max_tokens"] == 555 and sent[0][1:] == (77, "Bearer k")


def test_slow_and_unreachable_models_give_clear_errors():
    def slow(request):
        raise httpx.ReadTimeout("x")

    def down(request):
        raise httpx.ConnectError("x")
    with pytest.raises(RuntimeError, match="did not answer within"):
        ask(slow)
    with pytest.raises(RuntimeError, match="Could not connect"):
        ask(down)


def test_running_out_of_tokens_is_reported():
    with pytest.raises(RuntimeError, match="used all its room"):
        ask(answer({"content": ""}, "length"))
    cut_call = {"tool_calls": [{"id": "1", "function": {"name": "run_command", "arguments": '{"command": "Remove-'}}]}
    with pytest.raises(RuntimeError, match="used all its room"):
        ask(answer(cut_call, "length"))
    assert "cut short" in ask(answer({"content": "partial"}, "length")).text


def test_admin_command_never_claims_it_was_stopped(monkeypatch, tmp_path):
    monkeypatch.setattr(executor, "OS", "Windows")
    s, args = Settings(data_dir=tmp_path), {"command": "x"}
    monkeypatch.setattr(executor, "_run", lambda *a: {"ok": False, "exit_code": 1, "note": "stopped after 120s"})
    r = executor.run_admin(args, s, threading.Event())
    assert not r["ok"] and "may still be running" in r["note"]
    monkeypatch.setattr(executor, "_run", lambda *a: {"ok": True, "exit_code": 0})
    r = executor.run_admin(args, s, threading.Event())
    assert r["ok"] and "not captured" in r["note"]
