"""The laptop page in a real browser, with a model that does exactly what the test says.

    uv run --group page pytest tests/test_page.py

Uses the Chrome or Edge that is already on the computer. Without one, or without --group page, these tests are skipped."""

import asyncio
import dataclasses
import os
import re
import threading
import time

import httpx
import pytest
import uvicorn

from laxmana import connect, gate, vault
from laxmana.config import Settings
from laxmana.providers import Call, Reply
from laxmana.server import NVIDIA_KEY, State, create_app
from test_connect import KEY, model_server  # noqa: F401

pytest.importorskip("playwright", reason="needs: uv run --group page pytest")
from playwright.sync_api import Error, expect, sync_playwright  # noqa: E402

expect.set_options(timeout=15_000)
EVIL = '<img src=x onerror="window.hit=1"><b>bold</b>'


class Model:
    """Each step is a text, a Reply, or an Answer that the test writes bit by bit."""
    streams = True

    def __init__(self):
        self.steps = []

    async def complete(self, messages, tools, show=None):
        step = self.steps.pop(0) if self.steps else "ok"
        if isinstance(step, Answer):
            return await step.write(show)
        return step if isinstance(step, Reply) else Reply(step)


class Answer:
    def __init__(self, text=""):
        self.text, self.done = text, False

    async def write(self, show):
        shown = ""
        while not self.done:
            if self.text != shown:
                shown = self.text
                show(shown)
            await asyncio.sleep(0.01)
        return Reply(self.text)


