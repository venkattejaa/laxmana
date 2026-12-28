"""Runs a model with llama.cpp, so that nobody has to install or set up anything else.

The installers bring llama.cpp's server along (packaging/llama.py). It is the only program this file starts. Nothing here is a
tool, so the model in the chat can't reach it, and no phone can (tests/test_static.py). The server listens only on this computer,
on another port each time, and answers only to a key that is new on every start. Its own web page, tools and downloads are off."""

import asyncio
import contextlib
import ctypes
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import httpx
import psutil

from . import gguf
from .config import PROJECT_DIR

PROGRAM = PROJECT_DIR / "llama" / ("llama-server.exe" if sys.platform == "win32" else "llama-server")
ROOM = 16_384  # tokens. The tools and rules take about 4,000
CACHE = 512  # MB for chats that are not open now. llama.cpp's own choice would be 8,192
IDLE = 900  # seconds without a question until it gives the memory back. The next question loads the model again
LOADING = 600  # seconds. A slow disk needs minutes for a big model
# Settings of the user's own llama.cpp could switch on its tools or open it to the network. Keys are nobody's business.
NOT_FOR_IT = re.compile(r"^(LLAMA|GGML|MTMD|HF|HUGGING)|KEY|TOKEN|SECRET|PASS|CREDENTIAL", re.I)
NO_MEMORY = re.compile(r"out of memory|OutOf\w*Memory|failed to allocate|unable to allocate|bad_alloc|insufficient memory|cannot allocate", re.I)
# Graphics inside the processor say how much of the computer's memory they could take, but they are much slower than a real card.
# Of Intel's, only the Arc cards with a letter and three digits are real ones.
BUILT_IN = re.compile(r"Intel(?!.*\bArc\b.*\b[AB]\d{3}\b)|Radeon(\(TM\))? (Vega \d+ )?Graphics|Radeon(\(TM\))? \d{3}M\b|llvmpipe", re.I)
TOO_NEW = re.compile(r"unknown model architecture|unknown pre-tokenizer|unsupported model", re.I)


class NoEngine(RuntimeError):
    """The message is for the user."""


@dataclass(frozen=True)
class Running:
    url: str
    key: str
    room: int  # tokens
    sees: bool  # it can look at pictures


def argv(command: list[str], model: Path, eyes: Path | None, port: int, sign: int | None = None) -> list[str]:
    """Everything that matters is said here, because some of llama.cpp's own choices don't suit an app like this. sign: gguf.py."""
    return [*command, "--model", str(model), *(["--mmproj", str(eyes)] if eyes else ["--no-mmproj"]),
            "--host", "127.0.0.1", "--port", str(port), "--cors-origins", "localhost", "--no-ui", "--no-slots", "--offline",
            "--ctx-size", str(ROOM), "--parallel", "1", "--cache-ram", str(CACHE), "--reasoning", "off",
            *(["--override-kv", f"tokenizer.ggml.eom_token_id=int:{sign}"] if sign is not None else [])]


def surroundings(key: str = "") -> dict:
    env = {k: v for k, v in os.environ.items() if not NOT_FOR_IT.search(k)}
    return {**env, "LLAMA_API_KEY": key} if key else env  # not on the command line, which other users of the computer can see


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


_job = None  # open as long as we live


