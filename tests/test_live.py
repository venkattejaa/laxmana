"""Starts the real server and runs one harmless command through the whole path, plus stop and timeout."""

import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

from laxmana import executor
from laxmana.config import Settings

ROOT = Path(__file__).parent.parent


@pytest.fixture
def live(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen([sys.executable, "-m", "laxmana", "serve", "--provider", "fake", "--port", str(port),
                             "--data", str(tmp_path)], cwd=ROOT, stdout=subprocess.PIPE, text=True)
    try:
        token = None
        for line in proc.stdout:
            if m := re.search(r"/#(\S+)", line):
                token = m.group(1)
                break
        assert token
        client = httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"Authorization": f"Bearer {token}"}, timeout=30)
        for _ in range(100):
            try:
                client.get("/api/status")
                break
            except httpx.ConnectError:
                time.sleep(0.1)
        yield client
        client.close()
    finally:
        proc.kill()
        proc.wait()


def chat(client, text, approve):
    """Send a message, answer the approval, return all events until the turn ends."""
    events = []
    with client.stream("GET", "/api/events") as stream:
        for line in stream.iter_lines():
            if line == "event: ready":
                assert client.post("/api/chat", json={"session_id": "t", "text": text}).status_code == 202
            if not line.startswith("data: {\""):
                continue
            e = json.loads(line[6:])
            events.append(e)
            if e["type"] == "approval":
                a = e["approval"]
                r = client.post(f"/api/approvals/{a['id']}", json={"digest": a["digest"], "approve": approve})
                assert r.status_code == 200
            if e["type"] == "idle":
                return events


def test_whole_path(live):
    windows = executor.OS == "Windows"
    command = "Write-Output ('lax' + 'mana-' + (6*7))" if windows else "echo laxmana-$((6*7))"
    denied = chat(live, "run: " + command, False)
    assert "laxmana-42" not in json.dumps(denied)
    allowed = chat(live, "run: " + command, True)
    assert "laxmana-42" in allowed[-2]["content"]
    outcomes = [r["outcome"] for r in live.get("/api/audit").json()]
    assert outcomes == ["ok", "started", "refused: the user said no"]


def test_timeout_and_stop_kill_the_command(tmp_path):
    sleep = "Start-Sleep 60" if executor.OS == "Windows" else "sleep 60; true"
    s = Settings(data_dir=tmp_path, command_seconds=2)
    start = time.monotonic()
    r = executor.run_command({"command": sleep}, s, threading.Event())
    assert "stopped after" in r["note"] and time.monotonic() - start < 15
    cancel = threading.Event()
    threading.Timer(1, cancel.set).start()
    s.command_seconds = 60
    start = time.monotonic()
    r = executor.run_command({"command": sleep}, s, cancel)
    assert r["note"] == "stopped by user" and time.monotonic() - start < 15


def test_a_stopped_command_shows_what_it_printed(tmp_path):
    r = executor.run_python({"code": "print('got here')\nimport time\ntime.sleep(60)"},
                            Settings(data_dir=tmp_path, command_seconds=3), threading.Event())
    assert r["stdout"] == "got here" and r["note"] == "stopped after 3s" and not r["ok"]


def test_endless_output_does_not_fill_the_memory():
    def python(code, seconds=30, **more):
        return executor._run([sys.executable, "-c", code], seconds, threading.Event(), **more)

    most = 2 * executor._Output.KEEP + 100
    r = python("print('first'); [print('x' * 9999) for _ in range(900)]; print('last')")
    assert r["ok"] and r["stdout"].startswith("first") and r["stdout"].endswith("last")
    assert "bytes left out" in r["stdout"] and len(r["stdout"]) < most
    r = python("while True: print('x' * 9999)", seconds=2)
    assert r["note"] == "stopped after 2s" and len(r["stdout"]) < most
    # The input is bigger than what fits in a pipe: with a program that sends it back, and one that never reads it.
    r = python("import sys; sys.stdout.write(sys.stdin.read())", data=b"z" * 800_000)
    assert r["ok"] and r["stdout"] == "z" * 800_000
    r = python("print('done')", data=b"z" * 800_000)
    assert r["ok"] and r["stdout"] == "done"


def test_command_does_not_see_secret_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("SOME_API_KEY", "leak-me")
    r = executor.run_python({"code": "import os; print(os.getenv('SOME_API_KEY'), 'నమస్తే')"},
                            Settings(data_dir=tmp_path), threading.Event())
    assert r["stdout"] == "None నమస్తే" and os.getenv("SOME_API_KEY") == "leak-me"
