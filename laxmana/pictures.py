"""Pictures in a chat. A video comes as several pictures with their times, because most models can't take a whole one.

In the chat's messages they are Picture objects under "pictures". Only parts() turns them into what a server wants."""

import base64
from collections.abc import Callable
from dataclasses import dataclass, field

LARGEST = 5_000_000  # bytes. The page and the phone make pictures much smaller than this before they send them
MOST = 16  # pictures a model gets at once


@dataclass(frozen=True)
class Picture:
    label: str
    tokens: int  # a guess at the room it takes in the model
    load: Callable[[], dict] = field(repr=False)  # gives {"mime", "data"}
    new: bool = False  # sent in this turn, so a model that can't see it can't answer

    def url(self) -> str:
        found = self.load()
        return f"data:{found['mime']};base64,{base64.b64encode(found['data']).decode()}"


def _png(data: bytes) -> tuple[int, int]:
    return int.from_bytes(data[16:20]), int.from_bytes(data[20:24])


def _jpeg(data: bytes) -> tuple[int, int]:
    at = 2
    while at + 9 <= len(data) and data[at] == 0xFF:
        kind = data[at + 1]
        if 0xC0 <= kind <= 0xCF and kind not in (0xC4, 0xC8, 0xCC):  # the block that holds the size
            return int.from_bytes(data[at + 7:at + 9]), int.from_bytes(data[at + 5:at + 7])
        at += 1 if kind == 0xFF else 2 + int.from_bytes(data[at + 2:at + 4])
    return 0, 0


def check(data: bytes) -> tuple[str, int]:
    """(type, tokens) of a JPEG or PNG, which every model that sees pictures can read. Raises ValueError."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        mime, (width, height) = "image/png", _png(data)
    elif data.startswith(b"\xff\xd8\xff"):
        mime, (width, height) = "image/jpeg", _jpeg(data)
    else:
        raise ValueError("send a JPEG or PNG picture")
    if not (0 < width <= 8000 and 0 < height <= 8000):
        raise ValueError("this picture is damaged or too large")
    return mime, max(100, width * height // 1000)


def _some(pictures: list, count: int) -> list:
    """This many of them, spread evenly, so that a video keeps its start, middle and end."""
    return [pictures[i * len(pictures) // count] for i in range(count)]


def fewer(messages: list[dict], most: int = MOST, room: float = float("inf")) -> list[dict]:
    """A copy with at most this many pictures and tokens for them. The newest messages keep theirs first."""
    out = []
    for m in reversed(messages):
        if sent := m.get("pictures"):
            keep = _some(sent, min(len(sent), most))
            while sum(p.tokens for p in keep) > room:
                keep = _some(sent, len(keep) - 1)
            most, room = most - len(keep), room - sum(p.tokens for p in keep)
            m = {**m, "pictures": keep}
            if gone := len(sent) - len(keep):
                m["content"] = with_note(m["content"], f"{gone} of the {len(sent)} pictures sent here are left out, because there "
                                                       "is no room for them")
        out.append(m)
    return out[::-1]


def with_note(text: str, note: str) -> str:
    return "\n\n".join(t for t in (text, f"({note}.)") if t)


def parts(message: dict) -> dict:
    """The message in the form of OpenAI's API. One without pictures stays plain text, which every server accepts."""
    message = dict(message)
    if found := message.pop("pictures", None):
        content = [{"type": "text", "text": message["content"]}] if message["content"] else []
        for p in found:
            content += [{"type": "text", "text": p.label + ":"}, {"type": "image_url", "image_url": {"url": p.url()}}]
        message["content"] = content
    return message
