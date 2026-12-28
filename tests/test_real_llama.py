"""The real llama.cpp inside Laxmana, with a small real model that it downloads itself. For GitHub's computers (builtin-model.yml).

This checks Laxmana's side, not how clever the model is. To run it on yours: uv run python packaging/llama.py, then set
LAXMANA_LLAMA=1. It downloads 0.7 GB and uses your graphics card. LAXMANA_LLAMA_MODEL=qwen3.5-4b tries one from Laxmana's own list."""

import os
import time
from pathlib import Path

import httpx
import psutil
import pytest
from fastapi.testclient import TestClient

from laxmana import agent, context, engine, models, pictures, providers, readers
from laxmana.config import Settings
from laxmana.server import Bus, State, create_app
from test_pictures import png
from test_real_ollama import Desk

pytestmark = pytest.mark.skipif(not os.environ.get("LAXMANA_LLAMA"), reason="needs llama.cpp and a download: set LAXMANA_LLAMA=1")
ID = os.environ.get("LAXMANA_LLAMA_MODEL", "small")
SMALL = models.Model("Qwen 3.5 0.8B", "For tests", 0, "unsloth/Qwen3.5-0.8B-GGUF", "6ab461498e2023f6e3c1baea90a8f0fe38ab64d0", (
    models.File("Qwen3.5-0.8B-Q4_K_M.gguf", 532_517_120, "bd258782e35f7f458f8aced1adc053e6e92e89bc735ba3be89d38a06121dc517"),
    models.File("mmproj-F16.gguf", 204_987_232, "56e4c6cfe73b0c82e3e82bc518d7591997e61d81f723fc41a586f4fa69ea2453")))


@pytest.fixture(scope="module")
def shelf(tmp_path_factory):
    kept = os.environ.get("LAXMANA_LLAMA_SHELF")  # a folder that keeps the download for the next time
    return Path(kept) if kept else tmp_path_factory.mktemp("models")


@pytest.fixture
def desk(tmp_path, shelf, monkeypatch):
    events, publish = [], Bus.publish
    monkeypatch.setattr(Bus, "publish", lambda self, e: (events.append(e), publish(self, e))[1])
    monkeypatch.setattr(models, "MODELS", {ID: SMALL if ID == "small" else models.MODELS[ID]})
    complete = providers.BuiltinProvider.complete

    async def seen(self, messages, tools, *more, **options):
        if messages[-1]["role"] == "tool":
            print("   result:", messages[-1]["content"][:200])
        reply = await complete(self, messages, tools, *more, **options)
        print("   model:", [(c.name, c.args) for c in reply.calls] or reply.text[:200])
        return reply
    monkeypatch.setattr(providers.BuiltinProvider, "complete", seen)
    (tmp_path / "files").mkdir()
    s = Settings(data_dir=tmp_path / "data", roots=[tmp_path / "files"], protected=[], owner="Asha")
    s.data_dir.mkdir()
    state = State(s, providers.make(s))
    state.shelf.folder = shelf
    with TestClient(create_app(state, {"127.0.0.1"}), base_url="http://127.0.0.1") as c:
        one = Desk(c, state, events)
        yield one
        left = state.engine.proc
        c.portal.call(state.engine.stop)
        assert left is None or left.poll() is not None
    state.store.close()


def now(desk) -> dict:
    return desk.client.get("/api/builtin").json()


def until(what, seconds):
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end, "it took too long"
        time.sleep(0.1)


def use(desk):
    """What the button does. The first time, that is a download."""
    began, steps = time.monotonic(), set()
    if not now(desk)["models"][0]["here"]:
        desk.client.post("/api/builtin/" + ID).raise_for_status()

        def here():
            n = now(desk)
            steps.add((n["getting"] or {}).get("step"))
            assert not n["problem"], n["problem"]
            return n["models"][0]["here"] and n["used"]
        until(here, 1200)
        print(f"\ndownloaded in {time.monotonic() - began:.0f} s, steps: {steps}")
        began = time.monotonic()
    else:
        desk.client.post("/api/model", json={"provider": "builtin", "model": ID}).raise_for_status()
    until(lambda: now(desk)["state"] == "ready" or pytest.fail(now(desk)["problem"]) if now(desk)["state"] != "loading" else False, 300)
    print(f"loaded in {time.monotonic() - began:.1f} s, {memory(desk)} MB, graphics card: {desk.state.graphics} MB")


def memory(desk) -> int:
    return psutil.Process(desk.state.engine.proc.pid).memory_info().rss // 1_000_000


