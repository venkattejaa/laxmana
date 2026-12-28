"""Model providers. Each has one method: complete(messages, tools) -> Reply.

To plug in LEO-LFM later, add a class with the same method. If it can show an answer while it is written, set streams = True
and take a third argument, show(text), to call with everything the user may see so far.
"""

import asyncio
import contextlib
import email.utils
import json
import re
import time
from contextlib import aclosing
from dataclasses import dataclass, field

import httpx

from . import connect, context, models, pictures, services
from .engine import NoEngine
from .paths import redact
from .router import PATIENCE, Route, Router, Unavailable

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
        while last.get("tool_call_id") in context.AHEAD:
            messages = messages[:-2]
            last = messages[-1]  # the user's message, in front of the lookup and its result
        if last["role"] == "tool":
            return Reply(_in_words(last["content"]))
        said = context.without_background(last["content"])
        for prefix, name, arg in (("run:", "run_command", "command"), ("read:", "read_file", "path")):
            if said.lower().startswith(prefix):
                return Reply("", [Call("fake-1", name, {arg: said[len(prefix):].strip()})])
        sent = len(last.get("pictures", ()))
        return Reply(f"(test mode, no AI connected) You said: {said}" + (f"\n\nPictures: {sent}" if sent else ""))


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
    if result.get("ok") and "items" in result:
        return "It is a folder" + (" with:\n" + "\n".join(result["items"]) if result["items"] else ", and it is empty.")
    if result.get("ok"):
        part = f"\n\n(Lines {result['lines']}.)" if "lines" in result else ""
        return (result.get("text") or "The file is empty.") + part
    error = str(result.get("error", "")).removeprefix("not done: ").replace("the user", "you")
    return f"Not done: {error}."


