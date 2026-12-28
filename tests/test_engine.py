"""The model server inside Laxmana, with a stand-in for llama.cpp (fake_llama.py) and one for huggingface.co. test_real_llama.py uses
the real ones."""

import asyncio
import contextlib
import hashlib
import json
import struct
import subprocess
import sys
import time
from pathlib import Path

import httpx
import psutil
import pytest
from fastapi.testclient import TestClient

from laxmana import context, engine, gguf, models, providers
from laxmana.config import Settings
from laxmana.engine import Engine, NoEngine
from laxmana.pictures import Picture
from laxmana.providers import BuiltinProvider, Reply
from laxmana.router import Route, Router
from laxmana.server import State, create_app

# Not sys.executable: on Windows, the Python of a virtual environment only starts another one, and that one would have the port.
FAKE = [getattr(sys, "_base_executable", sys.executable), str(Path(__file__).with_name("fake_llama.py"))]


@pytest.fixture
def run(tmp_path):
    """run(work) gives work an engine and a way to make model files, and checks that nothing is left running."""
    pids = []

    def make(name, **how):
        path = tmp_path / f"{name}.gguf"
        path.write_bytes(b"GGUF" + json.dumps(how).encode())
        return path

    def files(id):
        if not (tmp_path / f"{id}.gguf").exists():
            raise NoEngine("gone")
        return tmp_path / f"{id}.gguf", None

    def go(work, **more):
        events = []

        async def whole():
            e = Engine(tmp_path, files, events.append, command=more.pop("command", FAKE), **more)
            try:
                return await work(e, make)
            finally:
                await e.stop()
        try:
            return asyncio.run(whole())
        finally:
            pids.extend(seen(p.stem)["pid"] for p in tmp_path.glob("*.seen"))

    def seen(name):
        return json.loads((tmp_path / f"{name}.seen").read_text(encoding="utf-8"))
    go.seen = seen
    yield go
    left = [p for p in pids if psutil.pid_exists(p) and "fake_llama" in " ".join(psutil.Process(p).cmdline())]
    assert not left


def test_how_it_is_started(run, monkeypatch):
    """The user may have llama.cpp too, with settings that open it to the network or give it tools."""
    for name, value in {"LLAMA_ARG_TOOLS": "all", "LLAMA_ARG_HOST": "0.0.0.0", "LLAMA_API_KEY": "old", "HF_TOKEN": "x", "NVIDIA_NIM_KEY_1": "y"}.items():
        monkeypatch.setenv(name, value)
    private = ["owner"]

    async def work(e, make):
        make("m", load=0.3, room=16384, sees=True)
        return await e.ready("m")
    now = run(work, private=private)
    start = run.seen("m")
    args, env = start["argv"], start["env"]
    assert (now.room, now.sees) == (16384, True) and now.url.startswith("http://127.0.0.1:")
    for name, value in {"--host": "127.0.0.1", "--cors-origins": "localhost", "--parallel": "1", "--cache-ram": "512", "--ctx-size": "16384",
                        "--reasoning": "off"}.items():
        assert args[args.index(name) + 1] == value
    assert {"--offline", "--no-ui", "--no-slots", "--no-mmproj"} <= set(args)
    assert not {"--tools", "--agent", "--props", "--api-key"} & set(args) and now.key not in " ".join(args)
    assert env["LLAMA_API_KEY"] == now.key and len(now.key) > 30
    assert not {"LLAMA_ARG_TOOLS", "LLAMA_ARG_HOST", "HF_TOKEN", "NVIDIA_NIM_KEY_1"} & set(env)
    assert private == ["owner", now.key]  # so no tool can show it to a model


def text(value):
    return struct.pack("<Q", len(value.encode())) + value.encode()


