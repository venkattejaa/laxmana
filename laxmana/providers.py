"""Model providers. Each has one method: complete(messages, tools) -> Reply.

To plug in LEO-LFM later, add a class with the same method. If it can show an answer while it is written, set streams = True
and take a third argument, show(text), to call with everything the user may see so far.
"""

import asyncio
import json
import re
import time
from contextlib import aclosing
from dataclasses import dataclass, field

import httpx

from . import connect, context, vault
from .paths import redact

SHOW_EVERY = 0.15  # seconds between two looks at an unfinished answer


@dataclass
class Call:
    id: str
    name: str
    args: object  # parsed JSON, or None if the model sent broken JSON


@dataclass
class Reply:
    text: str = ""
    calls: list[Call] = field(default_factory=list)


class FakeProvider:
    """No AI and no network. Lets you try the whole system, including approvals.

    "run: <command>" asks to run a command. "read: <path>" reads a file. Anything else is echoed.
    """

    async def complete(self, messages, tools) -> Reply:
        last = messages[-1]
        if last.get("tool_call_id") == context.FACTS:
            last = messages[-3]  # the user's message, in front of the lookup and its result
        if last["role"] == "tool":
            return Reply(_in_words(last["content"]))
        said = last["content"].split("\n\n<background>")[0]
        for prefix, name, arg in (("run:", "run_command", "command"), ("read:", "read_file", "path")):
            if said.lower().startswith(prefix):
                return Reply("", [Call("fake-1", name, {arg: said[len(prefix):].strip()})])
        return Reply(f"(test mode, no AI connected) You said: {said}")


def _in_words(content: str) -> str:
    """How an action went. Usually the model says it, but test mode has none."""
    result = _json_or_none(content)
    if not isinstance(result, dict):
        return content
    if "exit_code" in result:
        if note := result.get("note"):
            head = f"The command was {note}"
        else:
            head = "The command ran" if result["ok"] else f"The command failed (code {result['exit_code']})"
        printed = "\n".join(p for p in (result.get("stdout"), result.get("stderr")) if p)
        return f"{head} and printed:\n{printed}" if printed else f"{head} and printed nothing."
    if result.get("ok"):
        part = f"\n\n(Lines {result['lines']}.)" if "lines" in result else ""
        return (result.get("text") or "The file is empty.") + part
    error = str(result.get("error", "")).removeprefix("not done: ").replace("the user", "you")
    return f"Not done: {error}."