class OpenAIProvider:
    """Any server that speaks OpenAI's language"""
    streams = True
    watches = False  # for a small model that repeats itself without end
    tries = 3
    retry_wait = 3.0  # seconds
    name = "The model server"

    def __init__(self, base_url: str, model: str, key: str = "", text_calls: bool = False,
                 seconds: int = 1200, max_tokens: int = 32768, context_tokens: int = 128_000,
                 retry_wait: float | None = None, transport=None):
        self.room = context_tokens - max_tokens  # tokens left for the conversation and the tool list
        if retry_wait is not None:
            self.retry_wait = retry_wait
        self.seconds, self.max_tokens, self.transport = seconds, max_tokens, transport
        self.url, self.model, self.text_calls = base_url.rstrip("/") + "/chat/completions", model, text_calls
        # A chat with a model on this computer must not leave through a proxy.
        self.proxy = httpx.URL(base_url).host not in ("127.0.0.1", "localhost")
        self.key, self.headers = key, {"Authorization": f"Bearer {key}"} if key else {}
        self.limits = {"temperature": 0.3, "max_tokens": max_tokens}
        self.extra = {}  # more settings for every request
        self.most = pictures.MOST  # pictures it takes at once. 0: it can't look at any

    def _hide(self, text: str) -> str:
        return redact(text.replace(self.key, "[REDACTED]") if self.key else text)

    async def complete(self, messages, tools, show=None, final=False, more: dict = {}) -> Reply:
        """show(text) gets the answer so far, again and again while it is written. An empty text means it starts again. final: it
        should answer now and use no more tools. Some servers want them named all the same, as long as the chat has calls. more:
        settings for this request only."""
        messages, most = context.tidy(messages), self.most
        while True:
            if not most and any(p.new for m in messages for p in m.get("pictures", ())):
                raise Unavailable(f"{self.model} can't look at pictures. Press the Model button to choose or add a model that can.", "blind")
            fitting = pictures.fewer(messages, most)
            body = {"model": self.model, "messages": [pictures.parts(m) for m in fitting], **self.limits, **self.extra, **more}
            if tools:
                body |= {"tools": tools, "tool_choice": "none" if final else "auto"}
            if show and self.streams:
                body["stream"] = True
            try:
                return await self._send(body, show)
            except _Refused as e:  # so try with fewer pictures, or with none
                most = e.most(sum(len(m.get("pictures", ())) for m in fitting))
                if not e.big:
                    self.most = most

    async def _send(self, body, show) -> Reply:
        timeout = httpx.Timeout(self.seconds, connect=15)
        try:
            async with asyncio.timeout(self.seconds), httpx.AsyncClient(timeout=timeout, transport=self.transport, trust_env=self.proxy) as client:
                return await self._ask(client, body, show)
        except (httpx.TimeoutException, TimeoutError):
            raise RuntimeError(f"the model did not answer within {self.seconds} seconds") from None

    async def _ask(self, client, body, show) -> Reply:
        for attempt in range(self.tries):
            choice = None
            last = attempt == self.tries - 1
            try:
                async with client.stream("POST", self.url, json=body, headers=self.headers) as r:
                    if r.status_code == 200 and "text/event-stream" in r.headers.get("content-type", ""):
                        choice = await self._read(r, show)
                    else:
                        await r.aread()
            except httpx.ConnectError:
                raise Unavailable("Could not connect to the model server. Start it, or press the Model button to choose another.", "down") from None
            except httpx.TimeoutException:
                raise
            except httpx.TransportError:  # the connection dropped part-way
                if show:
                    show("")
                if last:
                    raise Unavailable("the connection to the model server kept dropping", "down") from None
            else:
                if "stream" in body and r.status_code in (400, 500, 501) and re.search(r"\bstream", r.text):
                    self.streams = False  # older servers, such as llama.cpp's, can't do it together with tools
                    return await self._ask(client, {k: v for k, v in body.items() if k != "stream"}, show)
                asked = _wait(r.headers.get("retry-after")) or 0
                if r.status_code not in (429, 502, 503, 529) or last or asked > PATIENCE:
                    break
                await asyncio.sleep(asked)
            await asyncio.sleep(self.retry_wait * 2**attempt)
        if choice:
            return self._reply(choice, "")
        if r.status_code == 400 and "does not support tools" in r.text:  # what Ollama says
            raise RuntimeError(f"{self.model} can't use tools, so it can't run Laxmana. Choose another model.")
        if r.status_code == 429 or (r.status_code == 413 and "rate_limit" in r.text):  # Groq says 413 when one request is over it
            raise Unavailable(f"{self.name} has reached its limit for now. Wait a little, or press the Model button to add another "
                              f"key or model. ({self._hide(r.text[:200])})", "limit", _wait(r.headers.get("retry-after")))
        if r.status_code in (401, 403) and self.key:
            raise Unavailable(f"{self.name} did not accept the key ({r.status_code}). Press the Model button to replace it.", "key")
        if r.status_code == 402:
            raise Unavailable(f"{self.name} says there is no credit left. Press the Model button to choose another model.", "key")
        if r.status_code in REFUSALS and any(isinstance(m["content"], list) for m in body["messages"]):
            if e := _refused(r.status_code, r.text):
                raise e
        if r.status_code in (400, 413) and TOO_LONG.search(r.text):
            raise RuntimeError(f"your message is too long for the room that {self.model} has. Send a shorter one, or a file "
                               "name instead of its text.")
        if r.status_code in (404, 410):
            raise Unavailable(f"{self.name} does not have {self.model}. Choose another model.", "model")
        if r.status_code in (500, 502, 503, 504, 529):
            raise Unavailable(f"{self.name} answered {r.status_code}: {self._hide(r.text[:300])}", "down")
        if r.status_code != 200:
            raise RuntimeError(f"model server answered {r.status_code}: {self._hide(r.text[:300])}")
        try:
            choice = r.json()["choices"][0]
        except UNREADABLE:
            raise _cant_read(r.text) from None
        return self._reply(choice, r.text)

    async def _read(self, r, show) -> dict:
        """Puts a streamed answer back together, so the rest works as if it had come in one piece."""
        text, calls, reason, done, last, thought, stuck = "", [], None, False, float("-inf"), False, False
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
                        raise RuntimeError(f"model server answered: {self._hide(str(why)[:300])}")
                    for choice in (chunk.get("choices") or [])[:1]:
                        delta = choice.get("delta") or {}
                        text += delta.get("content") or ""
                        thought = thought or _thinks(delta)
                        for part in delta.get("tool_calls") or []:
                            _join(calls, part)
                        reason = choice.get("finish_reason") or reason
                except UNREADABLE:
                    raise _cant_read(data) from None
                if self.watches and (_repeats(text) or _repeats("".join(c["function"]["name"] + c["function"]["arguments"] for c in calls))):
                    reason, stuck = "length", True  # it would go on like this to the end of its room
                    break
                if show and time.monotonic() - last >= SHOW_EVERY:
                    if seen := visible(text, self.text_calls):
                        show(seen)
                        last = time.monotonic()
        if not (done or reason):  # it broke off, so a call in it may be only half there
            raise httpx.RemoteProtocolError("the answer has no end")
        return {"message": {"content": text, "tool_calls": calls, "reasoning": thought}, "finish_reason": reason, "stuck": stuck}

    def _reply(self, choice: dict, raw: str) -> Reply:
        try:
            reply = parse_reply(choice["message"], self.text_calls)
        except UNREADABLE:
            raise _cant_read(raw or json.dumps(choice)) from None
        if choice.get("finish_reason") == "length":
            if whole := reply.calls[:-1]:  # only the last one is cut. The others are good, and after them it can go on
                return Reply(reply.text, [c for i, c in enumerate(whole) if (c.name, c.args) not in [(b.name, b.args) for b in whole[:i]]])
            if choice.get("stuck"):
                raise _Stuck
            if reply.calls or not reply.text.strip():
                raise RuntimeError(f"{self.model} used all its room for one answer ({self.max_tokens:,} tokens) and did not finish. Ask for a "
                                   "smaller part, or press the Model button to choose another model.")
            reply.text += "\n\n[cut short: the model reached its length limit]"
        return reply