def test_one_press_and_it_answers(desk):
    use(desk)
    began = time.monotonic()
    assert "paris" in desk.say("What is the capital of France? Answer in one short sentence.").lower()
    print(f"first answer after {time.monotonic() - began:.1f} s, {memory(desk)} MB")
    assert len([e for e in desk.events if e["type"] == "draft" and e["content"]]) > 1
    began = time.monotonic()
    desk.say("And of Italy?")
    print(f"second answer after {time.monotonic() - began:.1f} s")
    provider = desk.state.agent.provider
    assert (provider.room, desk.state.engine.task.result().sees) == (engine.ROOM - engine.ROOM // 4, True)


def test_the_next_minute_is_not_slow_again(desk, monkeypatch):
    """Without a graphics card, reading the rules and tools takes long. It must only happen once."""
    use(desk)
    desk.say("What is the capital of France? Answer in one short sentence.")
    real, took = time.strftime, []
    for minute in ("23:01", "23:02"):
        monkeypatch.setattr(agent.time, "strftime", lambda f, *a: minute if f == "%H:%M" else real(f, *a))
        began = time.monotonic()
        desk.say("And of Italy? Answer in one short sentence.")
        took.append(time.monotonic() - began)
    log = desk.state.engine.log.read_text(encoding="utf-8", errors="replace")
    print("seconds:", [round(t, 1) for t in took])
    print("\n".join(line for line in log.splitlines() if "prompt eval" in line or "checkpoint" in line)[-3000:])


def test_a_no_and_a_yes(desk):
    use(desk)
    file = desk.state.settings.roots[0] / "hello.txt"
    task = "Use write_file to create hello.txt with the text: hi"
    desk.ask_for("write_file", task)
    assert not file.exists()
    desk.ask_for("write_file", task, approve=True)  # in another chat: after a no, a small model may think it still counts
    assert file.read_text().strip() == "hi"
    for name, words in (("note", "meet Ravi at five"), ("todo", "buy rice")):  # and nothing of what Laxmana adds itself
        desk.say(f"Use write_file to create {name}.txt with the text: {words}", approve=True, chat=name)
        wrote = file.with_name(name + ".txt")
        assert not wrote.exists() or "background" not in wrote.read_text() and "time now" not in wrote.read_text()
        print(name, "->", wrote.read_text() if wrote.exists() else "not written")


def test_it_tells_what_is_in_a_picture(desk):
    use(desk)
    right = 0
    for colour, rgb in (("red", (220, 20, 20)), ("blue", (20, 40, 220)), ("green", (20, 170, 40))):
        began = time.monotonic()
        said = desk.say("What colour is this picture? Answer with one word.", picture=png(320, 240, rgb), chat=colour)
        print(f"{colour} -> {said} ({time.monotonic() - began:.1f} s), asked for: {[c['tool'] for c in desk.cards()]}")
        right += colour in said.lower()
    file = desk.state.settings.roots[0] / "colour.txt"
    desk.say("Use write_file to save the colour of this picture in colour.txt", picture=png(320, 240, (220, 20, 20)), approve=True, chat="file")
    print("colour.txt:", file.read_text() if file.exists() else "not written")
    assert right == 3


def test_a_picture_reaches_the_model(desk, monkeypatch):
    use(desk)
    sent, fit = [], context.fit
    monkeypatch.setattr(context, "fit", lambda *a: sent.append(fit(*a)) or sent[-1])
    print("red ->", desk.say("What colour is this picture? Answer with one word.", picture=png(320, 240, (220, 20, 20))))
    running = desk.state.engine.task.result()

    def tokens(messages) -> int:
        body = {"messages": [pictures.parts(m) for m in messages], "max_tokens": 1}
        r = httpx.post(running.url + "/chat/completions", json=body, timeout=600, headers={"Authorization": f"Bearer {running.key}"})
        return r.raise_for_status().json()["usage"]["prompt_tokens"]
    shown = context.tidy(sent[0])
    with_it, without_it = tokens(shown), tokens([*shown[:-1], {k: v for k, v in shown[-1].items() if k != "pictures"}])
    print("tokens:", with_it, without_it)
    assert with_it - without_it > 50


def test_a_timer_waits_as_long_as_you_said(desk):
    use(desk)
    desk.say("Remind me in 10 minutes to drink water", approve=True)
    print("asked for:", [(c["tool"], c["args"]) for c in desk.cards()])
    for r in desk.client.get("/api/reminders").json():
        print("due in", round(r["due"] - time.time()), "seconds:", r)


def test_what_is_this_project_for(desk):
    """Asked by a user, word for word. The answer then was that the model ran out of room."""
    use(desk)
    root = desk.state.settings.roots[0]
    for name, text in {"tesseract/README.md": "# Tesseract\n\nA kitchen timer for people who bake bread. It counts down each stage of the dough.\n",
                       "tesseract/src/main.py": "STAGES = {'knead': 10, 'rise': 90, 'bake': 40}  # minutes\n",
                       "holiday/list.txt": "sun cream, hat\n"}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    began = time.monotonic()
    said = str(desk.say("can you check my tesseract code base and tell me what it is for it's in document directory"))
    print(f"project ({time.monotonic() - began:.0f} s):", said)
    if os.environ.get("LAXMANA_LLAMA_MODEL"):
        assert any(word in said.lower() for word in ("bread", "dough", "bak"))


def test_why_is_it_slow(desk, monkeypatch):
    big = {(n, 0.0): (name, size * 2**30, 0.0, 0.0) for n, (name, size) in enumerate([("chrome", 1)] * 30 + [("notes", 2), ("Laxmana", 1)])}
    monkeypatch.setattr(readers, "_programs", lambda: big)
    monkeypatch.setattr(readers, "WINDOWS", True)
    use(desk)
    said = str(desk.say("Why is this computer slow?"))
    print("why:", said)
    if os.environ.get("LAXMANA_LLAMA_MODEL"):  # the smallest one is only there to be quick
        assert "chrome" in said.lower() and "memory" in said.lower()


def test_it_gives_the_memory_back_and_wakes_up(desk, monkeypatch):
    monkeypatch.setattr(engine, "IDLE", 5)
    use(desk)
    desk.say("Say OK.")
    before = memory(desk)
    until(lambda: now(desk)["state"] == "off", 60)
    assert desk.state.engine.proc is None
    print(f"{before} MB, and none of it after a while without questions")
    began = time.monotonic()
    assert desk.say("What is the capital of France? Answer in one short sentence.")
    assert "paris" in desk.events[-2].get("content", "").lower() or any("paris" in str(e).lower() for e in desk.events)
    print(f"awake and answered after {time.monotonic() - began:.1f} s")


def test_nobody_else_gets_in(desk):
    """Other programs and web pages on this computer can reach the port, so the key is all that keeps them out."""
    use(desk)
    running = desk.state.engine.task.result()
    root = running.url.removesuffix("/v1")
    with httpx.Client(base_url=root, timeout=30) as c:
        for method, path in (("POST", "/v1/chat/completions"), ("POST", "/completion"), ("POST", "/v1/messages"), ("POST", "/v1/responses"),
                             ("GET", "/props"), ("GET", "/slots"), ("GET", "/tools"), ("POST", "/tools"), ("GET", "/metrics"),
                             ("GET", "/lora-adapters"), ("POST", "/embedding"), ("POST", "/tokenize"), ("POST", "/apply-template")):
            r = c.request(method, path, json={"messages": [{"role": "user", "content": "x"}], "prompt": "x", "content": "x"} if method == "POST" else None)
            print(method, path, r.status_code)
            assert r.status_code in (401, 403, 404, 501), (path, r.text[:200])
        print("GET / ->", c.get("/").status_code)
        assert "<html" not in c.get("/").text.lower()
        r = c.options("/v1/chat/completions", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
        assert r.headers.get("access-control-allow-origin") not in ("*", "https://evil.example"), dict(r.headers)
        own = c.get("/tools", headers={"Authorization": f"Bearer {running.key}"})
        print("tools with the key:", own.status_code, own.text[:200])
        assert own.status_code != 200 or own.json() in ([], {})
    listening = {(c.laddr.ip, c.laddr.port) for c in psutil.Process(desk.state.engine.proc.pid).net_connections("inet") if c.status == "LISTEN"}
    assert {ip for ip, _ in listening} == {"127.0.0.1"} and len(listening) == 1


def test_a_file_that_is_no_model(desk, tmp_path):
    bad = tmp_path / "bad.gguf"
    bad.write_bytes(b"GGUF" + b"\0" * 5000)
    e = desk.state.engine
    e.files = lambda id: (bad, None)
    with pytest.raises(engine.NoEngine, match="could not load this model") as said:
        desk.client.portal.call(e.ready, "bad")
    print(said.value)


def test_after_it_was_killed_the_next_message_starts_it_again(desk):
    use(desk)
    desk.state.engine.proc.kill()
    desk.state.engine.proc.wait()
    assert "paris" in desk.say("What is the capital of France? Answer in one short sentence.").lower()
