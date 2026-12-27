"""Model providers. Each has one method: complete(messages, tools) -> Reply.

To plug in LEO-LFM later, add a class with the same method.
"""

import asyncio
import json
import re
import time
from dataclasses import dataclass, field

import httpx

from . import connect, context, vault
from .paths import redact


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

    async def complete(self, messages, tools) -> Reply:
        body = {"model": self.model, "messages": context.tidy(messages), "tools": tools, "tool_choice": "auto",
                "temperature": 0.3, "max_tokens": self.max_tokens}
        timeout = httpx.Timeout(self.seconds, connect=15)
        async with httpx.AsyncClient(timeout=timeout, transport=self.transport, trust_env=self.proxy) as client:
            for attempt in range(3):
                try:
                    r = await client.post(self.url, json=body, headers=self.headers)
                except httpx.ConnectError:
                    raise RuntimeError("Could not connect to the model server. Start it, or press the Model button to choose another.") from None
                except httpx.TimeoutException:
                    raise RuntimeError(f"the model did not answer within {self.seconds} seconds") from None
                except httpx.TransportError:  # the connection dropped part-way
                    if attempt == 2:
                        raise RuntimeError("the connection to the model server kept dropping") from None
                else:
                    if r.status_code not in (429, 502, 503) or attempt == 2:
                        break
                await asyncio.sleep(self.retry_wait * 2**attempt)
        if r.status_code == 400 and "does not support tools" in r.text:  # what Ollama says
            raise RuntimeError(f"{self.model} can't use tools, so it can't run Laxmana. Choose another model.")
        if r.status_code in (404, 410):
            raise RuntimeError(f"the model server does not have {self.model}. Choose another model.")
        if r.status_code != 200:
            raise RuntimeError(f"model server answered {r.status_code}: {redact(r.text[:300])}")
        try:
            choice = r.json()["choices"][0]
            reply = parse_reply(choice["message"], self.text_calls)
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise RuntimeError(f"the model server sent an answer I can't read: {redact(r.text[:300])}") from None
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


def _json_or_none(text):
    try:
        return json.loads(text) if isinstance(text, str) else text
    except json.JSONDecodeError:
        return None


def parse_reply(message: dict, text_calls: bool = False) -> Reply:
    text = message.get("content") or ""
    # Some models put their private thinking in the answer. It is not for the user, and calls in it are not real.
    text = re.sub(r"^\s*<think>.*?(</think>|\Z)\s*", "", text, flags=re.S)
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
