"""Other apps on a Mac, with a stand-in for NOCA and for the apps.

The stand-in is written from NOCA's documentation and source, version 0.0.2. It is a real HTTPS server that checks the token file, so
starting, signing in, reading and acting are the real code. What the real one does on a real Mac is in tests/test_real_mac_apps.py."""

import asyncio
import hashlib
import io
import json
import os
import plistlib
import ssl
import stat
import tarfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from laxmana import app_control, executor, gate, noca
from laxmana.config import Settings
from laxmana.noca import ONLY
from laxmana.store import Store


class E:
    """One control of a pretend app"""
    def __init__(self, role, name="", *inside, value=None, actions=(), states=(), press=None, protected=False, says="", long=False):
        self.role, self.name, self.inside, self.value, self.actions = role, name, list(inside), value, list(actions)
        self.states, self.press, self.protected, self.says, self.long = list(states), press, protected, says, long


class W:
    def __init__(self, title, *inside, app="TextEdit", bundle="com.apple.TextEdit", pid=70, kind="window"):
        self.title, self.inside, self.app, self.bundle, self.pid, self.kind = title, list(inside), app, bundle, pid, kind
        self.root = f"root_{id(self):x}"
        self.shares = None  # another window with the same identifier


def button(name, press=None, **more):
    return E("button", name, actions=["press"], press=press, **more)


def box(name, value="", **more):
    return E("textbox", name, value=value, actions=["set_text", "focus"], **more)


def check(name, on=0, press="flip", **more):
    c = E("checkbox", name, value=on, actions=["press"], **more)
    c.press = (lambda: setattr(c, "value", int(not c.value))) if press == "flip" else press
    return c


