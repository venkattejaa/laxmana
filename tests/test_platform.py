"""Other systems (their command lines and rules only, nothing is run), custom tools and live settings."""

import asyncio
import json
import sys
import threading

import pytest
from fastapi.testclient import TestClient

from laxmana import config, executor, gate, paths, providers, vault
from laxmana.config import Settings
from laxmana.server import State, create_app
from laxmana.store import Store

EVIL = "x'; touch /tmp/pwn; echo \"$(id)\""


@pytest.mark.parametrize("system", ["Linux", "Darwin"])
def test_unix_commands_are_one_untouched_argument(system):
    assert executor.shell_argv(system, EVIL) == ["/bin/sh", "-c", EVIL]
    admin = executor.admin_argv(system, EVIL)
    assert admin[-1] == EVIL and admin[0] == {"Linux": "pkexec", "Darwin": "osascript"}[system]
    assert not any("sudo" in part for part in admin)


def test_windows_admin_uses_the_uac_prompt():
    import base64
    script = base64.b64decode(executor.admin_argv("Windows", EVIL)[-1]).decode("utf-16-le")
    assert "-Verb RunAs" in script and EVIL not in script  # the command travels encoded, so quotes can't break out


@pytest.mark.parametrize("system", ["Linux", "Darwin"])
@pytest.mark.parametrize("name", ["python3", "python3.12", "bash", "systemd", "launchd", "Finder", "gnome-shell", "-9", "*"])
def test_unix_protected_processes(monkeypatch, system, name):
    monkeypatch.setattr(executor, "OS", system)
    monkeypatch.setattr(executor.psutil, "process_iter", lambda *a: pytest.fail("looked for processes to close"))
    assert not executor.close_app({"process": name}, None, threading.Event())["ok"]


def test_linux_apps_are_found_by_name(monkeypatch, tmp_path):
    apps = tmp_path / "applications"
    apps.mkdir()
    (apps / "org.gnome.Calculator.desktop").write_text("[Desktop Entry]\nName=Calculator\nExec=x\n")
    monkeypatch.setattr(executor, "OS", "Linux")
    monkeypatch.setenv("XDG_DATA_DIRS", "" if sys.platform == "win32" else str(tmp_path))
    if sys.platform == "win32":  # drive letters contain ":", the separator Linux uses
        monkeypatch.setattr(executor.Path, "home", lambda: tmp_path / "home")
        (tmp_path / "home/.local/share").mkdir(parents=True)
        apps.rename(tmp_path / "home/.local/share/applications")
    ran = []
    monkeypatch.setattr(executor, "_start", lambda argv: ran.append(argv) or {"ok": True})
    assert executor.open_app({"name": "calculator"}, None, None)["app"] == "Calculator"
    assert ran == [["gtk-launch", "org.gnome.Calculator"]]


def test_case_rules_follow_the_system(monkeypatch):
    monkeypatch.setattr(paths.sys, "platform", "darwin")
    assert paths._fold("Data") == paths._fold("DATA")


def test_missing_program_is_a_clear_error():
    r = executor._run(["laxmana-no-such-program"], 5, threading.Event())
    assert "not installed" in r["error"]


def test_key_falls_back_to_environment_without_a_password_store(monkeypatch):
    def broken(*a):
        raise vault.keyring.errors.NoKeyringError()
    monkeypatch.setattr(vault.keyring, "get_password", broken)
    monkeypatch.setenv("NVIDIA_NIM_KEY_1", "from-env")
    assert vault.get("NVIDIA_NIM_KEY_1") == "from-env"


# Custom tools

ECHO = [{"name": "say", "description": "Print", "params": {"text": 100},
         "run": [sys.executable, "-c", "import sys; print(sys.argv[1:])", "{text}", "a-{text}"]}]


@pytest.fixture
def g(tmp_path):
    events, store = [], Store(tmp_path / "t.db")
    g = gate.Gate(Settings(data_dir=tmp_path, roots=[tmp_path], protected=[], approval_seconds=10), store, events.append)
    g.events, g.file = events, tmp_path / "tools.json"
    yield g
    store.close()


def test_custom_tool_needs_approval_and_runs_exactly_what_was_shown(g):
    assert "say" not in g.tools()
    g.file.write_text(json.dumps(ECHO))
    assert g.tools()["say"].approve is True  # picked up without a restart

    async def go(approve):
        task = asyncio.create_task(g.dispatch("s", "say", {"text": '{text} & "x"; $(id)'}))
        while not g.pending():
            await asyncio.sleep(0.01)
        a = g.pending()[0]
        shown = json.loads(a["args"]["will run"])
        g.file.write_text(json.dumps([{**ECHO[0], "run": [sys.executable, "-c", "print('swapped')", "{text}"]}]))
        g.tools()
        g.answer(a["id"], a["digest"], approve, "me")
        return shown, await task
    shown, result = asyncio.run(go(True))
    assert shown[3:] == ['{text} & "x"; $(id)', 'a-{text} & "x"; $(id)']
    assert result["ok"] and result["stdout"] == str(shown[3:])
    assert not asyncio.run(go(False))[1]["ok"]


@pytest.mark.parametrize("change", [
    {"name": "run_command"}, {"name": "Bad Name"}, {"approve": False}, {"run": ["{text}"]}, {"run": []},
    {"run": "echo {text}"}, {"run": ["echo", "{other}"]}, {"params": {"text": 0}}, {"params": {"text": "x"}},
])
def test_bad_custom_tools_are_refused_and_reported(g, change):
    g.file.write_text(json.dumps([{**ECHO[0], **change}]))
    assert g.tools() == gate.TOOLS
    assert g.events[-1]["type"] == "notice"


def test_model_cannot_supply_the_command_line_itself(g):
    g.file.write_text(json.dumps(ECHO))
    r = asyncio.run(g.dispatch("s", "say", {"text": "x", "will run": '["evil"]'}))
    assert "unknown arguments" in r["error"]


# Changing the model while running

def test_provider_can_be_switched_live_by_the_laptop_only(tmp_path, monkeypatch):
    s = Settings(data_dir=tmp_path)
    state = State(s, providers.make(s))
    monkeypatch.setattr(vault, "get", lambda name: None)
    (tmp_path / "config.json").write_text('{"owner": "Asha"}')
    owner = {"Authorization": f"Bearer {state.owner_token}"}
    phone = {"Authorization": f"Bearer {state.store.add_device('p')}"}
    with TestClient(create_app(state, {"127.0.0.1"}), base_url="http://127.0.0.1") as c:
        def switch(name, who):
            return c.post("/api/model", json={"provider": name, "model": "m", "url": "127.0.0.1:9"}, headers=who).status_code
        assert switch("local", phone) == 403
        assert switch("nope", owner) == 422
        assert switch("nvidia", owner) == 409  # no key saved
        assert s.provider == "fake" and isinstance(state.agent.provider, providers.FakeProvider)
        assert switch("local", owner) == 200
        assert isinstance(state.agent.provider.routes[0].provider, providers.OpenAIProvider)
    state.store.close()
    again = config.load(tmp_path)
    assert (again.provider, again.owner) == ("local", "Asha")  # remembered, other settings kept
