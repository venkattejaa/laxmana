"""Settings. Optional overrides live in data/config.json. No secrets belong in that file."""

import getpass
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from . import services

PROJECT_DIR = Path(__file__).resolve().parent.parent


def documents_folder() -> Path:
    """Windows often moves this folder into OneDrive. Linux can rename it, often in the user's language. Both record where it is."""
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
                found = Path(os.path.expandvars(winreg.QueryValueEx(key, "Personal")[0]))
            if found.is_absolute() and not str(found).startswith("\\\\"):  # file tools never use network folders
                return found
        except OSError:
            pass
    try:
        text = (Path.home() / ".config" / "user-dirs.dirs").read_text(encoding="utf-8")
        if m := re.search(r'^XDG_DOCUMENTS_DIR="\$HOME/([^"]+)"', text, re.M):
            return Path.home() / m.group(1)
    except OSError:
        pass
    return Path.home() / "Documents"


DOCUMENTS = documents_folder()
PROVIDERS = ("fake", "builtin", "local", *services.SERVICES)


@dataclass
class Settings:
    data_dir: Path = PROJECT_DIR / "data"
    # File tools only work inside these folders.
    roots: list[Path] = field(default_factory=lambda: [DOCUMENTS])
    # File tools may never write or delete here, even with approval.
    protected: list[Path] = field(default_factory=lambda: [PROJECT_DIR, DOCUMENTS / "LEO-LFM"])
    owner: str = field(default_factory=getpass.getuser)  # what Laxmana calls you
    instructions: str = ""  # standing instructions, edited on the laptop page and never by the model
    provider: str = "fake"  # fake | builtin (run by Laxmana itself) | local (by another app) | the id of a cloud service, such as nvidia
    model: str = services.SERVICES["nvidia"].asks
    nvidia_url: str = "https://integrate.api.nvidia.com/v1"
    local_url: str = "http://127.0.0.1:8000/v1"
    local_model: str = "auto"
    builtin_model: str = ""  # an id from models.py or own_models
    own_models: dict[str, str] = field(default_factory=dict)  # model files the user already had: id -> path
    # Who answers when the model above can't: {"provider", "model", "url" for this computer}, in this order.
    backups: list[dict] = field(default_factory=list)
    keys: dict[str, list[str]] = field(default_factory=dict)  # service -> names of more keys in the password store
    services: dict[str, str] = field(default_factory=dict)  # services the user added: id -> address
    # Who turns speech into text, and who reads answers aloud: {"provider", "model", "url" for this computer, and "language"
    # or "voice"}. Empty means that nobody listens, and that a voice installed on this computer reads.
    listen: dict = field(default_factory=dict)
    speak: dict = field(default_factory=dict)
    approval_seconds: int = 120
    command_seconds: int = 120
    # The big Nemotron model can think for minutes; the old Jarvis used these same limits.
    model_seconds: int = 1200
    max_tokens: int = 32768  # the longest answer. Services other than NVIDIA get at most 8192
    context_tokens: int = 128_000  # how much a cloud model can take in and write together
    local_context_tokens: int = 8192  # used only if the server on this computer doesn't say
    phone_access: bool = False  # turned on and off with the Phone button on the laptop page
    phone_address: str = ""  # empty means this computer's address on its main network, also when that changes
    check_updates: bool = True  # ask GitHub once a day for the newest version, see updates.py
    port: int = 47800
    lan_port: int = 47801


def load(data_dir: Path | None = None) -> Settings:
    s = Settings()
    if data_dir:
        s.data_dir = data_dir
    s.data_dir.mkdir(parents=True, exist_ok=True)
    s.data_dir.chmod(0o700)  # private on Linux and macOS; Windows uses the folder's own permissions
    path = s.data_dir / "config.json"
    if path.exists():
        for key, value in json.loads(path.read_text(encoding="utf-8")).items():
            if key == "data_dir" or not hasattr(s, key):
                raise ValueError(f"unknown setting in {path}: {key}")
            if key == "roots":
                value = [Path(v) for v in value]
            if key == "protected":  # may add folders, never remove the built-in ones
                value = s.protected + [Path(v) for v in value]
            setattr(s, key, value)
    if s.provider not in ("fake", "builtin", "local", *services.everything(s)):
        raise ValueError(f"unknown provider: {s.provider}")
    return s


def save(settings: Settings, **values):
    """Change these values in config.json and keep the rest."""
    path = settings.data_dir / "config.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data.update(values)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
