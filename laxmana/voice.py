"""Speech: a recording becomes text, and an answer becomes sound.

One way of asking covers both sides: OpenAI's /audio/transcriptions and /audio/speech. Apps on this computer such as Speaches,
Kokoro-FastAPI and LocalAI speak it, and so do Groq and OpenAI. Nothing is chosen until the user does, and what is chosen is
the only place where sound or text goes: there is no quiet change from this computer to a cloud service.

Speech only ever becomes a message that the user can read and send. It can't answer an approval."""

from dataclasses import dataclass

import httpx

from . import connect, services
from .paths import redact

LONGEST = 10_000_000  # bytes of one recording. The page stops after two minutes, which is less than half of this
SECONDS = 120


@dataclass(frozen=True)
class Speech:
    """What to suggest for a service that is known to have speech."""
    listen: str
    speak: str
    voice: str
    piece: int = 500  # letters it may read at once


KNOWN = {
    "groq": Speech("whisper-large-v3-turbo", "canopylabs/orpheus-v1-english", "troy", 200),
    "openai": Speech("gpt-4o-mini-transcribe", "gpt-4o-mini-tts", "alloy"),
}
SOUNDS = ((b"RIFF", "audio/wav"), (b"ID3", "audio/mpeg"), (b"\xff\xfb", "audio/mpeg"), (b"\xff\xf3", "audio/mpeg"),
          (b"\xff\xf2", "audio/mpeg"), (b"OggS", "audio/ogg"), (b"fLaC", "audio/flac"))


def chosen(settings, kind: str) -> dict:
    """What the user chose for "listen" or "speak". Empty if nothing, or if that service is gone."""
    choice = getattr(settings, kind)
    return choice if choice.get("provider") in ("local", *services.everything(settings)) else {}


def _name(settings, choice: dict) -> str:
    return "This computer" if choice["provider"] == "local" else services.find(settings, choice["provider"]).name


def describe(settings) -> dict:
    """For the page: who listens and who speaks, in words, and how much text to send at once."""
    listen, speak = chosen(settings, "listen"), chosen(settings, "speak")
    known = KNOWN.get(speak.get("provider"))
    return {"listen": _name(settings, listen) if listen else "", "speak": _name(settings, speak) if speak else "",
            "piece": known.piece if known else 500}


def silence(seconds: float = 1.0) -> bytes:
    """A short WAV file to try a service with."""
    size = int(16_000 * seconds) * 2
    head = [b"RIFF", (36 + size).to_bytes(4, "little"), b"WAVEfmt ", (16).to_bytes(4, "little"), b"\x01\0\x01\0",
            (16_000).to_bytes(4, "little"), (32_000).to_bytes(4, "little"), b"\x02\0\x10\0", b"data", size.to_bytes(4, "little")]
    return b"".join(head) + bytes(size)


async def _ask(settings, choice: dict, path: str, **request) -> httpx.Response:
    """Tries each key of the service in turn. Raises RuntimeError in plain words."""
    here = choice["provider"] == "local"
    if here:
        name, url, keys = "The speech app on this computer", choice["url"], [""]
    else:
        name, url = _name(settings, choice), services.url(settings, choice["provider"])
        keys = list(services.keys(settings, choice["provider"]).values())
        if not keys:
            raise RuntimeError(f"No {name} key saved. Press the Model button and add one first.")
    problem = ""
    async with httpx.AsyncClient(timeout=httpx.Timeout(SECONDS, connect=10), trust_env=not here) as client:
        for key in keys:
            try:
                r = await client.post(url + path, headers={"Authorization": f"Bearer {key}"} if key else {}, **request)
            except httpx.ConnectError:
                raise RuntimeError(f"Nothing answers at {url}. Start the speech app first." if here
                                   else f"Could not connect to {name}. Check the internet connection.") from None
            except httpx.TimeoutException:
                raise RuntimeError(f"{name} did not answer within {SECONDS} seconds.") from None
            except httpx.TransportError:
                raise RuntimeError(f"The connection to {name} broke off. Try again.") from None
            if r.status_code == 200:
                return r
            said = redact((r.text.replace(key, "[REDACTED]") if key else r.text)[:200])
            if r.status_code == 429:
                problem = f"{name} has reached its limit for speech. Wait a little, or add another key. ({said})"
            elif r.status_code in (401, 403):
                problem = f"{name} did not accept the key for speech ({r.status_code}). ({said})"
            elif r.status_code == 404:
                problem = f"{name} has no such model, or no speech at all. Check the name of the model. ({said})"
            else:
                problem = f"{name} answered {r.status_code}: {said}"
            if r.status_code not in (401, 402, 403, 429, 500, 502, 503):
                break  # another key would not help
    raise RuntimeError(problem)


async def transcribe(settings, sound: bytes, choice: dict | None = None) -> str:
    """The words in a WAV recording."""
    if not (choice := choice or chosen(settings, "listen")):
        raise RuntimeError("Choose first who turns your speech into text. Press Voice in the menu.")
    data = {"model": choice["model"], "response_format": "json"}
    if choice.get("language"):
        data["language"] = choice["language"]
    r = await _ask(settings, choice, "/audio/transcriptions", data=data, files={"file": ("speech.wav", sound, "audio/wav")})
    try:
        return " ".join(r.json()["text"].split())
    except (ValueError, LookupError, TypeError, AttributeError):
        raise RuntimeError(f"{_name(settings, choice)} sent something that is not a text of the recording.") from None


async def say(settings, text: str, choice: dict | None = None) -> tuple[str, bytes]:
    """(type, sound) of this text read aloud."""
    if not (choice := choice or chosen(settings, "speak")):
        raise RuntimeError("Choose first who reads aloud. Press Voice in the menu.")
    r = await _ask(settings, choice, "/audio/speech", json={
        "model": choice["model"], "voice": choice["voice"], "input": text, "response_format": "wav"})
    for start, kind in SOUNDS:  # its own word for the type is not trusted
        if r.content.startswith(start):
            return kind, r.content
    raise RuntimeError(f"{_name(settings, choice)} sent something that is not a sound this page can play.")


async def models(address: str) -> list[str]:
    """What a speech app on this computer has. Empty if it is off or doesn't say."""
    try:
        async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
            found = (await client.get(connect.local_url(address) + "/models")).json()["data"]
            return sorted(str(m["id"])[:200] for m in found)[:200]
    except (httpx.HTTPError, ValueError, LookupError, TypeError):
        return []