def head(words=("hello", "<|user|>", "<|observation|>", "bye"), template="{{ '<|observation|>' }}", more=(), pairs=None):
    """The start of a model file, with a few settings of each kind."""
    settings = [text("general.name") + struct.pack("<I", 8) + text("A model"),
                text("general.sampling.temp") + struct.pack("<If", 6, 0.8),
                text("tokenizer.ggml.token_type") + struct.pack("<IIQ", 9, 5, 4) + struct.pack("<4i", 1, 3, 3, 1),
                text("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, len(words)) + b"".join(text(w) for w in words),
                text("tokenizer.ggml.merges") + struct.pack("<IIQ", 9, 8, 2) + text("h e") + text("<|observation|>"),
                text("tokenizer.ggml.eot_token_id") + struct.pack("<II", 4, 1),
                *(text(name) + struct.pack("<II", 4, value) for name, value in more),
                text("tokenizer.chat_template") + struct.pack("<I", 8) + text(template)]
    return b"GGUF" + struct.pack("<IQQ", 3, 0, len(settings) if pairs is None else pairs) + b"".join(settings)


@pytest.mark.parametrize("start, sign", [
    (head(), 2),
    (head(more=[("tokenizer.ggml.eom_token_id", 2)]), None),  # the file says it itself
    (head(words=("hello", "<|im_end|>")), None),  # another family of models, such as Qwen
    (head(template="{{ messages }}"), None),
    (head()[:-40], None), (head()[:60], None), (b"GGUF", None), (b"", None), (b"GGUF" + b"\xff" * 5000, None),  # broken files
    (head(pairs=2**63), None), (head(pairs=1000), None),
    (b"GGUF" + struct.pack("<IQQ", 3, 0, 1) + text("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, 2**40), None),
    (b"GGUF" + struct.pack("<IQQ", 3, 0, 1) + text("x") + struct.pack("<IIQ", 9, 9, 3), None),  # a list of lists, which nobody uses
])
def test_the_stop_sign_that_a_file_forgot(tmp_path, start, sign):
    """Without it, a GLM model went on after its call for a tool, and invented the processor and the battery of the user's laptop."""
    (tmp_path / "m.gguf").write_bytes(start)
    began = time.monotonic()
    assert gguf.forgotten_sign(tmp_path / "m.gguf") == sign
    assert time.monotonic() - began < 1
    assert gguf.forgotten_sign(tmp_path / "none.gguf") is None


def test_llama_cpp_is_told_about_the_stop_sign(run, monkeypatch):
    signs = {"glm": 151338, "other": None}
    monkeypatch.setattr(gguf, "forgotten_sign", lambda path: signs[path.stem])

    async def work(e, make):
        for name in signs:
            make(name)
            await e.ready(name)
    run(work)
    args = run.seen("glm")["argv"]
    assert args[args.index("--override-kv") + 1] == "tokenizer.ggml.eom_token_id=int:151338"
    assert "--override-kv" not in run.seen("other")["argv"]


def test_the_key_is_new_each_time_and_the_old_one_is_forgotten(run):
    private = []

    async def work(e, make):
        make("m")
        first = await e.ready("m")
        assert await e.ready("m") is first
        await e.stop()
        second = await e.ready("m")
        assert first.key != second.key and private == [second.key]
        async with httpx.AsyncClient(trust_env=False) as c:
            assert (await c.get(second.url.removesuffix("/v1") + "/props")).status_code == 401
    run(work, private=private)


class Cloud:
    """A backup in the user's list."""
    room, url = 100_000, "https://cloud"

    def __init__(self):
        self.asked = 0

    async def complete(self, messages, tools, show=None):
        self.asked += 1
        return Reply("from the cloud")


def router(e, cloud, model="m"):
    return Router([Route("This computer: m", "builtin", model, BuiltinProvider(e, model, model)), Route("Cloud: big", "groq", "big", cloud, "K")])


HELLO = [{"role": "user", "content": "hello"}]


def test_while_a_model_loads_the_chat_does_not_go_to_the_cloud(run):
    async def work(e, make):
        make("m", load=1.5)
        cloud = Cloud()
        assert (await router(e, cloud).complete(HELLO, [])).text == "hello from llama"
        assert cloud.asked == 0 and e.state == "ready"
    run(work)


def test_a_model_that_can_not_be_loaded_lets_the_next_one_in_the_list_answer(run):
    async def work(e, make):
        make("m", fail="ggml_vulkan: Device memory allocation failed: vk::Device::allocateMemory: ErrorOutOfDeviceMemory")
        cloud = Cloud()
        assert (await router(e, cloud).complete(HELLO, [])).text == "from the cloud"
        assert "not enough free memory" in e.problem
    run(work)


@pytest.mark.parametrize("said, words", [("error: unknown model architecture: 'qwen9'", "newer llama.cpp"), ("std::bad_alloc", "not enough free memory"),
                                         ("invalid magic characters", "could not load this model")])
def test_why_it_does_not_load(run, said, words):
    async def work(e, make):
        make("m", fail=said)
        with pytest.raises(NoEngine, match=words):
            await e.ready("m")
        assert e.state == "off" and words in e.problem
    run(work)


def test_after_a_crash_the_next_message_starts_it_again(run, monkeypatch):
    monkeypatch.setattr(providers.OpenAIProvider, "retry_wait", 0)

    async def work(e, make):
        make("m", ends_after=1)
        p = BuiltinProvider(e, "m", "Small One")
        await p.prepare()
        assert (await p.complete(HELLO, [])).text == "hello from llama"
        with pytest.raises(RuntimeError, match="Small One stopped in the middle"):
            await p.complete(HELLO, [])
        await asyncio.to_thread(e.proc.wait, 10)
        await p.prepare()
        assert (await p.complete(HELLO, [])).text == "hello from llama"
    run(work)


def test_another_model_takes_the_place_of_the_first(run):
    async def work(e, make):
        make("a"), make("b")
        await e.ready("a")
        first = e.proc
        await e.ready("b")
        assert first.poll() is not None and e.proc.poll() is None
    run(work)


def test_choosing_another_one_while_the_first_still_loads(run):
    async def work(e, make):
        make("slow", load=60), make("b")
        waiting = asyncio.create_task(e.ready("slow"))
        while not (e.proc and e.proc.poll() is None):
            await asyncio.sleep(0.02)
        first = e.proc
        await e.ready("b")
        with pytest.raises(NoEngine, match="Another model"):
            await waiting
        assert first.poll() is not None
    run(work)


def test_stop_in_the_chat_does_not_stop_the_loading(run):
    async def work(e, make):
        make("m", load=0.8)
        waiting = asyncio.create_task(e.ready("m"))
        await asyncio.sleep(0.3)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert e.state == "loading"
        await e.ready("m")
    run(work)


def test_after_a_while_without_questions_all_memory_is_free_again(run, monkeypatch):
    monkeypatch.setattr(engine, "IDLE", 0.4)

    async def work(e, make):
        make("m")
        p = BuiltinProvider(e, "m", "Small One")
        await p.prepare()
        first = e.proc
        with e.working():  # a long answer is not "nobody asked"
            await asyncio.sleep(1)
            assert first.poll() is None and e.state == "ready"
        await asyncio.to_thread(first.wait, 10)
        while e.state != "off":
            await asyncio.sleep(0.05)
        assert not e.problem
        await p.prepare()  # the next question loads it again
        assert (await p.complete(HELLO, [])).text == "hello from llama" and e.proc is not first
    run(work)


def test_a_small_model_looks_at_pictures_before_it_gets_tools():
    """With tools, Qwen 3.5 2B tried to open the picture as a file, 11 times of 12."""
    asked = []

    def answer(request):
        asked.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "A red wall." if "tools" not in asked[-1] else "Red."}}]})

    class Here:
        working = staticmethod(contextlib.nullcontext)

        async def ready(self, id):
            return engine.Running("http://127.0.0.1:9/v1", "k", 16_384, True)

    async def work():
        p = BuiltinProvider(Here(), "m", "Small One", small, transport=httpx.MockTransport(answer))
        await p.prepare()
        said = [await p.complete(chat, tools), await p.complete([*chat, *step], tools), await p.complete(chat, tools, final=True)]
        return [r.text for r in said]
    picture = Picture("wall.png", 100, lambda: {"mime": "image/png", "data": b"x"}, True)
    chat = [{"role": "system", "content": "rules"}, {"role": "user", "content": context.with_background("Which colour?", [], "09:59"), "pictures": [picture]}]
    step = [{"role": "assistant", "content": "", "tool_calls": [{"id": "1", "type": "function", "function": {"name": "a", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "1", "content": "{}"}]
    tools = [{"type": "function", "function": {"name": "a", "description": "", "parameters": {}}}]
    small = True
    assert asyncio.run(work()) == ["Red.", "Red.", "A red wall."]
    look, first, second, final = asked  # it looks only once for a question
    assert [m["role"] for m in look["messages"]] == ["user"] and "image_url" in str(look) and "Which colour?" in str(look) and "09:59" not in str(look)
    assert "image_url" not in str(first) and [m["role"] for m in first["messages"]] == ["system", "user", "assistant", "tool"]
    assert json.loads(first["messages"][3]["content"]) == {"ok": True, "seen": "A red wall."}  # information, not the user's words
    assert [m["role"] for m in second["messages"]] == ["system", "user", "assistant", "tool", "assistant", "tool"]
    assert "tools" not in final
    small = False
    asked.clear()
    asyncio.run(work())
    assert len(asked) == 3 and all("image_url" in str(a) for a in asked) and "tools" in asked[0]


def test_it_reads_the_rules_before_the_first_question(desk):
    desk.post("/api/builtin/tiny")
    until(lambda: desk.get("/api/builtin").json()["state"] == "ready")
    until(lambda: (desk.state.shelf.folder / "tiny" / "Tiny.asked").exists())
    asked = json.loads((desk.state.shelf.folder / "tiny" / "Tiny.asked").read_text(encoding="utf-8"))
    assert asked["max_tokens"] == 1 and "You are Laxmana" in asked["messages"][0]["content"] and len(asked["tools"]) > 10
    desk.post("/api/chat", json={"session_id": "s", "text": "hi"})
    until(lambda: not desk.get("/api/status").json()["busy"])
    later = json.loads((desk.state.shelf.folder / "tiny" / "Tiny.asked").read_text(encoding="utf-8"))
    assert later["messages"][0] == asked["messages"][0] and later["tools"] == asked["tools"]  # or it would have to read them again
    assert "The time now" in later["messages"][1]["content"]


def test_a_server_left_behind_by_a_crash_is_ended_and_nothing_else(run, tmp_path):
    async def work(e, make):
        left, other = (subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) for _ in range(2))
        try:
            since = psutil.Process(left.pid).create_time()
            e.record.write_text(json.dumps({"pid": left.pid, "since": since}))
            make("m")
            await e.ready("m")
            assert left.wait(5) is not None
            again = Engine(tmp_path, e.files, command=FAKE)
            again.record = tmp_path / "other.json"
            again.record.write_text(json.dumps({"pid": other.pid, "since": since - 500}))  # its number was used again by another program
            again._end()
            assert other.poll() is None
        finally:
            for p in (left, other):
                p.kill()
                p.wait()
    run(work)


def test_another_program_on_the_port_gets_neither_key_nor_chat(run, monkeypatch):
    monkeypatch.setattr(Engine, "_listens", lambda self, port: False)

    async def work(e, make):
        make("m")
        with pytest.raises(NoEngine, match="Another program"):
            await e.ready("m")
    run(work)


def test_without_llama_cpp(run, tmp_path):
    async def work(e, make):
        make("m")
        assert not e.there and e.graphics() == 0
        with pytest.raises(NoEngine, match="packaging/llama.py"):
            await e.ready("m")
    run(work, command=[str(tmp_path / "nothing")])


def test_the_graphics_card(tmp_path):
    assert Engine(tmp_path, None, command=FAKE).graphics() == 8151


@pytest.mark.parametrize("name, real", [
    ("NVIDIA GeForce RTX 5050 Laptop GPU", True), ("Apple M2 Pro", True), ("Intel(R) Arc(TM) A770 Graphics", True), ("AMD Radeon RX 7600M XT", True),
    ("AMD Radeon RX 6600", True), ("Intel(R) UHD Graphics 770", False), ("Intel(R) Iris(R) Xe Graphics", False), ("Intel(R) Graphics", False),
    ("Intel(R) RaptorLake-S Mobile Graphics Controller", False), ("Intel(R) Arc(TM) Graphics", False), ("Intel(R) Arc(TM) 140V GPU (16GB)", False),
    ("Intel(R) Arc(TM) B580 Graphics", True),
    ("AMD Radeon(TM) Graphics", False), ("AMD Radeon 780M Graphics", False), ("AMD Radeon Vega 8 Graphics (RADV RAVEN)", False),
    ("llvmpipe (LLVM 19.1, 256 bits)", False)])
def test_graphics_inside_the_processor_do_not_count(name, real):
    assert (not engine.BUILT_IN.search(name)) == real


@pytest.mark.skipif(sys.platform != "win32", reason="elsewhere the next start ends what a crash left behind")
def test_after_a_crash_the_server_does_not_keep_the_memory():
    code = """
import os, subprocess, sys
from laxmana import engine
proc = subprocess.Popen([sys._base_executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
engine._ends_with_us(proc)
print(proc.pid, flush=True)
os._exit(1)
"""
    left = int(subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30, cwd=Path(__file__).parent.parent).stdout)
    until = time.monotonic() + 5
    while psutil.pid_exists(left) and time.monotonic() < until:
        time.sleep(0.05)
    assert not psutil.pid_exists(left)


def test_which_model_fits_best():
    assert [models.best(mb) for mb in (0, 3000, 4000, 8151, 9999, 24000)] == [
        "qwen3.5-2b", "qwen3.5-2b", "qwen3.5-2b", "qwen3.5-4b", "qwen3.5-4b", "qwen3.5-9b"]
    assert models.best(10_922) == "qwen3.5-4b"  # a Mac with 16 GB, where other programs need memory too


# Downloads

MAIN, EYES = b"GGUF" + b'{"sees": true}', b"GGUF" + b"e" * 90_000
SMALL = models.Model("Tiny One", "For tests", 100, "someone/Tiny", "a" * 40, tuple(
    models.File(name, len(data), hashlib.sha256(data).hexdigest()) for name, data in (("Tiny.gguf", MAIN), ("mmproj-F16.gguf", EYES))))


class HuggingFace:
    """Gives out the two files. breaks: after how many bytes the connection breaks, one number for each answer."""

    def __init__(self, main=MAIN, eyes=EYES, breaks=(), ranges=True, status=200, slow=0.0):
        self.files, self.breaks, self.ranges, self.status, self.slow = {"Tiny.gguf": main, "mmproj-F16.gguf": eyes}, list(breaks), ranges, status, slow
        self.asked = []

    def __call__(self, request):
        assert request.url.host == "huggingface.co" and request.url.path.startswith(f"/someone/Tiny/resolve/{'a' * 40}/")
        assert not request.headers.get("authorization") and not request.headers.get("cookie")
        name, wants = request.url.path.rsplit("/", 1)[1], request.headers.get("range", "")
        self.asked.append((name, wants))
        if self.status != 200:
            return httpx.Response(self.status)
        data, first = self.files[name], int(wants[6:-1]) if wants and self.ranges else 0
        cut = self.breaks.pop(0) if self.breaks else None

        async def body():
            for i in range(first, len(data) if cut is None else min(cut, len(data)), 30_000):
                await asyncio.sleep(self.slow)
                yield data[i:min(i + 30_000, len(data) if cut is None else cut)]
            if cut is not None:
                raise httpx.ReadError("gone")
        return httpx.Response(206 if first else 200, content=body())

    def client(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self))