class Mac:
    """The pretend Mac. NOCA runs in it after launchctl was told to start it."""
    def __init__(self):
        self.windows, self.allowed, self.ran, self.acted, self.asked = [], True, [], [], []
        self.server = self.env = self.limit = self.meanwhile = None
        self.looks, self.answer = {}, "dispatched"  # or unknown, not_done, lost, broken
        self.starts, self.busy, self.names = 0, 0, 0

    # What Laxmana starts

    def run(self, argv, timeout, cancel, data=None, quiet=False):
        self.ran.append(argv)
        ok = {"ok": True, "exit_code": 0, "stdout": "", "stderr": ""}
        if argv[:2] == ["launchctl", "bootstrap"]:
            assert argv[2].startswith("gui/") and not self.server
            if self.busy:
                self.busy -= 1
                return {**ok, "ok": False, "exit_code": 5, "stderr": "Bootstrap failed: 5: Input/output error"}
            self.start(plistlib.loads(Path(argv[3]).read_bytes()))
        elif argv[:2] == ["launchctl", "bootout"]:
            assert argv[2].endswith("/app.laxmana.noca")
            self.stop()
        else:
            assert argv[0] == "open"
        return ok

    def start(self, plist):
        self.env = env = plist["EnvironmentVariables"]
        assert plist["ProgramArguments"] == [str(noca.helper.program)] and plist["WorkingDirectory"] == str(noca.helper.folder)
        assert env["COMPUTER_INTERACTION_HOST"] == "127.0.0.1"
        self.server = uvicorn.Server(uvicorn.Config(self.app(), host="127.0.0.1", port=int(env["COMPUTER_INTERACTION_PORT"]), log_level="error",
                                                    ssl_certfile=env["NOCA_SERVICE_TLS_CERT_FILE"], ssl_keyfile=env["NOCA_SERVICE_TLS_KEY_FILE"],
                                                    timeout_graceful_shutdown=1))
        self.thread = threading.Thread(target=self.server.run)
        self.thread.start()
        self.starts += 1

    def stop(self):
        if self.server:
            self.server.should_exit = True
            self.thread.join(10)
            self.server = None

    # NOCA

    def scopes(self, request):
        token = request.headers.get("authorization", "")[7:]
        for line in Path(self.env["NOCA_SERVICE_AUTH_TOKEN_FILE"]).read_text().splitlines():
            stored, _, scopes = line.partition("\t")
            assert self.env["NOCA_SERVICE_CREDENTIAL_FORMAT"] == "sha256-v1" and stored.startswith("sha256:")
            if stored[7:] == hashlib.sha256(token.encode()).hexdigest():
                return scopes.split(",")
        return None

    def app(self):
        app = FastAPI()

        def good(data, code=200):
            return JSONResponse({"ok": True, "request_id": "r", "data": data, "warnings": []}, code)

        def bad(code, status, message="no"):
            return JSONResponse({"ok": False, "request_id": "r", "error": {"code": code, "message": message, "retryable": False}}, status)

        @app.middleware("http")
        async def token(request: Request, go):
            scopes = self.scopes(request)
            if scopes is None:
                return bad("invalid_bearer", 401)
            assert scopes == ["computer.observe.semantic", "computer.act.semantic"]
            self.asked.append(request.url.path)
            return await go(request)

        @app.get("/health/live")
        def live():
            return good({"status": "live"})

        @app.get("/health/ready")
        def ready():  # never ready as a whole, because it has no Screen Recording permission
            status = "ready" if self.allowed else "unavailable"
            return good({"ready": False, "components": [{"name": "semantic_worker", "status": status},
                                                         {"name": "visual_adapter", "status": "unavailable"}]}, 503)

        @app.get("/accessibility/roots")
        def roots(include_transient: bool, limit: int):
            found = [{"root_id": "root_q", "provider": "macos-quartz", "kind": "window", "title": "seen by the other way", "pid": 1}]
            if self.allowed:
                found.append({"root_id": "root_app", "provider": "macos_ax", "kind": "application", "app_name": "TextEdit", "pid": 70})
                for w in self.windows:
                    if any(w.shares is o or o.shares is w for o in self.windows if o is not w):
                        self.names += 1
                        w.root = f"root_new{self.names}"  # a new name each time, as NOCA does it
                    found.append({"root_id": w.root, "provider": "macos_ax", "kind": w.kind, "pid": w.pid, "app_name": w.app}
                                 | ({"title": w.title} if w.title is not None else {}) | ({"bundle_id": w.bundle} if w.bundle else {}))
            return good({"roots": found[:limit], "truncated": len(found) > limit})

        @app.post("/accessibility/snapshot")
        async def snapshot(request: Request):
            body = await request.json()
            assert set(body) <= {"scope", "view", "retain", "max_nodes", "max_depth", "deadline_ms", "value_limit"} and body["deadline_ms"] <= 30_000
            assert body["scope"]["type"] == "root" and body["max_nodes"] <= 5000 and body["max_depth"] <= 100 and body["value_limit"] <= 65_536
            w = next((w for w in self.windows if w.root == body["scope"]["root_id"]), None)
            if not self.allowed:
                return bad("unsupported_capability", 422)
            if not w:
                return bad("root_gone", 410)
            if self.meanwhile:
                self.meanwhile, change = None, self.meanwhile
                change()
            w = w.shares or w  # the first window with that identifier
            state, nodes, refs = f"state_{len(self.looks)}", [], {}

            def text(value, protected=False):
                return {"status": "redacted"} if protected else {"status": "not_collected"} if value is None else {
                    "status": "present", "value": value, "truncated": False}

            def walk(e, parent, depth):
                ref = f"e{len(nodes)}"
                refs[ref] = e
                nodes.append({"ref": ref, "depth": depth, "role": e.role, "name": {**text(e.name or None), "truncated": e.long},
                              "description": text(e.says or None), "value": text(e.value, e.protected), "text": text(None),
                              "states": e.states, "actions": e.actions, "protected": e.protected, **({"parent_ref": parent} if parent else {})})
                for x in e.inside:
                    walk(x, ref, depth + 1)
            walk(E("window", w.title or "", *w.inside), None, 0)
            self.looks[state] = refs
            return good({"retained": True, "state": {"header": {"state_id": state}, "view": "tree", "outline": nodes, "retained": True,
                                                      "truncation": {"truncated": bool(self.limit), "frontier_refs": [],
                                                                     **({"reason": self.limit} if self.limit else {})}}})

        @app.post("/actions")
        async def actions(request: Request):
            body = await request.json()
            assert set(body) == {"state_id", "actions", "deadline_ms"} and len(body["actions"]) == 1 and 100 <= body["deadline_ms"] <= 120_000
            assert set(body["actions"][0]) <= {"action", "target", "text"} and set(body["actions"][0]["target"]) == {"ref"}
            if body["state_id"] != f"state_{len(self.looks) - 1}":
                return bad("state_stale", 409)
            do = body["actions"][0]
            e = self.looks[body["state_id"]][do["target"]["ref"]]
            if do["action"] not in e.actions:
                return bad("unsupported_capability", 422)
            if e.protected and do["action"] == "set_text":
                return bad("protected_target", 403)
            self.acted.append((do["action"], e.name, *([do["text"]] if "text" in do else [])))
            if self.answer == "lost":
                raise SystemExit
            if self.answer == "broken":
                return bad("worker_timeout", 504)
            if self.answer == "not_done":
                facts, error = {"status": "failed", "native_call_started": False}, {"error": {"code": "target_gone", "message": "gone"}}
            else:
                facts, error = {"status": self.answer, "native_call_started": True}, {}
                if do["action"] == "set_text":
                    e.value = do["text"]
                elif do["action"] == "select":
                    e.states.append("selected")
                elif e.press:
                    e.press()
            return good({"results": [{"action": do["action"], "index": 0, "execution": facts, **error}], "stopped_after": 1})
        return app