class OpenAIProvider:
    streams = True

    def __init__(self, base_url: str, model: str, key: str = "", text_calls: bool = False,
                 seconds: int = 1200, max_tokens: int = 32768, context_tokens: int = 128_000,
                 retry_wait: float = 3, transport=None):
        self.room = context_tokens - max_tokens  # tokens left for the conversation and the tool list
        self.retry_wait = retry_wait
        self.seconds, self.max_tokens, self.transport = seconds, max_tokens, transport
        self.url, self.model, self.text_calls = base_url.rstrip("/") + "/chat/completions", model, text_calls
        # A chat with a model on this computer must not leave through a proxy.
        self.proxy = httpx.URL(base_url).host not in ("127.0.0.1", "localhost")
        self.headers = {"Authorization": f"Bearer {key}"} if key else {}
        self.extra = {}  # more settings for every request

    async def complete(self, messages, tools, show=None) -> Reply:
        """show(text) gets the answer so far, again and again while it is written. An empty text means it starts again."""
        body = {"model": self.model, "messages": context.tidy(messages), "tools": tools, "tool_choice": "auto",
                "temperature": 0.3, "max_tokens": self.max_tokens, **self.extra}
        if show and self.streams:
            body["stream"] = True
        timeout = httpx.Timeout(self.seconds, connect=15)
        try:
            async with asyncio.timeout(self.seconds), httpx.AsyncClient(timeout=timeout, transport=self.transport, trust_env=self.proxy) as client:
                return await self._ask(client, body, show)
        except (httpx.TimeoutException, TimeoutError):
            raise RuntimeError(f"the model did not answer within {self.seconds} seconds") from None

    async def _ask(self, client, body, show) -> Reply:
        for attempt in range(3):
            choice = None
            try:
                async with client.stream("POST", self.url, json=body, headers=self.headers) as r:
                    if r.status_code == 200 and "text/event-stream" in r.headers.get("content-type", ""):
                        choice = await self._read(r, show)
                    else:
                        await r.aread()
            except httpx.ConnectError:
                raise RuntimeError("Could not connect to the model server. Start it, or press the Model button to choose another.") from None
            except httpx.TimeoutException:
                raise
            except httpx.TransportError:  # the connection dropped part-way
                if show:
                    show("")
                if attempt == 2:
                    raise RuntimeError("the connection to the model server kept dropping") from None
            else:
                if "stream" in body and r.status_code in (400, 500, 501) and attempt < 2 and re.search(r"\bstream", r.text):
                    self.streams = False  # older servers, such as llama.cpp's, can't do it together with tools
                    del body["stream"]
                    continue
                if r.status_code not in (429, 502, 503) or attempt == 2:
                    break
            await asyncio.sleep(self.retry_wait * 2**attempt)
        if choice:
            return self._reply(choice, "")
        if r.status_code == 400 and "does not support tools" in r.text:  # what Ollama says
            raise RuntimeError(f"{self.model} can't use tools, so it can't run Laxmana. Choose another model.")
        if r.status_code in (400, 413) and TOO_LONG.search(r.text):
            raise RuntimeError(f"your message is too long for the room that {self.model} has. Send a shorter one, or a file "
                               "name instead of its text.")
        if r.status_code in (404, 410):
            raise RuntimeError(f"the model server does not have {self.model}. Choose another model.")
        if r.status_code != 200:
            raise RuntimeError(f"model server answered {r.status_code}: {redact(r.text[:300])}")
        try:
            choice = r.json()["choices"][0]
        except UNREADABLE:
            raise _cant_read(r.text) from None
        return self._reply(choice, r.text)

    async def _read(self, r, show) -> dict:
        """Puts a streamed answer back together, so the rest works as if it had come in one piece."""
        text, calls, reason, done, last, thought = "", [], None, False, float("-inf"), False
        async with aclosing(_lines(r)) as lines:
            async for line in lines:
                kind, _, data = line.partition(":")
                if kind not in ("data", "error") or not data.strip():
                    continue
                if data.strip() == "[DONE]":
                    done = True
                    break
                try:
                    chunk = json.loads(data)
                    if why := chunk if kind == "error" else chunk.get("error"):
                        raise RuntimeError(f"model server answered: {redact(str(why)[:300])}")
                    for choice in (chunk.get("choices") or [])[:1]:
                        delta = choice.get("delta") or {}
                        text += delta.get("content") or ""
                        thought = thought or _thinks(delta)
                        for part in delta.get("tool_calls") or []:
                            _join(calls, part)
                        reason = choice.get("finish_reason") or reason
                except UNREADABLE:
                    raise _cant_read(data) from None
                if show and time.monotonic() - last >= SHOW_EVERY:
                    if seen := visible(text, self.text_calls):
                        show(seen)
                        last = time.monotonic()
        if not (done or reason):  # it broke off, so a call in it may be only half there
            raise httpx.RemoteProtocolError("the answer has no end")
        return {"message": {"content": text, "tool_calls": calls, "reasoning": thought}, "finish_reason": reason}

    def _reply(self, choice: dict, raw: str) -> Reply:
        try:
            reply = parse_reply(choice["message"], self.text_calls)
        except UNREADABLE:
            raise _cant_read(raw or json.dumps(choice)) from None
        if choice.get("finish_reason") == "length":
            if reply.calls or not reply.text.strip():
                raise RuntimeError(f"the model ran out of room ({self.max_tokens} tokens) before finishing")
            reply.text += "\n\n[cut short: the model reached its length limit]"
        return reply