@pytest.fixture
def shelf(tmp_path, monkeypatch):
    monkeypatch.setattr(models, "MODELS", {"tiny": SMALL})
    real = asyncio.sleep
    monkeypatch.setattr(models.asyncio, "sleep", lambda s: real(0))

    def make(site=None):
        s = models.Shelf(Settings(data_dir=tmp_path), client=site and site.client)
        s.events = []
        s.publish = s.events.append
        return s
    return make


def get(shelf):
    async def go():
        return await shelf.get("tiny")
    return asyncio.run(go())


def test_a_download(shelf, tmp_path):
    site = HuggingFace()
    s = shelf(site)
    assert not s.here("tiny") and get(s) and s.here("tiny")
    main, eyes = s.files("tiny")
    assert main.read_bytes() == MAIN and eyes.read_bytes() == EYES and main.parent == tmp_path / "models" / "tiny"
    assert s.progress() is None and not s.problem and len(s.events) > 3
    assert not list(tmp_path.rglob("*.part"))
    asked = len(site.asked)
    assert get(s) and len(site.asked) == asked  # nothing is fetched twice


def test_it_goes_on_where_the_connection_broke(shelf):
    site = HuggingFace(breaks=[None, 30_000, 60_000, 60_000])
    s = shelf(site)
    assert get(s) and s.files("tiny")[1].read_bytes() == EYES
    assert [r for n, r in site.asked if n.startswith("mmproj")] == ["", "bytes=30000-", "bytes=60000-", "bytes=60000-"]