@pytest.fixture
def mac(tmp_path, monkeypatch):
    m = Mac()
    helper = noca.Helper()
    monkeypatch.setattr(noca, "helper", helper)
    monkeypatch.setattr(noca, "_run", m.run)
    monkeypatch.setattr(app_control, "_run", m.run)
    monkeypatch.setattr(executor, "OS", "Darwin")
    monkeypatch.setattr(noca, "platform", SimpleNamespace(machine=lambda: "arm64"))
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    helper.folder.mkdir(parents=True)
    helper.program.write_bytes(b"the helper")
    monkeypatch.setattr(noca, "PROGRAM_SHA256", hashlib.sha256(b"the helper").hexdigest())
    m.log = []
    m.store = Store(tmp_path / "t.db")
    m.allow = True

    def publish(e):
        if e["type"] == "approval":
            m.log.append(e["approval"]["args"])
            if callable(m.allow):
                m.allow()
            m.gate.answer(e["approval"]["id"], e["approval"]["digest"], m.allow is not False, "test")
    m.gate = gate.Gate(Settings(data_dir=tmp_path, approval_seconds=5), m.store, publish)
    m.do = lambda tool, **args: asyncio.run(m.gate.dispatch("s", tool, args))
    m.steps = lambda window, *steps: m.do("do_steps", window=window, steps=[dict(zip(("do", "type", "name", "text"), s)) if isinstance(s, tuple)
                                                                           else s for s in steps])
    yield m
    helper.stop()
    m.stop()
    m.store.close()


def mail(m, **more):
    sent = E("text", value="nothing sent")
    m.windows = [W("New message", box("To"), box("Body", "old"), check("Urgent"), E("textbox", "Code", value="hunter2", actions=["set_text"],
                                                                                    protected=True),
                   button("Send", lambda: setattr(sent, "value", "sent")), sent, app="Mail", bundle="com.apple.mail", **more)]
    return m.windows[0]


# Reading and using