class Laxmana:
    def __init__(self, folder):
        self.settings = Settings(data_dir=folder, roots=[folder / "docs"], owner="Asha")
        self.model, self.port = Model(), 0

    def start(self):
        self.state = State(self.settings, self.model)
        self.server = uvicorn.Server(uvicorn.Config(create_app(self.state, {"127.0.0.1"}), host="127.0.0.1", port=self.port,
                                                    log_level="warning", timeout_graceful_shutdown=1))
        self.thread = threading.Thread(target=self.server.run)
        self.thread.start()
        while not self.server.started:
            assert self.thread.is_alive()
            time.sleep(0.01)
        self.port = self.server.servers[0].sockets[0].getsockname()[1]
        self.link = f"http://127.0.0.1:{self.port}/#{self.state.owner_token}"

    def stop(self):
        self.server.should_exit = True
        self.thread.join(20)
        self.state.store.close()

    def api(self, method, path, **body):
        r = httpx.request(method, f"http://127.0.0.1:{self.port}{path}", json=body or None,
                          headers={"Authorization": f"Bearer {self.state.owner_token}"})
        assert r.is_success, r.text
        return r.json()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        for name in ("chrome", "msedge"):
            try:
                found = p.chromium.launch(channel=name, args=["--disable-gpu", "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                                                               "--autoplay-policy=no-user-gesture-required", "--mute-audio"])
                break
            except Error:
                pass
        else:
            (pytest.fail if os.environ.get("CI") else pytest.skip)("no Chrome or Edge found")
        yield found
        found.close()


@pytest.fixture
def laxmana(tmp_path):
    one = Laxmana(tmp_path)
    one.start()
    yield one
    one.stop()


@pytest.fixture
def ran(monkeypatch):
    """Commands that were allowed. They are only written down here, never run."""
    commands = []
    monkeypatch.setitem(gate.TOOLS, "run_command", dataclasses.replace(
        gate.TOOLS["run_command"], run=lambda a, *_: commands.append(a["command"]) or {"ok": True, "exit_code": 0}))
    return commands


@pytest.fixture
def page(browser, laxmana):
    context = browser.new_context(viewport={"width": 1000, "height": 700})
    one = context.new_page()
    wrong = []
    one.on("pageerror", lambda e: wrong.append(str(e)))
    one.on("console", lambda m: wrong.append(m.text) if m.type == "error" else None)
    one.goto(laxmana.link)
    expect(one.locator("#doing")).to_have_text("Ready")
    yield one
    context.close()
    # A browser also reports an address that did not answer. That is expected when Laxmana is switched off or says no.
    assert [w for w in wrong if "Failed to load resource" not in w] == []


def test_a_long_wait_shows_that_something_goes_on(page, laxmana):
    answer = Answer()
    laxmana.model.steps = [answer]
    send(page, "hard question")
    expect(page.locator("#doing")).to_have_text("Thinking")
    page.evaluate("lastSign.set(session, Date.now() - 75_000)")
    expect(page.locator("#doing")).to_have_text(re.compile(r"Thinking for 1:1\d\. Press Esc twice to stop"))
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    expect(page.locator("#doing")).to_have_text("Ready")
    answer.done = True


def command(text):
    return Reply("", [Call("c", "run_command", {"command": text})])


def send(page, text):
    page.locator("#text").fill(text)
    page.locator("#text").press("Enter")


def settings(page, name):
    """Opens one of the lists or settings."""
    if not page.evaluate("document.getElementById('panel').open"):
        page.get_by_role("button", name="Settings").click()
    page.locator("nav").get_by_role("button", name=name, exact=True).click()


def chats(page):
    """The list of chats, which opens under the name of this one."""
    if not page.locator("#tools").is_visible():
        page.locator("#menu").click()
    return page.locator("#chat-list")


def answers(page):
    return page.locator(".msg.assistant")


def test_the_private_part_of_the_link_leaves_the_address(page):
    assert "#" not in page.url
    page.reload()
    expect(page.locator("#doing")).to_have_text("Ready")


def test_nothing_from_a_model_a_file_or_the_user_becomes_part_of_the_page(page, laxmana, ran):
    laxmana.state.store.remember(f"{EVIL} dosa")
    laxmana.model.steps = [command(EVIL), f"{EVIL} **strong** and `code`\n```html\n{EVIL}\n```\nend"]
    send(page, f"{EVIL} me")
    expect(page.locator(".approval pre")).to_have_text(EVIL)
    page.get_by_role("button", name="Allow once").click()
    expect(answers(page)).to_contain_text("end")
    expect(answers(page).locator("strong")).to_have_text("strong")
    expect(answers(page).locator("code")).to_have_text("code")
    expect(answers(page).locator("pre")).to_have_text(EVIL)
    expect(page.locator(".msg.user")).to_have_text(f"{EVIL} me")
    settings(page, "Memory")
    expect(page.locator("#panel .row span")).to_have_text(f"{EVIL} dosa")
    page.get_by_role("button", name="Close").click()
    settings(page, "Audit log")
    expect(page.locator("#panel .row").first).to_contain_text("onerror")
    assert page.locator("main img, main b, #panel img, #panel b").count() == 0 and page.evaluate("window.hit") is None


def test_an_answer_grows_and_ends_as_one_message(page, laxmana):
    a = Answer("First **wo")
    laxmana.model.steps = [a]
    send(page, "hi")
    expect(answers(page)).to_have_text("First **wo")
    expect(page.locator("#doing")).to_have_text("Answering")
    a.text = "First **word**\n```py\nx = 1"
    expect(answers(page).locator("pre")).to_have_text("x = 1")  # shown as code before the block is closed
    a.text += "\n```\nLast."
    a.done = True
    expect(page.locator("#doing")).to_have_text("Ready")
    expect(answers(page)).to_have_count(1)
    expect(answers(page)).to_contain_text("Last.")


@pytest.mark.parametrize("how", ["button", "Esc twice"])
def test_stop_keeps_what_was_written(page, laxmana, how):
    laxmana.model.steps = [Answer("Half an ans")]
    send(page, "hi")
    expect(answers(page)).to_have_text("Half an ans")
    if how == "button":
        page.get_by_role("button", name="Stop").click()
    else:
        page.keyboard.press("Escape")
        page.keyboard.press("Escape")
    expect(answers(page).locator("p")).to_have_text(["Half an ans", "[stopped]"])
    expect(page.locator("#doing")).to_have_text("Ready")


def test_a_new_message_replaces_the_answer_being_written(page, laxmana):
    laxmana.model.steps = [Answer("A long story"), "Short."]
    send(page, "tell me")
    expect(answers(page)).to_have_text("A long story")
    send(page, "no, shorter")
    expect(answers(page)).to_have_text("Short.")
    expect(page.locator(".msg.user")).to_have_count(2)


def test_nobody_is_pulled_away_from_what_they_read(page, laxmana):
    a = Answer("\n".join(f"line {i}" for i in range(150)))
    laxmana.model.steps = [a]
    chat = page.locator("#chat")
    left = "c => Math.round(c.scrollHeight - c.scrollTop - c.clientHeight)"
    send(page, "hi")
    expect(answers(page)).to_contain_text("line 149")
    assert chat.evaluate(left) <= 1  # it follows
    chat.evaluate("c => { c.scrollTop -= 200 }")
    before = chat.evaluate("c => c.scrollTop")
    a.text += "\nmore\nand more"
    expect(answers(page)).to_contain_text("and more")
    assert chat.evaluate("c => c.scrollTop") == before
    chat.evaluate("c => { c.scrollTop = c.scrollHeight }")
    a.text += "\nthe end\nreally"
    a.done = True
    expect(page.locator("#doing")).to_have_text("Ready")
    assert chat.evaluate(left) <= 1


def test_older_messages_come_without_moving_what_you_read(page, laxmana):
    for i in range(250):
        laxmana.state.store.add_message("main", "user", f"number {i}")
    page.reload()
    expect(page.locator(".msg")).to_have_count(100)
    place = "m => Math.round(m.getBoundingClientRect().top)"
    for shown, first in ((200, 150), (250, 50)):
        button, top = page.get_by_role("button", name="Show older messages"), page.get_by_text(f"number {first}", exact=True)
        button.scroll_into_view_if_needed()
        before = top.evaluate(place)
        button.click()
        expect(page.locator(".msg")).to_have_count(shown)
        assert abs(top.evaluate(place) - before) <= 1
    expect(page.locator(".msg").first).to_have_text("number 0")
    expect(page.get_by_role("button", name="Show older messages")).to_have_count(0)
    chats(page).locator(".now .open").click()  # the same chat again, from its newest message
    send(page, "hi")
    expect(answers(page)).to_have_text("ok")


def test_nothing_is_lost_that_comes_while_a_chat_loads(page, laxmana, ran):
    laxmana.model.steps = [command("echo one"), "Done."]

    def slow(route):
        old = route.fetch()
        laxmana.api("POST", "/api/chat", session_id="main", text="in between")
        while not laxmana.api("GET", "/api/approvals"):
            time.sleep(0.02)
        time.sleep(0.3)  # the news reaches the page before the old list does
        route.fulfill(response=old)
    page.route("**/api/sessions/main/messages", slow, times=1)
    chats(page).locator(".now .open").click()
    expect(page.locator(".msg.user")).to_have_text("in between")
    expect(page.locator(".approval pre")).to_have_text("echo one")
    page.get_by_role("button", name="Deny").click()
    expect(answers(page)).to_have_text("Done.")


def test_a_request_shows_everything_and_a_no_is_a_no(page, laxmana, ran):
    laxmana.model.steps = [command("echo safe\u202e.txt\n\nformat C:"), "You said no."]
    send(page, "do it")
    expect(page.locator("#doing")).to_have_text("Waiting for your answer")
    expect(page.locator(".approval h2")).to_have_text("Let Laxmana run a command?")
    assert page.locator(".approval pre").inner_text() == "echo safe<U+202E>.txt\n\nformat C:"
    expect(page.locator(".approval .left")).to_contain_text("left, then it counts as no")
    page.get_by_role("button", name="Deny").click()
    expect(answers(page)).to_have_text("You said no.")
    expect(page.locator(".approval")).to_have_count(0)
    assert ran == []


def test_a_double_click_allows_one_action_once(page, laxmana, ran):
    laxmana.model.steps = [command("echo one"), command("echo two"), "Done."]
    send(page, "do it")
    page.get_by_role("button", name="Allow once").dblclick()
    expect(page.locator(".approval pre")).to_have_text("echo two")  # a new question, which the second click did not answer
    assert ran == ["echo one"]
    page.get_by_role("button", name="Deny").click()
    expect(answers(page)).to_have_text("Done.")
    assert ran == ["echo one"]


def test_a_long_request_says_that_there_is_more(page, laxmana, ran):
    laxmana.model.steps = [command("\n".join(f"echo {n}" for n in range(60)) + "\nformat C:"), command("echo short"), "ok"]
    send(page, "do it")
    more = page.get_by_role("button", name="More below")
    expect(more).to_be_visible()
    more.evaluate("async (b) => { for (let i = 0; i < 20 && !b.hidden; i++) { b.click(); await new Promise((r) => setTimeout(r, 50)); } }")
    expect(more).to_be_hidden()
    box = page.locator(".approval pre")
    assert box.evaluate("b => b.scrollTop + b.clientHeight >= b.scrollHeight - 4"), "it goes away only at the end"
    page.get_by_role("button", name="Deny").click()
    expect(box).to_have_text("echo short")
    expect(more).to_be_hidden()
    page.get_by_role("button", name="Deny").click()


def test_a_click_meant_for_something_else_allows_nothing(page, laxmana, ran):
    page.evaluate("""() => new MutationObserver(() => document.querySelector(".approval .main")?.click())
        .observe(document.querySelector("#approvals"), { childList: true })""")  # clicks the moment the card appears
    laxmana.model.steps = [command("echo one"), "ok"]
    send(page, "do it")
    expect(page.locator(".approval pre")).to_have_text("echo one")
    expect(page.get_by_role("button", name="Allow once")).to_be_enabled()
    assert ran == [] and laxmana.api("GET", "/api/approvals")
    page.get_by_role("button", name="Deny").click()


def test_a_request_survives_a_reload_and_closes_when_answered_elsewhere(page, laxmana, ran):
    laxmana.model.steps = [command("echo one"), "Done."]
    send(page, "do it")
    expect(page.locator(".approval pre")).to_have_text("echo one")
    page.reload()
    expect(page.locator(".approval pre")).to_have_text("echo one")
    waiting = laxmana.api("GET", "/api/approvals")[0]
    laxmana.api("POST", f"/api/approvals/{waiting['id']}", digest=waiting["digest"], approve=True)
    expect(page.locator(".approval")).to_have_count(0)
    expect(answers(page)).to_have_text("Done.")
    assert ran == ["echo one"]


def test_a_request_from_another_chat_says_so(page, laxmana, ran):
    laxmana.model.steps = [command("echo one"), "Done over there."]
    laxmana.api("POST", "/api/chat", session_id="b", text="from the other chat")
    expect(page.locator(".approval")).to_contain_text("Asked in another chat: from the other chat")
    expect(page.locator(".msg")).to_have_count(0)
    page.get_by_role("button", name="Deny").click()
    expect(page.locator("#doing")).to_have_text("Ready")
    expect(page.locator(".msg")).to_have_count(0)


def test_a_low_laptop_screen_shows_everything(page):
    page.set_viewport_size({"width": 1366, "height": 625})  # what a browser leaves of 1366 x 768
    for part in ("#hello h2", "#hello button", "#text", "#connect", "#doing", "#figures"):
        expect(page.locator(part)).to_be_in_viewport(ratio=1)
    settings(page, "About")
    for part in ("#show-models", "#show-about", "#close"):
        expect(page.locator(part)).to_be_in_viewport(ratio=1)


@pytest.mark.parametrize("size", [(1080, 700), (1280, 800), (1366, 625), (1920, 1080)])
def test_a_request_moves_nothing_you_are_reading(page, laxmana, ran, size):
    page.set_viewport_size(dict(zip(("width", "height"), size)))
    send(page, "hi")
    expect(answers(page)).to_have_text("ok")
    laxmana.model.steps = [command("echo " + "x" * 3000), "ok"]
    send(page, "do it")
    place = "s => { const r = document.querySelector(s).getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom].map(Math.round) }"
    expect(page.get_by_role("button", name="Allow once")).to_be_in_viewport(ratio=1)
    during = page.evaluate(place, ".msg.assistant"), page.evaluate(place, "#form")
    card = page.evaluate(place, ".approval")
    assert card[0] >= during[1][2] and card[2] <= size[0] and card[3] <= size[1], "beside the text, and whole"
    page.get_by_role("button", name="Deny").click()
    expect(page.locator(".approval")).to_have_count(0)
    assert page.evaluate(place, "#form") == during[1]


def test_the_ribbon_is_never_behind_text(page, laxmana):
    """Text on top of the ribbon would be hard to read. Measured with the shape itself, not with the box around it."""
    page.emulate_media(reduced_motion="reduce")
    under = """() => [...document.querySelectorAll("#hello h2, #hello p, .ideas button, .msg, #form, #here, #figures b, #figures span")].filter((e) => {
        const range = document.createRange(), shape = document.getElementById("knot").getScreenCTM().inverse();
        range.selectNodeContents(e);
        const boxes = e.id === "form" ? [e.getBoundingClientRect()] : [...range.getClientRects()];
        const visible = document.getElementById("ribbon").checkVisibility({ opacityProperty: true });
        return visible && boxes.some((r) => { for (let x = r.left; x <= r.right; x += 6) for (let y = r.top; y <= r.bottom; y += 6) {
            const p = new DOMPoint(x, y).matrixTransform(shape);
            if ([...document.querySelectorAll("#knot path")].some((s) => s.isPointInFill(p))) return true;
        } return false; });
    }).map((e) => e.id || e.className || e.textContent)"""
    for step in ("home", "chat"):
        for width, height in ((420, 800), (640, 900), (860, 700), (1000, 700), (1080, 700), (1280, 800), (1366, 625), (1920, 1080), (2560, 1300)):
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(60)
            assert page.evaluate(under) == [], (step, width, height)
        if step == "home":
            send(page, "a long question " * 20)
            expect(answers(page)).to_have_text("ok")
            laxmana.model.steps = ["word " * 200]
            send(page, "hi")
            expect(answers(page).last).to_contain_text("word word")
            page.wait_for_timeout(900)


def test_a_request_is_not_hidden_by_an_open_window(page, laxmana, ran):
    """Nothing behind an open window can be pressed, and without an answer a request counts as no."""
    settings(page, "Instructions")
    page.locator("#panel textarea").fill("Half a sentence")
    notice = page.locator("dialog[open] .asks:visible")
    expect(notice).to_have_count(0)
    laxmana.model.steps = [command("echo one"), "ok"]
    page.evaluate("""() => fetch("/api/chat", { method: "POST", headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: "main", text: "do it" }) })""")
    notice.click()
    expect(page.locator("#panel")).to_be_hidden()
    expect(page.locator(".approval")).to_be_focused()
    page.get_by_role("button", name="Allow once").click()
    expect(page.locator(".approval")).to_have_count(0)
    expect(answers(page)).to_have_text("ok")  # the card goes before the command runs
    assert ran == ["echo one"]
    page.get_by_role("button", name="Settings").click()
    expect(page.locator("#panel textarea")).to_have_value("Half a sentence")
    page.get_by_role("button", name="Close").click()
    laxmana.model.steps = [command("echo two"), "ok"]
    page.keyboard.press("ControlOrMeta+k")
    page.evaluate("""() => fetch("/api/chat", { method: "POST", headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: "main", text: "do it" }) })""")
    notice.click()
    page.get_by_role("button", name="Deny").click()
    expect(answers(page)).to_have_text(["ok", "ok"])
    assert ran == ["echo one"]


def test_the_three_numbers(page, laxmana):
    expect(page.locator("#figures b").first).to_have_text(re.compile(r"^\d+ %$"))
    laxmana.state.store.add_reminder(time.time() + 60, EVIL)
    page.reload()
    expect(page.locator("#figures span").last).to_have_text(EVIL)
    assert page.evaluate("window.hit") is None


def test_new_chat_and_delete(page, laxmana):
    send(page, "first chat")
    expect(answers(page)).to_have_text("ok")
    page.get_by_role("button", name="New chat").click()
    expect(page.locator("#hello")).to_be_visible()
    send(page, "second chat")
    expect(page.locator(".msg.user")).to_have_text("second chat")
    expect(page.locator("#here")).to_have_text("second chat")
    expect(chats(page).locator(".open")).to_have_text(["Main, also on the phone", "second chat"])
    expect(page.locator("#chat-list [aria-current=true]")).to_have_text("second chat")
    page.on("dialog", lambda d: pytest.fail("the browser's own dialog: " + d.message))
    sure = page.get_by_role("dialog", name='Delete the messages in "second chat"?')
    for no in (lambda: page.keyboard.press("Enter"), lambda: page.keyboard.press("Escape"), lambda: page.mouse.click(5, 5)):
        page.get_by_role("button", name="Delete chat").click()
        expect(sure).to_contain_text("This can't be undone")
        expect(sure.get_by_role("button", name="Cancel")).to_be_focused()
        no()
        expect(sure).to_be_hidden()
        expect(page.locator(".msg.user")).to_have_text("second chat")
        chats(page)
    page.get_by_role("button", name="Delete chat").click()
    sure.get_by_role("button", name="Delete").click()
    expect(page.locator(".msg.user")).to_have_text("first chat")
    expect(page.locator("#chat-list .open")).to_have_count(1)


def test_an_old_tab_asks_for_the_new_link(page, laxmana):
    laxmana.stop()
    expect(page.locator("#doing")).to_have_text("Not connected")
    laxmana.start()
    expect(page.locator("#hello h2")).to_have_text("Open the new link")
    expect(page.locator("#text")).to_be_disabled()


@pytest.mark.parametrize("width", [320, 390, 768])
def test_a_small_window_shows_everything(page, laxmana, ran, width):
    page.set_viewport_size({"width": width, "height": 640})
    page.evaluate("document.body.style.fontFamily = 'Verdana, DejaVu Sans, sans-serif'")  # wide letters, as other systems may have
    laxmana.model.steps = [command("echo " + "x" * 300)]
    send(page, "do it")
    for name in ("Deny", "Allow once"):
        expect(page.get_by_role("button", name=name)).to_be_in_viewport()
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    page.get_by_role("button", name="Deny").click()
    settings(page, "Memory")
    expect(page.locator("#panel")).to_contain_text(re.compile("Nothing saved yet"))
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    page.get_by_role("button", name="Close").click()
    expect(chats(page).locator(".open")).to_be_in_viewport()


@pytest.fixture
def passwords(monkeypatch):
    """Stands in for the system's password store. The real one is never touched."""
    saved = {}
    monkeypatch.delenv(NVIDIA_KEY, raising=False)
    monkeypatch.setattr(vault.keyring, "get_password", lambda service, name: saved.get(name))
    monkeypatch.setattr(vault.keyring, "set_password", lambda service, name, value: saved.update({name: value}))
    monkeypatch.setattr(vault.keyring, "delete_password", lambda service, name: saved.pop(name, None))
    return saved


def test_a_model_on_this_computer_is_found_and_used(page, laxmana, passwords, model_server, monkeypatch):  # noqa: F811
    ollama = model_server(["llama4:8b", "qwen3:8b"])
    monkeypatch.setattr(connect, "LOCAL", {"Ollama": ollama.server_port})
    laxmana.settings.nvidia_url = "http://127.0.0.1:9/v1"  # nothing answers there, which must not get in the way
    page.locator("#connect").click()
    here = page.locator("#panel section", has_text="From Ollama or LM Studio")
    here.get_by_label("Model", exact=True).select_option("qwen3:8b")
    here.get_by_role("button", name="Use this model").click()
    expect(page.locator("#panel")).to_be_hidden()
    expect(page.locator("#model")).to_have_text("This computer: qwen3:8b")
    send(page, "hi")
    expect(answers(page)).to_have_text("hello from qwen3:8b")


def test_a_key_is_checked_saved_and_never_shown(page, laxmana, passwords, model_server, monkeypatch):  # noqa: F811
    nvidia = model_server([Settings.model, "other/model"], key=KEY)
    monkeypatch.setattr(connect, "LOCAL", {})
    laxmana.settings.nvidia_url = f"http://127.0.0.1:{nvidia.server_port}/v1"
    addresses = []
    page.on("request", lambda r: addresses.append(r.url))
    page.locator("#connect").click()
    cloud = page.locator("#panel section", has_text="In the cloud")
    field = cloud.get_by_label("NVIDIA key")
    assert field.get_attribute("type") == "password"
    for wrong in ("hello", KEY + "x"):
        field.fill(wrong)
        cloud.get_by_role("button", name="Check and save key").click()
        expect(cloud.get_by_role("alert")).to_be_visible()
        expect(cloud.get_by_role("button", name="Check and save key")).to_be_enabled()
        assert passwords == {}
    field.fill(KEY)
    field.press("Enter")
    expect(cloud).to_contain_text("Key ending in " + KEY[-4:])
    assert passwords == {NVIDIA_KEY: KEY}
    cloud.get_by_role("button", name="Use this model").click()
    expect(page.locator("#model")).to_have_text("NVIDIA: " + Settings.model.split("/")[-1])
    stored = page.evaluate("""JSON.stringify([sessionStorage, localStorage, document.cookie,
                              [...document.querySelectorAll('input')].map(i => i.value)])""")
    assert not [place for place in (page.content(), stored, *addresses) if KEY in place]
    page.locator("#connect").click()
    cloud.get_by_role("button", name="Remove key").click()
    expect(cloud.get_by_role("button", name="Remove key")).to_have_count(0)
    expect(page.locator("#model")).to_contain_text("est mode")
    assert passwords == {}


def test_backups_can_be_added_moved_and_removed(page, laxmana, passwords, model_server, monkeypatch):  # noqa: F811
    ollama = model_server(["one:8b", "two:8b", "three:8b"])
    monkeypatch.setattr(connect, "LOCAL", {"Ollama": ollama.server_port})
    laxmana.settings.nvidia_url = "http://127.0.0.1:9/v1"
    page.locator("#connect").click()
    here, order = (page.locator("#panel section", has_text=t) for t in ("From Ollama or LM Studio", "Who answers"))
    here.get_by_label("Model", exact=True).select_option("one:8b")
    here.get_by_role("button", name="Use this model").click()
    page.locator("#connect").click()
    for name in ("two:8b", "three:8b"):
        here.get_by_label("Model", exact=True).select_option(name)
        here.get_by_role("button", name="Add as backup").click()
        expect(order).to_contain_text(name)
    names = order.locator(".row > span:first-child")
    expect(names).to_have_text(["1.  This computer: one:8b", "2.  This computer: two:8b", "3.  This computer: three:8b"])
    order.get_by_role("button", name="Move up: This computer: three:8b").click()
    expect(names).to_have_text(["1.  This computer: one:8b", "2.  This computer: three:8b", "3.  This computer: two:8b"])
    order.get_by_role("button", name="Remove backup: This computer: three:8b").click()
    expect(names).to_have_text(["1.  This computer: one:8b", "2.  This computer: two:8b"])
    assert [b["model"] for b in laxmana.settings.backups] == ["two:8b"]


def test_the_side_windows_do_what_they_say(page, laxmana):
    laxmana.state.store.remember("likes dosa")
    settings(page, "Memory")
    page.get_by_role("button", name="Forget").click()
    expect(page.locator("#panel")).to_contain_text("Nothing saved yet.")
    page.get_by_role("button", name="Close").click()
    settings(page, "Instructions")
    page.locator("#panel textarea").fill("Answer in Telugu")
    page.get_by_role("button", name="Save").click()
    expect(page.locator("#panel")).to_be_hidden()
    assert laxmana.api("GET", "/api/instructions") == {"text": "Answer in Telugu"}


def test_a_phone_is_paired_and_removed(page, laxmana):
    """The door itself is tested in test_phones.py. Here it only pretends to open."""
    class Door:
        fixed = ""

        async def open(self, address):
            laxmana.state.lan = {"url": f"https://{address}:47801", "fingerprint": "f" * 64}

        async def close(self):
            laxmana.state.lan = None
    settings(page, "Phone")
    panel = page.locator("#panel")
    expect(panel).to_contain_text("None yet.")
    page.get_by_role("button", name="Turn on phone access").click()
    expect(panel.locator(".problem")).to_have_text("phone access is not possible here")
    laxmana.state.phones = Door()
    page.get_by_role("button", name="Turn on phone access").click()
    expect(panel.get_by_alt_text("Pairing QR code")).to_be_visible()  # at once, because no phone is paired yet
    expect(page.locator("#status")).to_have_text("Connected, phone access on")
    laxmana.api("POST", "/api/pair", code=laxmana.state.pair_code, name=EVIL)
    expect(panel.locator(".row span")).to_have_text(EVIL)
    expect(panel.get_by_alt_text("Pairing QR code")).to_have_count(0)
    panel.get_by_role("button", name="Remove").click()
    expect(panel).to_contain_text("None yet.")
    panel.get_by_role("button", name="Turn off phone access").click()
    expect(panel.get_by_role("button", name="Turn on phone access")).to_be_visible()
    expect(page.locator("#status")).to_have_text("Connected")