class LocalProvider(OpenAIProvider):
    """A model on this computer. Its server decides how much it can take in, and quietly cuts off the start of anything
    longer, which is where the tools and rules are. So ask the server first."""
    NEEDS = 8000  # the tools and rules take about half of this

    def __init__(self, base_url: str, model: str, **options):
        super().__init__(base_url, model, text_calls=True, max_tokens=1024, **options)
        self.base_url, self.asked = base_url, float("-inf")

    async def complete(self, messages, tools, show=None) -> Reply:
        try:
            return await super().complete(messages, tools, show)
        except _ThoughtTooLong:
            pass
        # Some models think first, and with little room even a simple question leaves none for the answer.
        if show:
            show("")
        self.extra = {"reasoning_effort": "none"}  # Ollama knows this. Most other servers ignore it
        try:
            return await super().complete(messages, tools, show)
        except _ThoughtTooLong:
            pass
        except RuntimeError:
            self.extra = {}  # this server may refuse the setting
        raise RuntimeError(f"{self.model} used up its room ({self.max_tokens} tokens) by thinking, before it could answer. Raise "
                           "the context length in the app that runs it, or choose a model that does not think first.")

    def _reply(self, choice: dict, raw: str) -> Reply:
        if choice.get("finish_reason") == "length" and _thinks(choice.get("message") or {}):
            raise _ThoughtTooLong
        return super()._reply(choice, raw)

    async def prepare(self):
        """Called before every request, because the user can change the size at any time."""
        if time.monotonic() - self.asked < 30:
            return
        tokens = await connect.context_length(self.base_url, self.model, self.seconds)
        if tokens is None:  # it is off, still loading or doesn't say, so ask again next time
            return
        if tokens < self.NEEDS:
            raise RuntimeError(
                f"{self.model} has room for only {tokens:,} tokens, and Laxmana needs at least {self.NEEDS:,}. Raise the "
                "context length in the settings of the app that runs it (16,000 is better, but takes more memory). "
                "Then send your message again.")
        self.max_tokens = 1024 if tokens < 12_000 else min(tokens // 4, 8192)
        self.room = tokens - self.max_tokens
        self.asked = time.monotonic()


class _ThoughtTooLong(Exception):
    pass


def _thinks(message: dict) -> bool:
    """Servers put a model's private thinking in a field of its own, or leave it in the answer."""
    return bool(message.get("reasoning") or message.get("reasoning_content") or "<think>" in (message.get("content") or ""))


# What Ollama, llama.cpp, vLLM and LM Studio say when a request does not fit
TOO_LONG = re.compile(r"context[ _](length|size|window)|too long|too many tokens", re.I)
UNREADABLE = (ValueError, KeyError, IndexError, TypeError, AttributeError)


def _cant_read(raw: str) -> RuntimeError:
    return RuntimeError(f"the model server sent an answer I can't read: {redact(raw[:300])}")


async def _lines(r):
    """httpx's own way to get lines also cuts inside an answer, at rare characters such as U+2028."""
    rest = b""
    async for data in r.aiter_bytes():
        *lines, rest = (rest + data).split(b"\n")
        for line in lines:
            yield line.decode("utf-8", "replace").strip()
    yield rest.decode("utf-8", "replace").strip()


def _join(calls: list[dict], part: dict):
    """Adds a piece of a call. The name comes first, then the arguments bit by bit. Servers differ in the rest: some leave
    out the number, give every call the same one, or put a new id on every piece."""
    number, id, f = part.get("index"), part.get("id"), part.get("function") or {}
    name, arguments = f.get("name") or "", f.get("arguments") or ""
    old = next((c for c in reversed(calls) if number is None or c["index"] == number), None)
    if old is None or (name and old["function"]["name"] and not (id and id == old["id"])):
        calls.append({"index": number, "id": id, "function": {"name": name, "arguments": arguments}})
    else:
        old["function"]["name"] = old["function"]["name"] or name
        old["function"]["arguments"] += arguments


def _json_or_none(text):
    try:
        return json.loads(text) if isinstance(text, str) else text
    except json.JSONDecodeError:
        return None


# Some models put their private thinking in the answer. It is not for the user, and calls in it are not real.
THINKING = re.compile(r"^\s*<think>.*?(</think>|\Z)\s*", re.S)


def visible(text: str, text_calls: bool = False) -> str:
    """The part of an unfinished answer that the user may see. Leaves out private thinking and calls written as text,
    also while only the first letters of their tags are there."""
    text = THINKING.sub("", text)
    if "<think>".startswith(text.strip()):
        return ""
    if text_calls:
        text = re.sub(r"<(t(o(o(l(_(c(a(l(l(>.*)?)?)?)?)?)?)?)?)?)?\Z", "", text, flags=re.S)
    return text.strip()


def parse_reply(message: dict, text_calls: bool = False) -> Reply:
    text = THINKING.sub("", message.get("content") or "")
    calls = [Call(c.get("id") or f"call-{i}", c["function"]["name"], _json_or_none(c["function"].get("arguments") or "{}"))
             for i, c in enumerate(message.get("tool_calls") or [])]
    if not calls and text_calls:
        # Small local models write calls as text. They still go through the same gate.
        # The closing tag is often missing, because servers stop there.
        block = re.compile(r"<tool_call>(.*?)(?:</tool_call>|\Z)", re.S)
        for i, m in enumerate(block.finditer(text)):
            data = _json_or_none(m.group(1).strip())
            if isinstance(data, dict) and isinstance(data.get("name"), str):
                calls.append(Call(f"text-{i}", data["name"], data.get("arguments", data.get("parameters", {}))))
            else:  # refused by the gate, so the model hears about it and can try again
                calls.append(Call(f"text-{i}", "broken_tool_call", None))
        text = block.sub("", text).strip()
    return Reply(text, calls)


def describe(settings) -> dict:
    """The model in use, in words for the page."""
    model = {"nvidia": settings.model, "local": settings.local_model}.get(settings.provider, "")
    name = {"nvidia": f"NVIDIA: {model.split('/')[-1]}", "local": f"This computer: {model}"}.get(settings.provider, "Test mode (no AI)")
    return {"provider": settings.provider, "model": model, "name": name}


def make(settings):
    if settings.provider == "nvidia":
        key = vault.get("NVIDIA_NIM_KEY_1")
        if not key:
            raise RuntimeError("No NVIDIA key saved. Press the Model button on the laptop page to add one.")
        return OpenAIProvider(settings.nvidia_url, settings.model, key,
                              seconds=settings.model_seconds, max_tokens=settings.max_tokens,
                              context_tokens=settings.context_tokens)
    if settings.provider == "local":
        if connect.CLOUD.search(settings.local_model):
            raise connect.not_here(settings.local_model)
        return LocalProvider(settings.local_url, settings.local_model, seconds=settings.model_seconds,
                             context_tokens=settings.local_context_tokens)
    return FakeProvider()