def test_from_the_list_of_windows_to_a_sent_message(mac):
    mail(mac)
    assert mac.do("list_windows") == {"ok": True, "windows": ["New message (Mail)"]}
    r = mac.do("read_window", window="new message")
    assert r["controls"].splitlines() == ['textbox "To"', 'textbox "Body" = "old"', 'checkbox "Urgent" [off]',
                                          'textbox "Code" [password box, hidden]', 'button "Send"', 'text "nothing sent"']
    r = mac.steps("new message", ("set_text", "textbox", "To", 'నమ "x"\nb'), ("turn_on", "checkbox", "Urgent"), ("click", "button", "Send"))
    assert r["ok"] and r["steps_done"] == "3 of 3", r
    assert mac.acted == [("set_text", "To", 'నమ "x"\nb'), ("press", "Urgent"), ("press", "Send")]
    assert 'textbox "To" = "నమ \\"x\\"\\nb"' in r["controls"] and "[on]" in r["controls"] and 'text "sent"' in r["controls"]
    assert mac.log[-1]["window title"] == "New message" and mac.log[-1]["program"] == "Mail"
    assert mac.log[-1]["will do"].splitlines()[1] == '2. Turn on checkbox "Urgent"'
    assert mac.starts == 1


def test_a_no_changes_nothing(mac):
    mail(mac)
    mac.allow = False
    assert not mac.steps("new message", ("click", "button", "Send"))["ok"] and mac.acted == []


def test_the_text_of_a_password_box_never_comes_out(mac):
    mail(mac)
    r = mac.steps("new message", ("set_text", "textbox", "Code", "x"))
    assert "password box" in r["error"] and mac.acted == [] and "hunter2" not in json.dumps(r)


def test_things_without_a_name(mac):
    row = E("row", "", E("cell", "", E("text", value="Shopping"), E("text", value="milk")), actions=["select"])
    mac.windows = [W("Notes", E("scroll_area", "", box("", "hello")), E("list", "", row), button("", says="Share"), button(""), button(""))]
    r = mac.do("read_window", window="notes")
    assert r["controls"].splitlines() == [f'textbox "" id="{ONLY}" = "hello"', 'row "Shopping milk"', 'cell "Shopping milk"', 'button "Share"']
    r = mac.steps("notes", {"do": "set_text", "type": "textbox", "name": "", "id": ONLY, "text": "bye"}, ("select", "row", "Shopping milk"),
                  ("click", "button", "Share"))
    assert r["ok"] and mac.acted == [("set_text", "", "bye"), ("select", ""), ("press", "")], r
    assert mac.log[-1]["will do"].startswith(f'1. Replace the text in textbox "" (id "{ONLY}") with "bye"')
    assert "not found" in mac.steps("notes", {"do": "click", "type": "button", "name": "", "id": ONLY})["error"]  # there are two


def test_a_click_is_never_a_confirm(mac):
    """In a text field, confirming sends the form."""
    mac.windows = [W("Form", E("textbox", "Name", actions=["invoke", "set_text"]), E("link", "More", actions=["show_menu"]))]
    for kind, name in (("textbox", "Name"), ("link", "More")):
        assert "can't be clicked" in mac.steps("form", ("click", kind, name))["error"]
    assert mac.acted == []


def test_switches_only_go_the_way_that_was_asked(mac):
    mac.windows = [W("Settings page", check("On", 1), check("Mixed", 2), check("Stuck", 0, press=None), button("Go"))]
    r = mac.steps("settings page", ("turn_on", "checkbox", "On"))
    assert r["ok"] and mac.acted == [] and 'checkbox "On" [on]' in r["controls"] and 'checkbox "Mixed" [partly on]' in r["controls"]
    assert "partly on" in mac.steps("settings page", ("turn_off", "checkbox", "Mixed"))["error"] and mac.acted == []
    assert "did not change" in mac.steps("settings page", ("turn_on", "checkbox", "Stuck"))["error"]
    assert "not a switch" in mac.steps("settings page", ("turn_on", "button", "Go"))["error"]
    asked = len(mac.log)
    assert "turn_on or turn_off" in mac.steps("settings page", ("click", "checkbox", "On"))["error"] and len(mac.log) == asked


