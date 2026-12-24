"""Works out what a file change would do, before the user is asked. Changes nothing itself."""

import codecs
import difflib
import hashlib
import json
from pathlib import Path

from .paths import Blocked, _fold, resolve

MAX_FILE = 5_000_000


def decode(raw: bytes) -> tuple[str, str] | None:
    """(text, encoding), or None if this is not plain text. Older Windows programs still save UTF-16."""
    for mark, encoding in ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16-be")):
        if raw.startswith(mark):
            break
    else:
        encoding = "utf-8"
        if b"\0" in raw:
            return None
    try:
        return (raw[2:] if encoding == "utf-16-be" else raw).decode(encoding), encoding
    except UnicodeDecodeError:
        return None


def encode(text: str, encoding: str) -> bytes:
    if encoding == "utf-16-be":
        return codecs.BOM_UTF16_BE + text.encode(encoding)
    return text.encode(encoding)


def version(path: Path) -> str:
    """Names the exact contents, so an approval can't be used after the file changed."""
    if not path.exists():
        return "no file"
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _load(path: Path) -> tuple[str, str]:
    if path.stat().st_size > MAX_FILE:
        raise Blocked("the file is too big to edit")
    if (found := decode(path.read_bytes())) is None:
        raise Blocked("that is not a plain text file")
    return found


def windows_lines(text: str) -> bool:
    """True if every line ends the Windows way."""
    return "\r\n" in text and "\r" not in text.replace("\r\n", "") and "\n" not in text.replace("\r\n", "")


def _lines(text: str) -> list[str]:
    parts = text.split("\n")
    return [p + "\n" for p in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def diff(old: str, new: str) -> str:
    """Every changed line, never shortened: this is what the user approves."""
    if windows_lines(old) and windows_lines(new):  # same in both, so not a change
        old, new = old.replace("\r\n", "\n"), new.replace("\r\n", "\n")
    out = []
    for line in list(difflib.unified_diff(_lines(old), _lines(new), n=2))[2:]:
        out.append(line if line.endswith("\n") else line + "\n\\ no line break at the end\n")
    return "".join(out)


def edited(path: Path, old: str, new: str) -> tuple[str, str, str]:
    """(text before, text after, encoding). The old text must be there exactly once."""
    text, encoding = _load(path)
    # The model sees and writes plain line breaks; the file keeps its own.
    if "\r" not in old + new and (windows_lines(text) or (old not in text and "\r\n" in text)):
        old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
    if not old:
        raise Blocked("old must not be empty")
    if (n := text.count(old)) != 1:
        raise Blocked("the old text is not in the file; read the file again and copy it exactly" if n == 0
                      else f"the old text is there {n} times; include more of the lines around it")
    return text, text.replace(old, new), encoding


def whole(path: Path, content: str) -> tuple[str, str]:
    """(new contents, encoding) for a file, keeping the line breaks and encoding it already uses."""
    found = decode(path.read_bytes()) if path.exists() and path.stat().st_size <= MAX_FILE else None
    if found and windows_lines(found[0]) and "\r" not in content:
        content = content.replace("\n", "\r\n")
    return content, found[1] if found else "utf-8"


def _changes(before: str, after: str) -> dict:
    if before == after:
        raise Blocked("the file already says exactly that")
    return {"changes": diff(before, after)}


def preview_write(args, settings) -> dict:
    path = resolve(args["path"], settings, write=True)
    if path.is_dir():
        raise Blocked("that is a folder")
    seen = {"file version": version(path)}
    if not path.exists():
        return {**seen, "about": "Creates a new file."}
    found = decode(path.read_bytes()) if path.stat().st_size <= MAX_FILE else None
    if found is None:
        return {**seen, "about": f"Replaces a file that is not plain text ({path.stat().st_size:,} bytes). A copy is kept."}
    return {**seen, **_changes(found[0], whole(path, args["content"])[0])}


def preview_edit(args, settings) -> dict:
    path = resolve(args["path"], settings, write=True)
    if not path.is_file():
        raise Blocked("no such file")
    before, after, _ = edited(path, args["old"], args["new"])
    return {"file version": version(path), **_changes(before, after)}


# Copies kept when a file is replaced or deleted

def history(settings) -> list[dict]:
    """Newest first: {"saved": name in the trash, "path", "at", "why"}."""
    trash, rows = settings.data_dir / "trash", []
    try:
        lines = (trash / "index.jsonl").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue  # half a line, from a crash
        if (trash / row["saved"]).is_file():
            rows.append(row)
    return rows


def latest_copy(path: Path, settings) -> dict:
    for row in history(settings):
        if _fold(row["path"]) == _fold(str(path)):
            return row
    raise Blocked("no older copy of that file")


def preview_restore(args, settings) -> dict:
    path = resolve(args["path"], settings, write=True)
    if path.is_dir():
        raise Blocked("that is a folder")
    row = latest_copy(path, settings)
    seen = {"file version": version(path), "copy": row["saved"]}
    old = decode((settings.data_dir / "trash" / row["saved"]).read_bytes())
    now = decode(path.read_bytes()) if path.exists() else ("", "")
    if not path.exists() or old is None or now is None:
        return {**seen, "about": f"Brings back the copy from {row['at']}."}
    if now[1] != old[1]:
        note = f"The way the text is stored changes from {now[1]} to {old[1]}."
        if now[0] == old[0]:
            return {**seen, "about": note + " The words stay the same."}
        return {**seen, "changes": f"({note})\n" + diff(now[0], old[0])}
    return {**seen, **_changes(now[0], old[0])}
