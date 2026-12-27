"""Which files tools may touch, and removal of secrets from text the model will see."""

import os
import re
import sys
import unicodedata
from fnmatch import fnmatch
from pathlib import Path

SECRET_NAMES = [
    ".env*", "*.env", "*sudo_pass*", "*password*", "*passwd*", "*credential*", "*secret*",
    "*.pem", "*.key", "*.pfx", "*.p12", "*.kdbx", "*.jks", "*.keystore", "*.ppk",
    "id_rsa*", "id_ed25519*", "id_ecdsa*", ".netrc", ".npmrc", ".pypirc", ".git-credentials",
    ".ssh", ".aws", ".gnupg", ".azure", ".kube", "login data*", "cookies*", "token.*", "tokens.*",
]


class Blocked(Exception):
    """The path is off limits. The message is safe to show to the model."""


def is_secret(path: Path) -> bool:
    return any(fnmatch(part.lower(), pat) for part in path.parts for pat in SECRET_NAMES)


def _fold(text: str) -> str:
    """Windows and macOS treat Notes.txt and notes.TXT as the same file; Linux does not."""
    text = os.path.normcase(text)
    if sys.platform == "darwin":  # a Mac also treats the two ways of storing an accented letter as the same
        text = unicodedata.normalize("NFC", text)
    return text.casefold() if sys.platform in ("win32", "darwin") else text


def _inside(path: Path, folder: Path) -> bool:
    p, f = _fold(str(path)), _fold(os.path.realpath(folder))
    return p == f or p.startswith(f.rstrip("\\/") + os.sep)


def _check_windows_tricks(text: str):
    # Network and device paths are refused before touching them: opening one can leak the login hash.
    if text.replace("/", "\\").startswith("\\\\"):
        raise Blocked("network and device paths are not allowed")
    tail = os.path.splitdrive(text)[1]
    if ":" in tail:
        raise Blocked("alternate data streams are not allowed")
    if any(p not in (".", "..") and p != p.rstrip(". ") for p in re.split(r"[\\/]", tail)):
        raise Blocked("names ending in a dot or space are not allowed")


def allowed(settings) -> str:
    """The folders file tools may use, for the model. Paths in the home folder are shortened to ~."""
    home, names = Path.home(), []
    for root in settings.roots:
        inside = root != home and root.is_relative_to(home)
        names.append(os.path.join("~", root.relative_to(home)) if inside else str(root))
    return ", ".join(names)


def resolve(raw: str, settings, write: bool = False) -> Path:
    """Return the real path, following links, or raise Blocked."""
    text = os.path.expanduser(raw.strip())
    if not text or "\0" in text:
        raise Blocked("empty or invalid path")
    if sys.platform == "win32":
        _check_windows_tricks(text)
    if not os.path.isabs(text):
        text = os.path.join(settings.roots[0], text)
    path = Path(os.path.realpath(text))

    if not any(_inside(path, root) for root in settings.roots):
        raise Blocked(f"outside the folders Laxmana may use, which are: {allowed(settings)}")
    if is_secret(path) or is_secret(Path(os.path.normpath(text))):
        raise Blocked("this looks like a secrets file")
    if _inside(path, settings.data_dir):
        raise Blocked("this is Laxmana's private data")
    if write:
        if any(_inside(path, p) for p in settings.protected):
            raise Blocked("this folder is protected from changes")
        if any(_inside(Path(os.path.realpath(p)), path) for p in [*settings.roots, *settings.protected]):
            raise Blocked("this folder contains protected folders")
    return path


# Each pattern must stay fast on megabytes of unbroken text, so nothing open-ended may start at every letter.
_REDACT = [
    re.compile(r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----.*?(?:-----END [A-Z ]{0,40}PRIVATE KEY-----|\Z)", re.S),
    re.compile(r"\b(?:nvapi-|sk-|sk_|gsk_|csk-|ghp_|gho_|github_pat_|hf_|xox[abp]-|AIza|AKIA)[A-Za-z0-9_\-]{12,}"),
    re.compile(r"(?<![A-Za-z0-9_\-])eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]+"),
    re.compile(r"laxmana://pair\S*"),
]
_ASSIGN = re.compile(
    r"""(?i)((?:password|passwd|sudo_pass|api[_-]?key|secret|access[_-]?token)[\w\-]{0,64}["']?\s*[:=]\s*)(["']?)[^\s"',;]+"""
)


def redact(text: str) -> str:
    for pattern in _REDACT:  # keeps line breaks, so line numbers stay right
        text = pattern.sub(lambda m: "[REDACTED]" + "\n" * m.group().count("\n"), text)
    return _ASSIGN.sub(r"\1\2[REDACTED]", text)