def test_tabs_and_menus(mac):
    first, second = (E("radio_button", n, value=v, actions=["press"]) for n, v in (("One", 1), ("Two", 0)))
    second.press = lambda: (setattr(first, "value", 0), setattr(second, "value", 1))
    size = E("combobox", "Size", value="Small", actions=["press"])
    size.press = lambda: size.inside.append(E("menu", "", E("menu_item", "Large", actions=["press"], press=lambda: setattr(size, "value", "Large"))))
    tree = E("tree_item", "Old", states=["collapsed"], actions=["expand", "collapse"])
    mac.windows = [W("Choices", first, second, size, tree)]
    r = mac.steps("choices", ("select", "radio_button", "Two"), ("expand", "combobox", "Size"), ("click", "menu_item", "Large"),
                  ("collapse", "tree_item", "Old"))
    assert r["ok"] and [a[:2] for a in mac.acted] == [("press", "Two"), ("press", "Size"), ("press", "Large")], (r, mac.acted)
    assert 'radio_button "Two" [selected]' in r["controls"] and 'combobox "Size" = "Large"' in r["controls"]


@pytest.mark.parametrize("change, why", [
    (lambda m, w: w.inside.append(button("Send")), "2 controls match"), (lambda m, w: w.inside.clear(), "not found"),
    (lambda m, w: setattr(m, "limit", "node_limit"), "too much in it"), (lambda m, w: setattr(m, "limit", "deadline"), "too much in it"),
    (lambda m, w: setattr(w.inside[4], "long", True), "too long"), (lambda m, w: w.inside[4].states.append("disabled"), "disabled"),
    (lambda m, w: setattr(w, "title", "Other"), "window changed"), (lambda m, w: setattr(w, "pid", 71), "window changed"),
    (lambda m, w: m.windows.clear(), "window changed"), (lambda m, w: setattr(w, "bundle", "com.apple.Terminal"), "window changed"),
    (lambda m, w: setattr(m, "meanwhile", lambda: setattr(w, "title", "Other")), "window changed")])
def test_nothing_is_done_when_it_is_not_what_was_approved(mac, change, why):
    w = mail(mac)
    mac.allow = lambda: change(mac, w)
    r = mac.steps("new message", ("click", "button", "Send"))
    assert not r["ok"] and why in r["error"] and mac.acted == [], r


def test_a_field_that_was_cut_is_no_reason_to_stop(mac):
    mail(mac)
    mac.limit = "field_limit"
    assert mac.steps("new message", ("click", "button", "Send"))["ok"]


def test_steps_end_where_laxmanas_own_page_begins(mac):
    w = mail(mac)
    w.inside[4].press = lambda: setattr(w, "title", "Work \u2014 Laxmana: your answer is needed")
    r = mac.steps("new message", ("click", "button", "Send"), ("click", "button", "Send"))
    assert r["steps_done"] == "1 of 2" and "off limits" in r["error"] and "controls" not in r and len(mac.acted) == 1, r


def test_laxmanas_page_next_to_another_one_in_the_same_window(mac):
    """Some browsers show two pages side by side. The window's title is then only one of them."""
    w = W("News", E("web_area", "News", button("Next")), app="Google Chrome", bundle="com.google.Chrome")
    mac.windows = [w]
    assert mac.steps("news", ("click", "button", "Next"))["ok"]
    for page in (E("web_area", "Laxmana"), E("web_area", "", says="Laxmana: your answer is needed"), E("web_area", "", button("Allow once"))):
        w.inside[1:] = [page]
        for r in (mac.do("read_window", window="news"), mac.steps("news", ("click", "button", "Next"))):
            assert not r["ok"] and "off limits" in r["error"] and "controls" not in r, r
    assert len(mac.acted) == 1


def test_two_windows_that_macos_cannot_tell_apart(mac):
    """The helper would use the first one with that identifier, whichever was meant."""
    a, b = W("Letters", button("Delete")), W("Photos", button("Delete"))
    b.shares, mac.windows = a, [a, b]
    assert "can't tell that window" in mac.steps("photos", ("click", "button", "Delete"))["error"] and mac.log == [] and mac.acted == []
    mac.windows = [b]  # now it is named in the same way each time, but the helper still shows the other one
    r = mac.steps("photos", ("click", "button", "Delete"))
    assert "window changed" in r["error"] and mac.acted == []


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")  # "lost" ends the stand-in on purpose
@pytest.mark.parametrize("answer, why", [("unknown", "may or may not"), ("lost", "may or may not"), ("broken", "may or may not"),
                                         ("not_done", "not there any more")])
