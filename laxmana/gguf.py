"""Reads the start of a model file, to find a stop sign that the file forgot to name.

GLM models end every call for a tool with <|observation|>, which means "now tell me the result". Some of their files on the internet don't
say that this ends the answer. llama.cpp then lets the model go on, and it writes a result of its own: a processor, a battery and files
that do not exist. The file may come from anybody. If something in it does not look right, nothing is added, and llama.cpp decides."""

import struct
from pathlib import Path

SIGN = "<|observation|>"
SIZES = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}  # bytes of each kind of number
TEXT, LIST = 8, 9
START = 200 * 2**20  # bytes. The start of GLM's files has about 10 million
WORDS, NAMED, TEMPLATE = "tokenizer.ggml.tokens", "tokenizer.ggml.eom_token_id", "tokenizer.chat_template"


def forgotten_sign(model: Path) -> int | None:
    """The number of SIGN among the model's words, if the model uses it and the file does not say that it ends an answer."""
    try:
        with model.open("rb") as f:
            return _look(f)
    except (OSError, ValueError, struct.error, KeyError, OverflowError, MemoryError):
        return None


def _look(f) -> int | None:
    def number(form: str) -> int:
        return struct.unpack("<" + form, f.read(struct.calcsize("<" + form)))[0]

    def length() -> int:
        n = number("Q")
        if n > START or f.tell() > START:
            raise ValueError("too long")
        return n

    def text() -> bytes:
        return f.read(length())

    sign, place, used = SIGN.encode(), None, False
    if f.read(4) != b"GGUF" or number("I") not in (2, 3):
        return None
    number("Q")  # how many tables of numbers follow later
    for _ in range(length()):
        name, kind = text().decode("utf-8", "replace"), number("I")
        if name == NAMED:
            return None
        if kind == TEXT:
            value = text()
            used = used or (name.startswith(TEMPLATE) and sign in value)
        elif kind == LIST:
            inner, count = number("I"), length()
            if inner == TEXT:
                for i in range(count):
                    if text() == sign and name == WORDS:
                        place = i
            else:
                f.seek(SIZES[inner] * count, 1)
        else:
            f.seek(SIZES[kind], 1)
    return place if used else None
