"""Finding models: servers already running on this computer, and NVIDIA's list. Nothing here sends chats or files."""

import asyncio
import re
from urllib.parse import urlsplit

import httpx

from .paths import redact

# Apps that run models on this computer, and the port each one uses unless it was changed.
LOCAL = {"Ollama": 11434, "LM Studio": 1234, "llama.cpp": 8080, "vLLM or llama-server": 8000, "Jan": 1337, "GPT4All": 4891,
         "KoboldCpp": 5001}
NOT_CHAT = re.compile(r"embed|rerank|retriev|guard|safety|reward|parse|whisper|tts|translate|starcoder|topic-control|clip|gliner|detector|calibration|deci[ds]", re.I)
CLOUD = re.compile(r"[:-]cloud$", re.I)  # Ollama also offers models that run on its own servers
KEY = re.compile(r"[!-~]{20,200}")


def local_url(text: str) -> str:
    """A checked address of a model server on this computer, ending in /v1. Raises ValueError."""
    text = text.strip()
    parts = urlsplit(text if "://" in text else "http://" + text)
    if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost") or parts.username is not None:
        raise ValueError("use an address on this computer, like http://127.0.0.1:8000")
    path = parts.path.rstrip("/")
    if path not in ("", "/v1") or parts.query or parts.fragment:
        raise ValueError("leave out everything after the port, like http://127.0.0.1:8000")
    return f"http://127.0.0.1:{parts.port or 80}/v1"  # .port raises ValueError if it is not a port


def _names(data) -> list[str]:
    names = {m["id"] for m in data["data"] if isinstance(m["id"], str) and 0 < len(m["id"]) <= 200}
    return sorted((n for n in names if not NOT_CHAT.search(n)), key=str.lower)[:200]


async def _ask(client, name: str, url: str) -> dict | None:
    try:
        r = await client.get(url + "/models")
        if r.status_code != 200:
            return None
        models, away = _names(r.json()), await _elsewhere(client, url.removesuffix("/v1"))
        return {"name": name, "url": url, "models": [m for m in models if m not in away and not CLOUD.search(m)]}
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None  # nothing there, or something that is not a model server


async def scan(address: str = "") -> list[dict]:
    """Model servers that answer on this computer. With an address, only that one."""
    places = {"Your server": local_url(address)} if address else {n: f"http://127.0.0.1:{p}/v1" for n, p in LOCAL.items()}
    async with httpx.AsyncClient(timeout=2, trust_env=False) as client:  # never through a proxy
        found = await asyncio.gather(*(_ask(client, name, url) for name, url in places.items()))
    return [f for f in found if f]


def not_here(model: str) -> RuntimeError:
    return RuntimeError(f"{model} runs on Ollama's servers, not on this computer. Choose another model.")


async def _elsewhere(client, root: str) -> set[str]:
    """Models Ollama lists but runs on another computer. They can have any name."""
    try:
        return {m["name"] for m in (await _json(client, root + "/api/tags"))["models"] if m.get("remote_host")}
    except (httpx.HTTPError, ValueError, LookupError, TypeError, AttributeError):
        return set()  # not Ollama


def _named(models: list, key: str, model: str) -> dict:
    if found := [m for m in models if m[key] == model]:
        return found[0]
    raise LookupError(model)


async def _json(client, url: str):
    r = await client.get(url)
    r.raise_for_status()
    return r.json()


async def _ollama(client, root: str, model: str, seconds: float):
    async def running():
        models = (await _json(client, root + "/api/ps"))["models"]
        return next((m["context_length"] for m in models if model in (m["name"], m["name"].removesuffix(":latest"))), None)
    if (size := await running()) is None:  # known only once the model is loaded. An empty request does just that
        about = await client.post(root + "/api/show", json={"model": model})
        if about.status_code == 200 and about.json().get("remote_host"):
            raise not_here(model)
        await client.post(root + "/api/generate", json={"model": model, "stream": False}, timeout=seconds)
        size = await running()
    return size


async def _lm_studio(client, root: str, model: str, seconds: float):
    models = (await _json(client, root + "/api/v1/models"))["models"]
    return _named(models, "key", model)["loaded_instances"][0]["config"]["context_length"]


async def _llama_cpp(client, root: str, model: str, seconds: float):
    return (await _json(client, root + "/props"))["default_generation_settings"]["n_ctx"]


async def _vllm(client, root: str, model: str, seconds: float):
    return _named((await _json(client, root + "/v1/models"))["data"], "id", model)["max_model_len"]


async def context_length(url: str, model: str, seconds: float) -> int | None:
    """How many tokens a server on this computer lets the model take in, or None if it doesn't say. Often far less than
    the model could. May load the model, which the next message would do anyway. Raises RuntimeError if the model runs
    somewhere else."""
    async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
        for ask in (_ollama, _lm_studio, _llama_cpp, _vllm):
            try:
                size = await ask(client, url.removesuffix("/v1"), model, seconds)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                return None  # it is off, which the request itself will say
            except (httpx.HTTPError, ValueError, LookupError, TypeError, AttributeError):
                continue  # not this kind of server
            if isinstance(size, int) and size > 0:
                return size
    return None


async def nvidia_models(url: str) -> list[str]:
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(url + "/models")
            r.raise_for_status()
            return _names(r.json())
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise RuntimeError("could not get the model list from NVIDIA. Check the internet connection.") from None


async def check_nvidia(url: str, key: str, model: str):
    """One tiny request that says only "hi". Raises RuntimeError in plain words if it is refused."""
    body = {"model": model, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1}
    try:
        async with httpx.AsyncClient(timeout=40) as client:
            r = await client.post(url + "/chat/completions", json=body, headers={"Authorization": f"Bearer {key}"})
    except httpx.TimeoutException:
        raise RuntimeError(f"NVIDIA did not answer for {model} within 40 seconds. Try again, or choose another model.") from None
    except httpx.HTTPError:
        raise RuntimeError("could not connect to NVIDIA. Check the internet connection.") from None
    if r.status_code in (401, 403):
        raise RuntimeError("NVIDIA did not accept this key. Copy it again from build.nvidia.com.")
    if r.status_code in (404, 410):
        raise RuntimeError(f"NVIDIA does not offer {model} to this account. Choose another model.")
    if r.status_code != 200 and r.status_code != 429:  # 429 means the key works but is busy
        raise RuntimeError(f"NVIDIA answered {r.status_code}: {redact(r.text[:200]).replace(key, '[REDACTED]')}")