def test_a_step_is_never_tried_twice(mac, answer, why):
    mail(mac)
    mac.answer = answer
    r = mac.steps("new message", ("click", "button", "Send"), ("click", "button", "Send"))
    assert not r["ok"] and r["steps_done"] == "0 of 2" and why in r["error"] and len(mac.acted) == 1, r


def test_stop_works_between_steps(mac):
    w = mail(mac)
    w.inside[4].press = lambda: mac.gate.interrupt("s")
    r = mac.steps("new message", ("click", "button", "Send"), ("click", "button", "Send"))
    assert "stopped by user" in r["error"] and len(mac.acted) == 1, r


def test_a_window_that_a_step_opens_is_named(mac):
    w = mail(mac)
    w.inside[4].press = lambda: mac.windows.extend([W("Sure?", kind="dialog", app="Mail", bundle="com.apple.mail"),
                                                    W("Laxmana", app="Mail", bundle="com.apple.mail"), W("Elsewhere", pid=99)])
    assert mac.steps("new message", ("click", "button", "Send"))["new_windows"] == ["Sure?"]


def test_the_window_that_a_step_closes(mac):
    w = mail(mac)
    w.inside[4].press = mac.windows.clear
    r = mac.steps("new message", ("click", "button", "Send"))
    assert r["ok"] and r["window"] == "the window was closed", r


# Which apps

@pytest.mark.parametrize("app, bundle, title", [
    ("Terminal", "com.apple.Terminal", "zsh"), ("టెర్మినల్", "com.apple.Terminal", "zsh"), ("iTerm2", "com.googlecode.iterm2", "zsh"),
    ("Warp", "dev.warp.Warp-Stable", "zsh"), ("Code", "com.microsoft.VSCode", "a.py"), ("Editor", "com.todesktop.230313mzl4w4u92", "a.py"),
    ("PowerShell", "com.microsoft.powershell", "pwsh"), ("PyCharm", "com.jetbrains.pycharm.ce", "a.py"), ("Xcode", "com.apple.dt.Xcode", "a.swift"), ("Security", "com.apple.SecurityAgent", "Allow?"),
    ("System Settings", "com.apple.systempreferences", "Privacy"), ("Notification", "com.apple.UserNotificationCenter", "Allow?"),
    ("Shortcuts", "com.apple.shortcuts", "All"), ("1Password", "com.1password.1password", "Vault"), ("Claude", "com.anthropic.claudefordesktop", "Chat"),
    ("Strange", "", "No bundle id"), ("", "com.example.app", "No name"), ("Laxmana", "app.laxmana.mac", "Menu"),
    ("Safari", "com.apple.Safari", "Work \u2014 Laxmana"), ("Google Chrome", "com.google.Chrome", "Laxmana - Google Chrome \u2013 Asha")])
def test_apps_that_no_model_may_use(mac, app, bundle, title):
    mac.windows = [W(title, button("Allow"), app=app, bundle=bundle)]
    assert mac.do("list_windows")["windows"] == []
    asked = len(mac.log)
    for r in (mac.do("read_window", window=title), mac.steps(title, ("click", "button", "Allow"))):
        assert "off limits" in r["error"]
    assert len(mac.log) == asked and "/accessibility/snapshot" not in mac.asked


@pytest.mark.parametrize("bundle", ["com.apple.TextEdit", "com.apple.iWork.Pages", "com.apple.Pages", "com.apple.MobileSMS", "com.google.Chrome",
                                    "org.mozilla.firefox", "com.apple.finder", "com.tinyspeck.slackmacgap", "com.microsoft.Word", "com.microsoft.edgemac"])
def test_ordinary_apps_can_be_used(mac, bundle):
    assert not app_control.Window("r", 1, "Title", "App", bundle).off_limits


def test_what_a_mac_cannot_do_is_said_before_asking(mac):
    mail(mac)
    for r, why in ((mac.steps("new message", ("show", "button", "Send")), "only on Windows"), (mac.do("type_text", window="new message", text="x"), "not supported on macOS"),
                   (mac.do("press_key", window="new message", keys="enter"), "not supported on macOS")):
        assert not r["ok"] and why in r["error"]
    assert mac.log == [] and mac.acted == []