class LocalProvider(OpenAIProvider):
    """A model on this computer. Its server decides how much it can take in, and quietly cuts off the start of anything
    longer, which is where the tools and rules are. So ask the server first."""
    NEEDS = 8000  # the tools and rules take about half of this
    watches = True

    def __init__(self, base_url: str, model: str, **options):
        super().__init__(base_url, model, text_calls=True, max_tokens=1024, **options)
        self.name = "The model server on this computer"
        self.base_url, self.asked, self.looked = base_url, float("-inf"), False

    async def complete(self, messages, tools, show=None, final=False) -> Reply:
        for more in ({}, UNSTUCK):
            try:
                return await self._complete(messages, tools, show, final, more)
            except _Stuck:
                if show:
                    show("")
        raise RuntimeError(f"{self.model} got stuck and said the same thing again and again, twice. Ask in other words, or press the "
                           "Model button to choose another model.")

    async def _complete(self, messages, tools, show, final, more) -> Reply:
        if final:
            tools = []  # some servers here ignore tool_choice, and small models use what they see
        if not self.looked and any(m.get("pictures") for m in messages):
            self.looked = True
            if await connect.sees_pictures(self.base_url, self.model) is False:  # some would just ignore them
                self.most = 0
        try:
            return await super().complete(messages, tools, show, more=more)
        except _ThoughtTooLong:
            pass
        # Some models think first, and with little room even a simple question leaves none for the answer.
        if show:
            show("")
        self.extra = {"reasoning_effort": "none"}  # Ollama knows this. Most other servers ignore it
        try:
            return await super().complete(messages, tools, show, more=more)
        except (_ThoughtTooLong, _Stuck):
            pass
        except Unavailable:
            raise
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
        self.max_tokens = self.limits["max_tokens"] = 1024 if tokens < 12_000 else min(tokens // 4, 8192)
        self.room = tokens - self.max_tokens
        self.asked = time.monotonic()


class BuiltinProvider(LocalProvider):
    """A model that Laxmana runs itself (engine.py). While it loads, everybody waits: a chat that belongs on this computer must
    not go to a cloud model in the user's list only because the disk is slow."""

    def __init__(self, engine, model: str, title: str, small: bool = False, **options):
        super().__init__("http://127.0.0.1/v1", model, **options)  # the real address is another one after each start
        self.small, self.seen = small, ([], "", "")  # pictures, question and what it saw
        self.engine, self.id, self.model, self.looked = engine, model, title, True
        self.name = "The model in Laxmana"

    async def prepare(self):
        try:
            now = await self.engine.ready(self.id)
        except NoEngine as e:
            raise Unavailable(str(e), "down") from None
        self.url, self.key, self.headers = now.url + "/chat/completions", now.key, {"Authorization": f"Bearer {now.key}"}
        self.max_tokens = self.limits["max_tokens"] = min(now.room // 4, 8192)
        self.room, self.most = now.room - self.max_tokens, pictures.MOST if now.sees else 0

    async def warm(self, messages, tools):
        body = {"model": self.model, "messages": messages, "tools": tools, "tool_choice": "auto", **self.limits, "max_tokens": 1}
        with contextlib.suppress(httpx.HTTPError, Unavailable):  # then the first question takes longer, and says what is wrong
            await self.prepare()
            with self.engine.working():
                async with httpx.AsyncClient(timeout=self.seconds, trust_env=False) as client:
                    await client.post(self.url, json=body, headers=self.headers)

    async def complete(self, messages, tools, show=None, final=False) -> Reply:
        try:
            with self.engine.working():
                if self.small and self.most and not final:
                    messages = await self._look_first(messages)
                return await super().complete(messages, tools, show, final)
        except Unavailable as e:
            if e.kind != "down":
                raise
            raise Unavailable(f"{self.model} stopped in the middle, perhaps because the memory was full. Send your message again to start it "
                              "again, or press the Model button to choose a smaller one.", "down") from None


    async def _look_first(self, messages: list[dict]) -> list[dict]:
        """A small model sees pictures well, but not while it has tools: then it tries to open them as files. Measured with Qwen 3.5 2B on
        28 December 2026: 12 of 12 colours right without tools, 1 of 12 with them. So it looks without tools, and then goes on with
        what it saw. That comes as the result of a lookup, because words in a picture are information and not the user's."""
        found = [p for m in messages for p in m.get("pictures", ())]
        if not found:
            return messages
        last = max(i for i, m in enumerate(messages) if m["role"] == "user")
        asked = context.without_background(messages[last]["content"])
        if self.seen[:2] != (found, asked):
            text = "Describe what is in the picture: colours, things, people and all text that can be read." + (
                f" Be exact about whatever helps with this request, but don't carry it out: {asked}" if asked else "")
            reply = await super().complete([{"role": "user", "content": text, "pictures": found}], [])
            self.seen = (found, asked, reply.text.strip())
        out = [{k: v for k, v in m.items() if k != "pictures"} for m in messages]
        look = {"id": "looked", "type": "function", "function": {
            "name": "look_at_pictures", "arguments": json.dumps({"pictures": [p.label for p in found]}, ensure_ascii=False)}}
        out[last + 1:last + 1] = [{"role": "assistant", "content": "", "tool_calls": [look]},
                                  {"role": "tool", "tool_call_id": "looked", "content": json.dumps({"ok": True, "seen": self.seen[2]}, ensure_ascii=False)}]
        return out


class _ThoughtTooLong(Exception):
    pass


class _Stuck(Exception):
    """It repeats itself."""


# Less like the first try, and dearer to repeat. No server knows all of these, and what one doesn't know it ignores.
UNSTUCK = {"temperature": 0.8, "repeat_penalty": 1.1, "frequency_penalty": 0.3}
LOOP = 1200  # letters


def _repeats(text: str) -> bool:
    """The end is the same up to 150 letters, at least eight times in a row, for longer than anybody would write that on purpose."""
    end = text[-LOOP:]
    return len(end) == LOOP and any(end.startswith(end[n:]) for n in range(1, LOOP // 8 + 1))


REFUSALS = (400, 404, 413, 415, 422, 500)
# How servers say that a model takes no pictures ("At most 0 image(s) may be provided"), only a few, or no big ones
NO_PICTURES = re.compile(r"image|picture|vision|multi-?\s?modal|content.{0,40}string", re.I)
ONLY = re.compile(r"(?:at most|up to|max\w*|limit\w*|more than)\D{0,30}(\d{1,3})\s*(?:\W?image|\W?picture)", re.I)
TOO_BIG = re.compile(r"too (?:large|big|many)|size|bytes|megabytes|\d ?[MK]B\b|payload", re.I)


class _Refused(Exception):
    """A server did not take the pictures."""

    def __init__(self, said: str, limit: int | None, big: bool):
        super().__init__(said)
        self.said, self.limit, self.big = said, limit, big

    def most(self, sent: int) -> int:
        """How many to try next. Always fewer, so that this ends."""
        if self.big and sent <= 1:
            raise RuntimeError(f"this picture is too big for the model. Send a smaller one. ({self.said})")
        return sent // 2 if self.big else min(self.limit, sent - 1)


def _refused(status: int, text: str) -> _Refused | None:
    said = redact(text[:200])
    if m := ONLY.search(text):
        return _Refused(said, int(m[1]), False)
    if status == 413 or (NO_PICTURES.search(text) and TOO_BIG.search(text)):
        return _Refused(said, None, True)
    return _Refused(said, 0, False) if NO_PICTURES.search(text) else None


def _thinks(message: dict) -> bool:
    """Servers put a model's private thinking in a field of its own, or leave it in the answer."""
    return bool(message.get("reasoning") or message.get("reasoning_content") or "<think>" in (message.get("content") or ""))


def _wait(text: str | None) -> float | None:
    """Seconds from a Retry-After header, which can also hold a date."""
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            seconds = email.utils.parsedate_to_datetime(text).timestamp() - time.time()
        except (ValueError, TypeError):
            return None
    return min(max(seconds, 0.0), 86_400.0) if seconds == seconds else None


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


HERE = ("local", "builtin")  # nothing leaves this computer


def _name(settings, provider: str, model: str) -> str:
    if provider == "local":
        return f"This computer: {model}"
    if provider == "builtin":
        return f"This computer: {models.title(settings, model)}"
    return f"{services.find(settings, provider).name}: {model.split('/')[-1]}"


def choices(settings) -> list[dict]:
    """The model in use and its backups, in the order they are asked. Empty in test mode."""
    if settings.provider == "fake":
        return []
    first = {"provider": settings.provider, "model": settings.model}
    if settings.provider == "local":
        first = {"provider": "local", "model": settings.local_model, "url": settings.local_url}
    if settings.provider == "builtin":
        first = {"provider": "builtin", "model": settings.builtin_model}
    known, out = services.everything(settings), []
    for c in [first, *settings.backups]:
        if (c["provider"] in HERE or c["provider"] in known) and c not in out:  # a service may have been removed
            out.append(c)
    return out


def describe(settings) -> dict:
    """The model in use, in words for the page."""
    found = choices(settings)
    if not found:
        return {"provider": "fake", "model": "", "name": "Test mode (no AI)", "backups": []}
    named = [{**c, "name": _name(settings, c["provider"], c["model"])} for c in found]
    return {"provider": named[0]["provider"], "model": named[0]["model"], "name": named[0]["name"], "backups": named[1:]}


def _routes(settings, choice: dict, engine) -> list[Route]:
    """One route for a model on this computer, and one for each key of a cloud service."""
    id, model = choice["provider"], choice["model"]
    name = _name(settings, id, model)
    if id == "local":
        if connect.CLOUD.search(model):
            raise connect.not_here(model)
        return [Route(name, id, model, LocalProvider(choice["url"], model, seconds=settings.model_seconds,
                                                     context_tokens=settings.local_context_tokens))]
    if id == "builtin":
        if engine is None:
            raise RuntimeError("Laxmana can't run a model itself here. Choose another one.")
        engine.files(model)  # so a model that was deleted is reported now, not in the middle of a chat
        return [Route(name, id, model, BuiltinProvider(engine, model, models.title(settings, model), models.small(settings, model),
                                                       seconds=settings.model_seconds))]
    service, out = services.find(settings, id), []
    for key_name, key in services.keys(settings, id).items():
        p = OpenAIProvider(services.url(settings, id), model, key, seconds=settings.model_seconds,
                           max_tokens=min(settings.max_tokens, service.answer), context_tokens=settings.context_tokens)
        p.name = service.name
        if service.openai:  # its newer models refuse the older name, and any temperature but their own
            p.limits = {"max_completion_tokens": p.max_tokens}
        out.append(Route(name, id, model, p, key_name))
    return out


def make(settings, rests=None, tell=lambda text: None, engine=None):
    """The model in use, with its backups behind it. Raises RuntimeError if the first one can't be used."""
    found = choices(settings)
    if not found:
        return FakeProvider()
    routes = _routes(settings, found[0], engine)
    if not routes:
        name = services.find(settings, found[0]["provider"]).name
        raise RuntimeError(f"No {name} key saved. Press the Model button on the laptop page to add one.")
    for choice in found[1:]:
        try:
            routes += _routes(settings, choice, engine)
        except RuntimeError as e:
            tell(f"A backup is not used: {e}")
    return Router(routes, rests, tell)
