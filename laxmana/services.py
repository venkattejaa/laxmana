"""Cloud services that have models, and the keys you saved for them.

The keys live in the system password store. config.json only knows their names, such as GROQ_API_KEY_2."""

import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from . import vault


@dataclass(frozen=True)
class Service:
    name: str
    url: str
    key: str  # the name of its first key, which can also be an environment variable. More keys end in _2, _3 and so on
    page: str = ""  # where to get a key
    asks: str = ""  # a small model to try a key with, for services that show their model list to everyone
    check: str = "/models"  # otherwise a page that needs a good key
    answer: int = 8192  # the longest answer, in tokens
    openai: bool = False  # OpenAI's own names for settings


SERVICES = {
    "nvidia": Service("NVIDIA", "https://integrate.api.nvidia.com/v1", "NVIDIA_NIM_KEY_1", "https://build.nvidia.com",
                      asks="nvidia/nemotron-3.5-super-vl-120b-a12b", answer=32_768),
    "groq": Service("Groq", "https://api.groq.com/openai/v1", "GROQ_API_KEY", "https://console.groq.com/keys"),
    "google": Service("Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY",
                      "https://aistudio.google.com/apikey"),
    "openrouter": Service("OpenRouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", "https://openrouter.ai/keys", check="/key"),
    "mistral": Service("Mistral", "https://api.mistral.ai/v1", "MISTRAL_API_KEY", "https://console.mistral.ai/api-keys"),
    "cerebras": Service("Cerebras", "https://api.cerebras.ai/v1", "CEREBRAS_API_KEY", "https://cloud.cerebras.ai"),
    "sarvam": Service("Sarvam", "https://api.sarvam.ai/v1", "SARVAM_API_KEY", "https://dashboard.sarvam.ai", asks="sarvam-105b"),
    "deepseek": Service("DeepSeek", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY", "https://platform.deepseek.com/api_keys"),
    "openai": Service("OpenAI", "https://api.openai.com/v1", "OPENAI_API_KEY", "https://platform.openai.com/api-keys", openai=True),
}
MAX_KEYS = 50
OTHER = re.compile(r"own-[a-z0-9-]{1,60}")


def own_url(text: str) -> str:
    """A checked address of another service that speaks OpenAI's language. Raises ValueError."""
    parts = urlsplit(text.strip().rstrip("/"))
    if parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.query or parts.fragment:
        raise ValueError("use the service's address for OpenAI clients, like https://api.example.com/v1")
    return parts.geturl()


def own_id(url: str) -> str:
    return "own-" + re.sub(r"[^a-z0-9]+", "-", url.removeprefix("https://").lower()).strip("-")[:60].strip("-")


def everything(settings) -> dict[str, Service]:
    """The services above and the ones the user added."""
    own = {id: Service(urlsplit(url).hostname, url, id.upper().replace("-", "_") + "_KEY")
           for id, url in settings.services.items() if OTHER.fullmatch(id)}
    return {**SERVICES, **own}


def find(settings, id: str) -> Service:
    """Raises LookupError."""
    if (service := everything(settings).get(id)) is None:
        raise LookupError(id)
    return service


def url(settings, id: str) -> str:
    return settings.nvidia_url if id == "nvidia" else find(settings, id).url


def key_names(settings, id: str) -> list[str]:
    """The names of the saved keys, oldest first. The first may also come from the environment."""
    first = find(settings, id).key
    return list(dict.fromkeys([first, *settings.keys.get(id, [])]))


def keys(settings, id: str) -> dict[str, str]:
    """Name to key, for the keys that are really there. The same key twice counts once."""
    found = {}
    for name in key_names(settings, id):
        if (key := vault.get(name)) and key not in found.values():
            found[name] = key
    return found


def new_name(settings, id: str) -> str:
    """A name for one more key. Raises ValueError."""
    first = find(settings, id).key
    if not vault.get(first):
        return first
    base, taken = first.removesuffix("_1"), set(settings.keys.get(id, []))
    for number in range(2, MAX_KEYS + 1):
        if (name := f"{base}_{number}") not in taken and name not in os.environ:
            return name
    raise ValueError(f"{MAX_KEYS} keys for one service is the most")


def all_keys(settings) -> list[str]:
    """Every key, so that they can be kept out of what a model sees."""
    return [key for id in everything(settings) for key in keys(settings, id).values()]


def owner_of(name: str) -> str | None:
    """The built-in service that a key name belongs to, such as nvidia for NVIDIA_NIM_KEY_3."""
    for id, s in SERVICES.items():
        base = re.escape(s.key.removesuffix("_1"))
        if name == s.key or re.fullmatch(base + r"_[1-9]\d?", name):
            return id
    return None