def test_a_server_that_always_starts_at_the_beginning(shelf):
    s = shelf(HuggingFace(breaks=[None, 30_000], ranges=False))
    assert get(s) and s.files("tiny")[1].read_bytes() == EYES


@pytest.mark.parametrize("site, words", [
    (dict(main=b"GGUF" + b'{"sees": trux}'), "not the one it should be"), (dict(main=MAIN + b"more"), "bigger than it should be"),
    (dict(status=404), "404"), (dict(breaks=[5] * 30), "does not hold"), (dict(status=503), "does not hold")])
def test_what_is_not_right_is_never_used(shelf, site, words):
    s = shelf(HuggingFace(**site))
    assert not get(s) and words in s.problem and s.failed == "tiny" and not s.here("tiny")
    with pytest.raises(NoEngine):
        s.files("tiny")


def test_a_full_disk(shelf, monkeypatch):
    monkeypatch.setattr(models.shutil, "disk_usage", lambda p: type("Disk", (), {"free": 1_000_000_000}))
    site = HuggingFace()
    s = shelf(site)
    assert not get(s) and "The disk has 1 GB free" in s.problem and site.asked == []


def test_stopping_keeps_what_is_here(shelf, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(models, "MODELS", {"tiny": SMALL})
    site = HuggingFace(slow=0.1)
    s = shelf(site)

    async def go():
        s.get("tiny")
        with pytest.raises(NoEngine, match="One model at a time"):
            s.get("tiny")
        while s.have < len(MAIN) + 30_000:
            await asyncio.sleep(0.01)
        await s.cancel()
    asyncio.run(go())
    assert s.progress() is None and not s.problem
    assert s.describe(0)[0]["part"] >= len(MAIN) + 30_000
    site.slow = 0
    assert get(s) and site.asked[-1][1].startswith("bytes=")
    s.remove("tiny")
    assert not s.here("tiny") and not list(s.folder.rglob("*.*"))


def test_files_the_owner_already_has(shelf, tmp_path, monkeypatch):
    home = tmp_path / "home"
    there = home / ".lmstudio" / "models" / "a" / "b"
    there.mkdir(parents=True)
    mine, eyes = there / "My Model Q4.gguf", there / "mmproj-model.gguf"
    mine.write_bytes(b"GGUF{}"), eyes.write_bytes(b"GGUF{}")
    (there / "big-00002-of-00003.gguf").write_bytes(b"GGUF{}")
    (there / "wrong.gguf").write_bytes(b"MZ")
    monkeypatch.setattr(models.Path, "home", lambda: home)
    monkeypatch.setattr(models.Shelf, "_size", staticmethod(lambda p: 300_000_000 if p.exists() else 0))
    s = shelf()
    assert [f["name"] for f in s.nearby()] == ["My Model Q4", "wrong"]
    id = s.add(f'"{mine}"')  # Windows copies a path with quotes
    assert id == "own-my-model-q4" and s.add(str(mine)) == id and s.files(id) == (mine, eyes)
    assert models.title(s.settings, id) == "My Model Q4" and [f["name"] for f in s.nearby()] == ["wrong"]
    for bad in ("model.gguf", str(there / "wrong.gguf"), str(eyes), str(there / "big-00002-of-00003.gguf"), str(there / "none.gguf"), str(there),
                r"\\server\share\model.gguf"):
        with pytest.raises(NoEngine):
            s.add(bad)
    s.remove(id)
    assert mine.exists() and s.settings.own_models == {}


# Over the page's own interface

@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setattr(models, "MODELS", {"tiny": SMALL})
    s = Settings(data_dir=tmp_path / "data", roots=[tmp_path], protected=[], owner="Asha")
    s.data_dir.mkdir()
    state = State(s, providers.FakeProvider())
    state.site = HuggingFace()
    state.shelf.client, state.engine.command = state.site.client, FAKE
    app = create_app(state, {"127.0.0.1"})
    with TestClient(app, base_url="http://127.0.0.1", headers={"Authorization": f"Bearer {state.owner_token}"}) as c:
        c.state = state
        yield c
        c.portal.call(state.engine.stop)
    state.store.close()


def until(what, seconds=20):
    end = time.monotonic() + seconds
    while not (found := what()):
        assert time.monotonic() < end, "it took too long"
        time.sleep(0.05)
    return found


def test_one_press_downloads_loads_and_answers(desk):
    until(lambda: desk.get("/api/builtin").json()["models"][0]["best"])  # as soon as it has looked at the graphics card
    before = desk.get("/api/builtin").json()
    assert before["there"] and before["used"] == "" and [(m["id"], m["here"], m["best"]) for m in before["models"]] == [("tiny", False, True)]
    assert desk.post("/api/builtin/tiny").json() == {"ok": True}
    until(lambda: desk.get("/api/builtin").json()["state"] == "ready")
    now = desk.get("/api/builtin").json()
    assert now["used"] == "tiny" and now["models"][0]["here"] and not now["problem"]
    assert desk.get("/api/status").json()["model"]["name"] == "This computer: Tiny One"
    desk.post("/api/chat", json={"session_id": "s", "text": "hi"})
    until(lambda: not desk.get("/api/status").json()["busy"])
    assert desk.get("/api/sessions/s/messages").json()[-1]["content"] == "hello from llama"
    assert desk.delete("/api/builtin/tiny").status_code == 409  # in use
    assert desk.post("/api/model", json={"provider": "fake"}).status_code == 200
    until(lambda: desk.get("/api/builtin").json()["state"] == "off")  # it gives the memory back
    assert desk.delete("/api/builtin/tiny").json() == {"ok": True}
    assert desk.post("/api/model", json={"provider": "builtin", "model": "tiny"}).status_code == 409


def test_a_choice_made_meanwhile_counts_more_than_the_download(desk):
    desk.state.site.slow = 0.15
    desk.post("/api/builtin/tiny")
    until(lambda: desk.get("/api/builtin").json()["getting"])
    desk.post("/api/model", json={"provider": "local", "model": "other", "url": "http://127.0.0.1:9"})
    until(lambda: desk.get("/api/builtin").json()["models"][0]["here"])
    time.sleep(0.5)
    assert desk.get("/api/status").json()["model"]["name"] == "This computer: other"


def test_coming_from_a_cloud_nothing_leaves_this_computer(desk):
    s = desk.state.settings
    s.provider, s.model, s.backups = "nvidia", "m", [{"provider": "groq", "model": "g"}, {"provider": "local", "model": "x", "url": "http://127.0.0.1:9/v1"}]
    desk.portal.call(lambda: desk.state.shelf.get("tiny"))
    until(lambda: desk.get("/api/builtin").json()["models"][0]["here"])
    now = desk.post("/api/model", json={"provider": "builtin", "model": "tiny"}).json()
    assert now["name"] == "This computer: Tiny One" and [b["provider"] for b in now["backups"]] == ["local"]


def test_a_model_that_was_deleted_by_hand(desk):
    desk.post("/api/builtin/tiny")
    until(lambda: desk.get("/api/builtin").json()["state"] == "ready")
    desk.portal.call(desk.state.engine.stop)
    for f in desk.state.shelf.folder.rglob("*.gguf"):
        with contextlib.suppress(PermissionError):
            f.unlink()
    desk.post("/api/chat", json={"session_id": "s", "text": "hi"})
    until(lambda: not desk.get("/api/status").json()["busy"])
    assert desk.get("/api/builtin").json()["models"][0]["here"] is False
    with pytest.raises(NoEngine, match="not on this computer any more"):
        desk.state.engine.files("tiny")


def test_only_the_owner(desk):
    phone = {"Authorization": f"Bearer {desk.state.store.add_device('phone')}"}
    for method, path, body in (("GET", "", None), ("GET", "/nearby", None), ("POST", "/tiny", None), ("POST", "/stop", None),
                               ("POST", "/own", {"path": "C:\\m.gguf"}), ("DELETE", "/tiny", None)):
        assert desk.request(method, "/api/builtin" + path, json=body, headers=phone).status_code == 403, path
        assert desk.request(method, "/api/builtin" + path, json=body, headers={"Authorization": "Bearer no"}).status_code == 401
    assert desk.get("/api/now", headers=phone).status_code == 403
    assert desk.state.site.asked == []


def test_its_own_file_over_the_page(desk, tmp_path):
    mine = tmp_path / "mine.gguf"
    mine.write_bytes(b'GGUF{"says": "from my file"}')
    id = desk.post("/api/builtin/own", json={"path": str(mine)}).json()["id"]
    assert desk.post("/api/model", json={"provider": "builtin", "model": id}).json()["name"] == "This computer: mine"
    until(lambda: desk.get("/api/builtin").json()["state"] == "ready")
    assert desk.post("/api/builtin/own", json={"path": str(tmp_path / "none.gguf")}).status_code == 422
    assert engine.PROGRAM.name.startswith("llama-server")
