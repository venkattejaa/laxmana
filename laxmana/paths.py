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
# Programs run or trust these by themselves, so a change here could act later, without any question.
RUN_BY_THEMSELVES = [".git", ".hg", ".svn", ".vscode", ".idea", ".envrc", "windowspowershell", "*profile.ps1", "desktop.ini", "autorun.inf",
                     "*.lnk", "*.url", "*.scf", "*.library-ms", "*.search-ms", "*.desktop", "*.webloc", "*.command"]
DEVICES = re.compile(r"(con|prn|aux|nul|conin\$|conout\$|(com|lpt)[0-9\u00b9\u00b2\u00b3])\s*(\..*)?", re.I)


class Blocked(Exception):
    """The path is off limits. The message is safe to show to the model."""


def is_secret(path: Path) -> bool:
    return any(fnmatch(part.lower(), pat) for part in path.parts for pat in SECRET_NAMES)


def runs_by_itself(path: Path, settings) -> bool:
    if any(fnmatch(part.lower(), pat) for part in path.parts for pat in RUN_BY_THEMSELVES):
        return True
    # PowerShell loads its profile and modules from here. Deeper down, a folder with this name is an ordinary one.
    return any(_inside(path, root / "PowerShell") for root in settings.roots)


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
    if any(DEVICES.fullmatch(p) for p in re.split(r"[\\/]", tail)):
        raise Blocked("this name belongs to a device of Windows")


def allowed(settings) -> str:
    """The folders file tools may use, for the model. Paths in the home folder are shortened to ~."""
    home, names = Path.home(), []
    for root in settings.roots:
        inside = root != home and root.is_relative_to(home)
        names.append(os.path.join("~", root.relative_to(home)) if inside else str(root))
    return ", ".join(names)


def _from_a_root(text: str, settings) -> str:
    """"Documents/x" means the allowed folder called Documents, unless the first allowed folder has a Documents in it. One rule for
    reading and writing, or the two would mean different files."""
    first, *rest = Path(text).parts or (".",)
    if not os.path.lexists(os.path.join(settings.roots[0], first)):
        for root in settings.roots:
            if root.name.lower() == first.lower():
                return os.path.join(root, *rest)
    return os.path.join(settings.roots[0], text)


def exact(raw: str, settings) -> str:
    """For the card that asks the user, and for what runs after a yes. "Documents/x" can be understood in two ways, so it gets its whole path."""
    text = os.path.expanduser(raw.strip())
    if not text or "\0" in text or os.path.isabs(text):
        return raw
    found = _from_a_root(text, settings)
    return raw if found == os.path.join(settings.roots[0], text) else os.path.normpath(found)


def resolve(raw: str, settings, write: bool = False) -> Path:
    """Return the real path, following links, or raise Blocked."""
    text = os.path.expanduser(raw.strip())
    if not text or "\0" in text:
        raise Blocked("empty or invalid path")
    if sys.platform == "win32":
        _check_windows_tricks(text)
    if not os.path.isabs(text):
        text = _from_a_root(text, settings)
    path = Path(os.path.realpath(text))

    if not any(_inside(path, root) for root in settings.roots):
        name = re.split(r"[\\/]", text.rstrip("\\/"))[-1]
        raise Blocked(f"outside the folders Laxmana may use, which are: {allowed(settings)}"
                      + (f". To put it into the first of these, give the path as: {name}" if write and name.strip(".~") else ""))
    if is_secret(path) or is_secret(Path(os.path.normpath(text))):
        raise Blocked("this looks like a secrets file")
    if _inside(path, settings.data_dir):
        raise Blocked("this is Laxmana's private data")
    if write:
        if any(_inside(path, p) for p in settings.protected):
            raise Blocked("this folder is protected from changes")
        if runs_by_itself(path, settings) or runs_by_itself(Path(os.path.normpath(text)), settings):
            raise Blocked("programs run or trust this file by themselves, so the user has to change it")
        if any(_inside(Path(os.path.realpath(p)), path) for p in [*settings.roots, *settings.protected]):
            raise Blocked("this folder contains protected folders")
    return path


# Each pattern must stay fast on megabytes of unbroken text, so nothing open-ended may start at every letter.
_REDACT = [
    re.compile(r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----.*?(?:-----END [A-Z ]{0,40}PRIVATE KEY-----|\Z)", re.S),
    re.compile(r"\b(?:nvapi-|sk-|sk_|gsk_|csk-|gh[opsur]_|github_pat_|glpat-|npm_|pypi-|hf_|xox[abeprs]-|xapp-|AIza|AKIA|ASIA)[A-Za-z0-9_\-]{12,}"),
    re.compile(r"\b(?:SG|ya29)\.[A-Za-z0-9_\-.]{20,}"),
    re.compile(r"(?<![A-Za-z0-9_\-])eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]+"),
    re.compile(r"laxmana://pair\S*"),
    re.compile(r"(?<=://)[^\s/:@\"'<>]{0,64}:[^\s/@\"'<>]{1,200}(?=@)"),  # https://name:password@host
    re.compile(r"(?i)\bbearer\s{1,5}[A-Za-z0-9+/_\-.=~]{16,}"),
    re.compile(r"(?i)\bauthorization[\"']?\s{0,5}[:=]\s{0,5}[\"']?(?:basic|bearer|token|digest)\s{1,5}[^\s\"']{6,}"),
]
# After a name like these comes a secret: up to the closing quote, or one word.
_ASSIGN = re.compile(
    r"""(?i)((?:password|passwd|passphrase|(?<![a-z])pwd|sudo_pass|[_-]pass(?![a-z])|(?:api|private)[_-]?key|secret|"""
    r"""(?:access|auth|session|refresh|bot)[_-]?token)[\w\-]{0,64}(?:["']?\s{0,9}[:=]\s{0,9}|>))(?:(["'])[^"'\n]{1,500}(?=["'])|(["']?)[^\s"',;<]+)"""
)
_TOLD = re.compile(r"(?i)\b((?:password|passphrase|passcode) is:? )(?!(?:not|required|wrong|incorrect|correct|invalid|set|empty|too|an?|the|in|at|only|"
                   r"also|now|needed|optional|stored|saved|hidden|missing|expired|weak|strong|never|always)\b)\S+")


def redact(text: str) -> str:
    for pattern in _REDACT:  # keeps line breaks, so line numbers stay right
        text = pattern.sub(lambda m: "[REDACTED]" + "\n" * m.group().count("\n"), text)
    text = _ASSIGN.sub(lambda m: m[1] + (m[2] or m[3] or "") + "[REDACTED]", text)
    return _TOLD.sub(r"\1[REDACTED]", text)