# The helper itself

def test_off_until_the_owner_turns_it_on(mac):
    mac.windows = [W("Notes")]
    noca.helper.turn_off()
    assert not noca.helper.folder.exists()
    for r in (mac.do("list_windows"), mac.do("read_window", window="notes"), mac.steps("notes", ("click", "button", "x"))):
        assert "turned off" in r["error"] and "Mac apps" in r["error"]
    assert mac.log == [] and mac.starts == 0 and not any("mac" in name or "noca" in name for name in mac.gate.tools())


def test_without_macos_permission_it_says_so(mac):
    mail(mac)
    mac.allowed = False
    assert noca.helper.state()["state"] == "blocked"
    for r in (mac.do("list_windows"), mac.do("read_window", window="new message")):
        assert "macOS does not let" in r["error"]
    assert mac.log == []
    mac.allowed = True  # noticed without a new start
    assert noca.helper.state()["state"] == "on" and mac.do("list_windows")["ok"] and mac.starts == 1


def test_only_laxmana_can_use_it(mac):
    mail(mac)
    mac.do("list_windows")
    helper, folder = noca.helper, noca.helper.folder
    address, token = f"https://127.0.0.1:{helper.client.base_url.port}/", helper.client.headers["authorization"][7:]
    assert all(token.encode() not in f.read_bytes() for f in folder.iterdir() if f.is_file())
    stored = (folder / "token.txt").read_text().split("\t")[0]
    trust = ssl.create_default_context(cafile=folder / "noca.crt")
    for wrong in ("none", stored, stored[7:]):
        assert httpx.get(address + "accessibility/roots?include_transient=true&limit=5", verify=trust, headers={"Authorization": f"Bearer {wrong}"}).status_code == 401
    with pytest.raises(httpx.ConnectError):  # a certificate that only this start has
        httpx.get(address + "health/live")
    helper.stop()
    assert (folder / "token.txt").read_bytes() == b""
    mac.do("list_windows")
    assert helper.client.headers["authorization"][7:] != token and mac.starts == 2


def test_the_certificate_passes_the_strict_checks_of_newer_pythons(mac):
    mac.do("list_windows")
    strict = ssl.create_default_context(cafile=noca.helper.folder / "noca.crt")
    strict.verify_flags |= ssl.VERIFY_X509_STRICT
    assert httpx.get(f"https://127.0.0.1:{noca.helper.client.base_url.port}/health/live", verify=strict).status_code == 401


@pytest.mark.skipif(os.name == "nt", reason="Windows has other file permissions")
def test_its_files_are_private(mac):
    mac.do("list_windows")
    folder = noca.helper.folder
    assert all(not stat.S_IMODE(f.stat().st_mode) & 0o077 for f in folder.iterdir() if f.name != "computer_controller")


def test_it_stops_when_nobody_needs_it_and_starts_again(mac, monkeypatch):
    monkeypatch.setattr(noca, "IDLE", 0.3)
    mac.do("list_windows")
    end = time.monotonic() + 10
    while mac.server and time.monotonic() < end:
        time.sleep(0.05)
    assert mac.server is None and noca.helper.client is None
    assert mac.do("list_windows")["ok"] and mac.starts == 2


def test_it_comes_back_after_a_crash(mac):
    mail(mac)
    mac.do("list_windows")
    mac.stop()
    assert mac.do("read_window", window="new message")["ok"] and mac.starts == 2


def test_a_start_waits_until_the_old_one_has_ended(mac):
    mac.busy = 2
    assert mac.do("list_windows")["ok"]


def test_a_damaged_helper_is_not_started(mac):
    noca.helper.program.write_bytes(b"something else")
    assert "damaged" in mac.do("list_windows")["error"] and mac.starts == 0
    assert noca.helper.state()["state"] == "error"


def test_it_ends_with_laxmana(mac):
    mac.do("list_windows")
    mac.gate.close()
    assert mac.server is None


