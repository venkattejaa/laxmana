"""API keys live in the system password store, not in files.

That is Credential Manager on Windows, Keychain on macOS and Secret Service (GNOME/KDE) on Linux.
On a computer without one, set the key as an environment variable instead.
"""

import os
import re
from pathlib import Path

import keyring
import keyring.errors

SERVICE = "Laxmana"


def get(name: str) -> str | None:
    try:
        saved = keyring.get_password(SERVICE, name)
    except keyring.errors.KeyringError:
        saved = None
    return saved or os.environ.get(name)


def save(name: str, value: str):
    try:
        keyring.set_password(SERVICE, name, value)
    except keyring.errors.KeyringError:
        raise RuntimeError(f"This computer has no password store to keep the key in. Set {name} as an environment "
                           "variable and start Laxmana again.") from None


def forget(name: str):
    try:
        keyring.delete_password(SERVICE, name)
    except keyring.errors.KeyringError:
        pass  # it was not there


def import_env(path: Path, wanted) -> list[str]:
    """Copy the keys whose names are wanted out of an old .env. Returns names only; values are never printed."""
    saved = []
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        m = re.match(r"\s*(?:export\s+)?(\w+)\s*=\s*(.*?)\s*$", line)
        if m and wanted(m.group(1)):
            value = m.group(2).strip("\"'")
            if value:
                keyring.set_password(SERVICE, m.group(1), value)
                saved.append(m.group(1))
    return saved
