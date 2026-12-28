"""Fetches llama.cpp, the program that runs models inside Laxmana (laxmana/engine.py). The installers have it already. If you start
Laxmana from the source, run this once:

    uv run python packaging/llama.py

It comes from llama.cpp's own releases on GitHub, always this one version, and only if its SHA-256 is the one written here. It goes
into the folder llama/ of the project. Only the server, its libraries and its licence are kept."""

import hashlib
import io
import os
import platform
import shutil
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

VERSION = "b13368"  # the same as v1.2.0
PAGE = "https://github.com/ggml-org/llama.cpp/releases/download/"
# With Vulkan, it uses the graphics cards of NVIDIA, AMD and Intel, and the processor if there is none. On a Mac it uses Metal.
FILES = {
    ("win32", "x64"): ("bin-win-vulkan-x64.zip", "77549767d85ad0fa04d8c5823394baad7b24ee032e2f444b065c65d51e125a07"),
    ("darwin", "arm64"): ("bin-macos-arm64.tar.gz", "615d610946ca893197d29d6fe4fced29db4a65aafc06c6883617902cdf8b066c"),
    ("linux", "x64"): ("bin-ubuntu-vulkan-x64.tar.gz", "cf3808175fe69d93f2b5283a9585638603cb61a7b4e6bb7e03fc2f8994ebddd5"),
}
TARGET = Path(__file__).resolve().parent.parent / "llama"


def wanted(name: str) -> bool:
    return name in ("llama-server", "llama-server.exe") or name.endswith((".dll", ".dylib")) or ".so" in name or name.startswith("LICENSE")


def unpack(name: str, data: bytes, folder: Path):
    """Only the last part of each name counts, so nothing can land outside the folder."""
    if name.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for i in z.infolist():
                file = i.filename.replace("\\", "/").rpartition("/")[2]
                if file and wanted(file):
                    (folder / file).write_bytes(z.read(i))
        return
    with tarfile.open(fileobj=io.BytesIO(data)) as t:
        for m in t:
            file = m.name.rpartition("/")[2]
            if not wanted(file):
                continue
            if m.issym():  # libllama.so -> libllama.so.0
                (folder / file).symlink_to(m.linkname.rpartition("/")[2])
            elif m.isfile():
                (folder / file).write_bytes(t.extractfile(m).read())
                (folder / file).chmod(0o755)


def fetch(target: Path = TARGET):
    mark = target / "VERSION"
    if mark.is_file() and mark.read_text() == VERSION:
        return print(f"llama.cpp {VERSION} is already in {target}")
    if target.exists() and not mark.is_file():
        raise SystemExit(f"{target} exists, but this program did not make it. Move it away first.")
    kind = (sys.platform, {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(platform.machine().lower(), ""))
    if kind not in FILES:
        raise SystemExit(f"There is no llama.cpp for this computer here ({' '.join(kind)}). Use Ollama, or a model in the cloud.")
    name, sha256 = FILES[kind]
    print(f"Getting llama.cpp {VERSION} from github.com ...", flush=True)
    with urllib.request.urlopen(f"{PAGE}{VERSION}/llama-{VERSION}-{name}", timeout=60) as r:
        data = r.read()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise SystemExit("The file is not the one it should be, so it was not used.")
    new = target.with_name(target.name + ".new")
    shutil.rmtree(new, ignore_errors=True)
    new.mkdir(parents=True)
    unpack(name, data, new)
    if not (new / ("llama-server.exe" if sys.platform == "win32" else "llama-server")).is_file():
        raise SystemExit("The server is not in the file. Nothing was changed.")
    (new / "VERSION").write_text(VERSION)
    if target.exists():
        shutil.rmtree(target)
    os.replace(new, target)
    size = sum(f.stat().st_size for f in target.iterdir() if not f.is_symlink())
    print(f"llama.cpp {VERSION} is in {target} ({size / 1e6:.0f} MB)")


if __name__ == "__main__":
    fetch(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else TARGET)