# Getting it

def release(*files):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, data in files:
            item = tarfile.TarInfo(name)
            if data is None:
                item.type, item.linkname = tarfile.SYMTYPE, "/bin/sh"
            else:
                item.size, item.mode = len(data), 0o755
            tar.addfile(item, None if data is None else io.BytesIO(data))
    return out.getvalue()


@pytest.fixture
def github(mac, monkeypatch):
    noca.helper.turn_off()

    def serve(data, code=200, sha=None, program=b"x"):
        monkeypatch.setattr(noca, "ARCHIVE_SHA256", sha or hashlib.sha256(data).hexdigest())
        monkeypatch.setattr(noca, "PROGRAM_SHA256", hashlib.sha256(program).hexdigest())
        client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(code, content=data)))
        monkeypatch.setattr(noca.httpx, "stream", lambda method, url, **more: client.stream(method, url))
        assert mac.gate.mac_apps("on")["state"] in ("getting", "on", "off")
        while noca.helper.getting is not None:
            time.sleep(0.01)
        return noca.helper.state()
    return serve


def test_getting_the_helper_keeps_one_file_of_the_three(mac, github):
    data = release(("dist/terminal_controller", b"sh"), ("dist/computer_controller", b"yes" * 1000), ("dist/browser_controller", b"b"))
    assert github(data, program=b"yes" * 1000)["state"] == "on"
    kept = {f.name for f in noca.helper.folder.iterdir()}
    assert noca.helper.program.read_bytes() == b"yes" * 1000 and not kept & {"download", "new", "terminal_controller", "browser_controller"}
    assert [r["tool"] for r in mac.store.audit_rows()] == ["mac apps on"]


@pytest.mark.parametrize("data, more, why", [
    (release(("dist/computer_controller", b"x")), {"sha": "0" * 64}, "not the one it should be"),
    (release(("dist/computer_controller", b"x")), {"code": 404}, "code 404"),
    (release(("dist/computer_controller", b"other")), {}, "not the one it should be"),
    (release(("dist/browser_controller", b"x")), {}, "not in the file"), (release(("dist/computer_controller", None)), {}, "not in the file"),
    (b"not an archive", {}, "did not work"), (b"x" * 3000, {"large": True}, "larger")])
def test_a_wrong_download_is_thrown_away(github, monkeypatch, data, more, why):
    if more.pop("large", False):
        monkeypatch.setattr(noca, "LARGEST", 2000)
    now = github(data, **more)
    assert now["state"] == "off" and why in now["problem"] and list(noca.helper.folder.iterdir()) == []


def test_only_the_owner_can_turn_it_on(mac, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from laxmana.providers import FakeProvider
    from laxmana.server import State, create_app
    (tmp_path / "data").mkdir()
    state = State(Settings(data_dir=tmp_path / "data"), FakeProvider())
    phone = state.store.add_device("phone")
    c = TestClient(create_app(state, {"testserver"}), headers={"Origin": "http://testserver"})
    me = {"Authorization": f"Bearer {state.owner_token}"}
    for how in ({}, {"Authorization": f"Bearer {phone}"}):
        assert c.get("/api/mac", headers=how).status_code in (401, 403)
        assert c.post("/api/mac", json={"do": "off"}, headers=how).status_code in (401, 403)
    assert c.get("/api/status", headers=me).json()["mac_apps"] is True
    assert c.get("/api/mac", headers=me).json()["state"] == "on"
    assert c.post("/api/mac", json={"do": "rm"}, headers=me).status_code == 422
    assert c.post("/api/mac", json={"do": "show"}, headers=me).json()["state"] == "on"
    assert ["open", "-R", str(noca.helper.program)] in mac.ran
    assert c.post("/api/mac", json={"do": "off"}, headers=me).json()["state"] == "off" and not noca.helper.folder.exists()
    monkeypatch.setattr(executor, "OS", "Windows")
    assert c.get("/api/status", headers=me).json()["mac_apps"] is False and c.post("/api/mac", json={"do": "on"}, headers=me).status_code == 409
    state.store.close()
