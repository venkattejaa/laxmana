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
        return {"name": name, "url": url, "models": _names(r.json())} if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None  # nothing there, or something that is not a model server


async def scan(address: str = "") -> list[dict]:
    """Model servers that answer on this computer. With an address, only that one."""
    places = {"Your server": local_url(address)} if address else {n: f"http://127.0.0.1:{p}/v1" for n, p in LOCAL.items()}
    async with httpx.AsyncClient(timeout=2, trust_env=False) as client:  # never through a proxy
        found = await asyncio.gather(*(_ask(client, name, url) for name, url in places.items()))
    return [f for f in found if f]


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