def _ends_with_us(proc: subprocess.Popen):
    """Windows ends the server at the moment we end, also after a crash. Otherwise it would keep gigabytes of memory until the next start."""
    global _job
    if sys.platform != "win32":
        return
    kernel, handle = ctypes.WinDLL("kernel32"), ctypes.c_void_p
    kernel.CreateJobObjectW.restype = handle
    if _job is None:
        limits = (ctypes.c_uint32 * 36)()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, 144 bytes
        limits[4] = 0x2000  # KILL_ON_JOB_CLOSE
        _job = handle(kernel.CreateJobObjectW(None, None))
        kernel.SetInformationJobObject(_job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
    kernel.AssignProcessToJobObject(_job, handle(int(proc._handle)))


class Engine:
    def __init__(self, folder: Path, files, publish=lambda event: None, private: list | None = None, command: list[str] | None = None):
        """files(id) gives the model's file and the one for pictures, or raises NoEngine. private collects what no model may see."""
        self.files, self.publish, self.private = files, publish, private if private is not None else []
        self.command = command or [str(PROGRAM)]
        self.log, self.record = folder / "llama.log", folder / "llama.json"
        self.id, self.state, self.problem = "", "off", ""  # state: off, loading or ready
        self.task: asyncio.Task | None = None
        self.proc: subprocess.Popen | None = None
        self.key, self.first = "", True
        self.busy, self.used, self.idler = 0, 0.0, None  # requests now, the time of the last one, and who ends it when nobody asks

    @property
    def there(self) -> bool:
        return Path(self.command[0]).exists()

    def _say(self, state: str, problem: str = ""):
        self.state, self.problem = state, problem
        self.publish({"type": "builtin"})

    def _usable(self, id: str) -> bool:
        if self.task is None or self.id != id or self.task.cancelled():
            return False
        return not self.task.done() or (self.task.exception() is None and self.proc.poll() is None)

    async def ready(self, id: str) -> Running:
        """Loads the model if it is not loaded yet, and waits for it. Raises NoEngine."""
        if not self._usable(id):
            before, self.id = self.task, id
            self.task = asyncio.create_task(self._load(id, before))
        mine, self.used = self.task, time.monotonic()
        try:
            return await asyncio.shield(mine)  # who stops waiting, does not stop the loading
        except asyncio.CancelledError:
            if mine.cancelled():
                raise NoEngine("Another model was chosen meanwhile.") from None
            raise

    @contextlib.contextmanager
    def working(self):
        self.busy += 1
        try:
            yield
        finally:
            self.busy -= 1
            self.used = time.monotonic()

    async def _rest(self):
        """Ends the server when nobody asked for a while. llama.cpp can also sleep by itself, but then it keeps much of the memory."""
        while self.task:
            await asyncio.sleep(min(IDLE / 4, 30))
            if self.state == "ready" and not self.busy and time.monotonic() - self.used > IDLE:
                self.task = None
                await asyncio.to_thread(self._end)
                if self.task is None:  # or somebody asked again in this moment
                    self._say("off")

    async def stop(self):
        task, self.task, self.id = self.task, None, ""
        for t in (task, self.idler):
            if t:
                t.cancel()
                await asyncio.gather(t, return_exceptions=True)
        await asyncio.to_thread(self._end)
        self._say("off")

    async def _load(self, id: str, before: asyncio.Task | None) -> Running:
        if before:
            before.cancel()
            await asyncio.gather(before, return_exceptions=True)
        await asyncio.to_thread(self._end)
        self._say("loading")
        try:
            running = await self._start(id)
        except asyncio.CancelledError:
            self._end()
            raise
        except (NoEngine, httpx.HTTPError, OSError, ValueError, LookupError, TypeError) as e:
            await asyncio.to_thread(self._end)
            said = str(e) if isinstance(e, NoEngine) else f"llama.cpp could not be started ({type(e).__name__}). Its messages are in {self.log}."
            self._say("off", said)
            raise NoEngine(said) from None
        self._say("ready")
        self.used = time.monotonic()
        if self.idler is None or self.idler.done():
            self.idler = asyncio.create_task(self._rest())
        return running

    async def _start(self, id: str) -> Running:
        model, eyes = self.files(id)
        if not self.there:
            raise NoEngine("This copy of Laxmana came without llama.cpp. The installers have it. If you start Laxmana from the source, "
                           "run once: uv run python packaging/llama.py")
        sign = await asyncio.to_thread(gguf.forgotten_sign, model)
        port, key = _free_port(), secrets.token_urlsafe(32)
        if self.key in self.private:
            self.private.remove(self.key)
        self.key = key
        self.private.append(key)
        extra = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {"start_new_session": True}
        with self.log.open("wb") as log:
            self.proc = subprocess.Popen(argv(self.command, model, eyes, port, sign), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                         cwd=Path(self.command[0]).parent, env=surroundings(key), **extra)
        _ends_with_us(self.proc)
        self._remember()
        root, end = f"http://127.0.0.1:{port}", time.monotonic() + LOADING
        async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
            while True:
                if self.proc.poll() is not None:
                    raise NoEngine(self._why())
                if time.monotonic() > end:
                    raise NoEngine(f"The model was not ready after {LOADING // 60} minutes. Choose a smaller one.")
                with contextlib.suppress(httpx.HTTPError):
                    if (await client.get(root + "/health")).status_code == 200:  # 503 while it loads
                        break
                await asyncio.sleep(0.2)
            if not await asyncio.to_thread(self._listens, port):  # before it gets the key or a word of the chat
                raise NoEngine("Another program answered in place of llama.cpp. Try again.")
            r = await client.get(root + "/props", headers={"Authorization": f"Bearer {key}"})
            r.raise_for_status()
            about = r.json()
        return Running(root + "/v1", key, int(about["default_generation_settings"]["n_ctx"]), about["modalities"]["vision"] is True)

    def _listens(self, port: int) -> bool:
        with contextlib.suppress(psutil.Error):
            return any(c.laddr and c.laddr.port == port and c.status == psutil.CONN_LISTEN
                       for c in psutil.Process(self.proc.pid).net_connections("tcp"))
        return False

    def _why(self) -> str:
        said = self.log.read_text(encoding="utf-8", errors="replace")[-20_000:]
        if NO_MEMORY.search(said):
            return "There is not enough free memory for this model now. Close some programs and try again, or choose a smaller model."
        if TOO_NEW.search(said):
            return "This model needs a newer llama.cpp than the one in Laxmana. Choose another model."
        return f"llama.cpp could not load this model (code {self.proc.returncode}). Its messages are in {self.log}."

    def _remember(self):
        """If Laxmana crashes, the server stays behind and keeps the memory. The next start then ends it."""
        with contextlib.suppress(psutil.Error, OSError):
            self.record.write_text(json.dumps({"pid": self.proc.pid, "since": psutil.Process(self.proc.pid).create_time()}), encoding="utf-8")

    def _end(self):
        """Ends only what this file started."""
        proc, self.proc = self.proc, None
        if proc is None and self.first:
            with contextlib.suppress(psutil.Error, OSError, ValueError, LookupError, TypeError):
                old = json.loads(self.record.read_text(encoding="utf-8"))
                left = psutil.Process(old["pid"])
                if abs(left.create_time() - old["since"]) < 0.01:  # numbers of programs are used again, so the number alone proves nothing
                    proc = left
        self.first = False
        if proc is None:
            return
        with contextlib.suppress(psutil.Error, OSError):
            proc.terminate()
            try:
                proc.wait(10)
            except (subprocess.TimeoutExpired, psutil.TimeoutExpired):
                proc.kill()
                proc.wait(10)

    def graphics(self) -> int:
        """The memory of the biggest graphics card that llama.cpp can use, in MB. 0 without one."""
        if not self.there:
            return 0
        extra = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
        proc = subprocess.Popen([*self.command, "--list-devices"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                cwd=Path(self.command[0]).parent, env=surroundings(), **extra)
        try:
            said = proc.communicate(timeout=20)[0].decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            return 0
        found = re.findall(r"^\s+\w+: (.+) \((\d+) MiB", said, re.M)
        return max((int(size) for name, size in found if not BUILT_IN.search(name)), default=0)
