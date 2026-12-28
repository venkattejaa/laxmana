"""The models that Laxmana runs itself (engine.py): a short list to download, and model files that are already on this computer.

A download starts only when the owner presses the button. It asks huggingface.co for one exact version of each file, and the
file is used only if its SHA-256 is the one written here. The model in the chat has no tool for any of this, and no phone can do it."""

import asyncio
import hashlib
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

import httpx

from . import config
from .connect import NOT_CHAT
from .engine import NoEngine

GB = 1_000_000_000
SPARE = 2 * GB  # stays free on the disk
TRIES = 6  # in a row without getting anything


@dataclass(frozen=True)
class File:
    name: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Model:
    name: str
    about: str
    memory: int  # MB of a graphics card, or of a Mac, that hold all of it
    repo: str
    revision: str
    files: tuple[File, ...]  # the model, and the part that looks at pictures

    @property
    def size(self) -> int:
        return sum(f.size for f in self.files)


# All by Qwen, under the Apache 2.0 licence, in the form that Unsloth made for llama.cpp. From small to big.
MODELS = {
    "qwen3.5-2b": Model("Qwen 3.5 2B", "Small and quick. For older computers.", 4_000,
                        "unsloth/Qwen3.5-2B-GGUF", "f6d5376be1edb4d416d56da11e5397a961aca8ae", (
        File("Qwen3.5-2B-Q4_K_M.gguf", 1_280_835_840, "aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223"),
        File("mmproj-F16.gguf", 668_227_264, "7035e9cb8d7c6a9681d07eef9a364783e86ea4cd73faab2eabb4f43a101830c7"))),
    "qwen3.5-4b": Model("Qwen 3.5 4B", "Understands more, and still quick on most graphics cards.", 6_000,
                        "unsloth/Qwen3.5-4B-GGUF", "e87f176479d0855a907a41277aca2f8ee7a09523", (
        File("Qwen3.5-4B-Q4_K_M.gguf", 2_740_937_888, "00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4"),
        File("mmproj-F16.gguf", 672_423_616, "cd88edcf8d031894960bb0c9c5b9b7e1fea6ebee02b9f7ce925a00d12891f864"))),
    "qwen3.5-9b": Model("Qwen 3.5 9B", "The best answers of the three. For a strong graphics card, or a Mac with 24 GB or more.", 11_500,
                        "unsloth/Qwen3.5-9B-GGUF", "3885219b6810b007914f3a7950a8d1b469d598a5", (
        File("Qwen3.5-9B-Q4_K_M.gguf", 5_680_522_464, "03b74727a860a56338e042c4420bb3f04b2fec5734175f4cb9fa853daf52b7e8"),
        File("mmproj-F16.gguf", 918_166_080, "f70dc3509053962b0d0d3ee8a7eacebf5d60aa560cad78254ae8698516ae029f"))),
}
SMALL = 2 * GB  # a model file below this has about 3 billion parameters or fewer
LATER_PART = re.compile(r"-(?!00001)\d{5}-of-\d{5}$")  # llama.cpp finds the other parts of a big model by itself


def title(settings, id: str) -> str:
    if id in MODELS:
        return MODELS[id].name
    return Path(settings.own_models[id]).stem if id in settings.own_models else id


def small(settings, id: str) -> bool:
    """Too small to choose well between looking at a picture and using a tool."""
    if id in MODELS:
        return MODELS[id].files[0].size < SMALL
    try:
        return Path(settings.own_models[id]).stat().st_size < SMALL
    except (KeyError, OSError):
        return False


def best(graphics: int) -> str:
    """The biggest one that fits into the graphics card. Without one, a bigger model would answer too slowly."""
    fitting = [id for id, m in MODELS.items() if m.memory <= graphics]
    return fitting[-1] if fitting else next(iter(MODELS))


def checked_file(text: str) -> Path:
    """A model file of the owner. Raises NoEngine."""
    path = Path(text.strip().strip('"')).expanduser()
    if not path.is_absolute() or str(path).startswith(("\\\\", "//")):
        raise NoEngine("Give the whole path of a file on this computer, such as C:\\Models\\model.gguf")
    try:
        with path.open("rb") as f:
            good = path.suffix.lower() == ".gguf" and f.read(4) == b"GGUF"
    except OSError:
        raise NoEngine("There is no such file, or it can't be opened.") from None
    if not good:
        raise NoEngine("This is not a model for llama.cpp. Their files end in .gguf")
    if "mmproj" in path.name.lower() or LATER_PART.search(path.stem):
        raise NoEngine("This is only a part of a model. Choose the main file.")
    return path


class Shelf:
    """What is here, and what is on its way."""

    def __init__(self, settings, publish=lambda event: None, client=None):
        self.settings, self.publish, self.folder = settings, publish, settings.data_dir / "models"
        self.client = client or (lambda: httpx.AsyncClient(follow_redirects=True, timeout=30, headers={"User-Agent": "Laxmana",
                                                                                                          "Accept-Encoding": "identity"}))
        self.task: asyncio.Task | None = None
        self.getting, self.have, self.step, self.problem, self.failed = "", 0, "", "", ""

    def _path(self, id: str, f: File) -> Path:
        return self.folder / id / f.name

    def _part(self, id: str, f: File) -> Path:
        return self.folder / id / (f.name + ".part")

    @staticmethod
    def _size(path: Path) -> int:
        try:
            return path.stat().st_size
        except OSError:
            return 0

    def here(self, id: str) -> bool:
        """A download gets its real name only after its SHA-256 was right."""
        if id in MODELS:
            return all(self._size(self._path(id, f)) == f.size for f in MODELS[id].files)
        return id in self.settings.own_models and Path(self.settings.own_models[id]).is_file()

    def files(self, id: str) -> tuple[Path, Path | None]:
        """The model, and the file that lets it look at pictures. Raises NoEngine."""
        if not self.here(id):
            raise NoEngine(f"{title(self.settings, id)} is not on this computer any more. Press the Model button to choose another.")
        if id in MODELS:
            first, eyes = (self._path(id, f) for f in MODELS[id].files)
            return first, eyes
        path = Path(self.settings.own_models[id])
        eyes = [p for p in path.parent.glob("*.gguf") if "mmproj" in p.name.lower()]
        return path, eyes[0] if len(eyes) == 1 else None  # with more, nobody can tell which one belongs to it

    def describe(self, graphics: int | None) -> list[dict]:
        """None: nobody knows yet what the graphics card can do, so none of them is the best one."""
        fits, out = "" if graphics is None else best(graphics), []
        for id, m in MODELS.items():
            here = self.here(id)
            part = 0 if here else sum(self._size(self._path(id, f)) or self._size(self._part(id, f)) for f in m.files)
            out.append({"id": id, "name": m.name, "about": m.about, "size": m.size, "here": here, "part": part, "best": id == fits, "own": False,
                        "page": f"https://huggingface.co/{m.repo}"})
        for id, path in self.settings.own_models.items():
            out.append({"id": id, "name": Path(path).stem, "about": path, "size": self._size(Path(path)), "here": self.here(id), "part": 0,
                        "best": False, "own": True, "page": ""})
        return out

    def progress(self) -> dict | None:
        if not self.getting:
            return None
        return {"id": self.getting, "have": self.have, "size": MODELS[self.getting].size, "step": self.step}

    def nearby(self) -> list[dict]:
        """Model files that other apps or a browser already saved on this computer."""
        home, found = Path.home(), {}
        for folder, deep in ((home / ".lmstudio" / "models", True), (home / ".cache" / "lm-studio" / "models", True),
                             (home / ".cache" / "huggingface" / "hub", True), (home / "Downloads", False)):
            try:
                for p in folder.rglob("*.gguf") if deep else folder.glob("*.gguf"):
                    size = self._size(p)
                    if size > 200_000_000 and "mmproj" not in p.name.lower() and not LATER_PART.search(p.stem) and not NOT_CHAT.search(p.stem):
                        found.setdefault(p.name, {"name": p.stem, "path": str(p), "size": size})
            except OSError:
                continue
        known = set(self.settings.own_models.values())
        return [f for f in sorted(found.values(), key=lambda f: f["name"].lower()) if f["path"] not in known][:30]

    def add(self, text: str) -> str:
        """Remembers where a file of the owner is, and gives its id. The file stays where it is."""
        path, own = checked_file(text), self.settings.own_models
        for id, old in own.items():
            if old == str(path):
                return id
        base = "own-" + (re.sub(r"[^a-z0-9.]+", "-", path.stem.lower()).strip("-.")[:60] or "model")
        id = next(n for n in (base, *(f"{base}-{i}" for i in range(2, 1000))) if n not in own)
        self._keep({**own, id: str(path)})
        return id

    def _keep(self, own: dict):
        self.settings.own_models = own
        config.save(self.settings, own_models=own)
        self.publish({"type": "builtin"})

    def remove(self, id: str):
        """Deletes a download. A file of the owner is only forgotten, never deleted."""
        if id in self.settings.own_models:
            return self._keep({k: v for k, v in self.settings.own_models.items() if k != id})
        if id not in MODELS:
            raise NoEngine("There is no such model.")
        if self.getting == id:
            raise NoEngine("It is still on its way. Stop the download first.")
        for f in MODELS[id].files:
            for path in (self._path(id, f), self._part(id, f)):
                path.unlink(missing_ok=True)
        self.publish({"type": "builtin"})

    def get(self, id: str):
        """Starts a download, or goes on with one. Raises NoEngine."""
        if id not in MODELS:
            raise NoEngine("There is no such model.")
        if self.getting:
            raise NoEngine("One model at a time. Another one is still on its way.")
        self.getting, self.have, self.step, self.problem, self.failed = id, 0, "getting", "", ""
        self.task = asyncio.create_task(self._get(id))
        return self.task

    async def cancel(self):
        """What is here already stays, so that the next try goes on from there."""
        if self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    async def _get(self, id: str) -> bool:
        m, folder, ok = MODELS[id], self.folder / id, False
        try:
            folder.mkdir(parents=True, exist_ok=True)
            missing = [f for f in m.files if self._size(self._path(id, f)) != f.size]
            self.have = m.size - sum(f.size for f in missing)
            need = sum(f.size - self._size(self._part(id, f)) for f in missing)
            if missing and (free := shutil.disk_usage(folder).free) < need + SPARE:
                raise NoEngine(f"The disk has {free / GB:.0f} GB free. This model needs {(need + SPARE) / GB:.0f} GB.")
            for f in missing:
                await self._fetch(id, m, f)
            ok = True
        except NoEngine as e:
            self.problem, self.failed = str(e), id
        except OSError as e:
            self.problem, self.failed = f"The file could not be saved ({e.strerror or type(e).__name__}).", id
        finally:
            self.getting, self.step = "", ""
            self.publish({"type": "builtin"})
        return ok

    def _more(self, id: str, bytes: int, step: str = "getting"):
        size = MODELS[id].size
        before, self.have = (self.have * 100 // size, self.step), self.have + bytes
        self.step = step
        if before != (self.have * 100 // size, step):
            self.publish({"type": "builtin"})

    async def _fetch(self, id: str, m: Model, f: File):
        part, failed = self._part(id, f), 0
        if self._size(part) > f.size:
            part.unlink()
        have = self._size(part)
        self._more(id, have)
        while have < f.size:
            before = have
            try:
                async with self.client() as c, c.stream("GET", f"https://huggingface.co/{m.repo}/resolve/{m.revision}/{f.name}",
                                                        headers={"Range": f"bytes={have}-"} if have else {}) as r:
                    if 400 <= r.status_code < 500 and r.status_code not in (408, 429):
                        raise NoEngine(f"huggingface.co does not give out this file now ({r.status_code}). Try again later.")
                    r.raise_for_status()
                    if have and r.status_code != 206:  # it starts from the beginning
                        self._more(id, -have)
                        before = have = 0
                    with part.open("ab" if have else "wb") as out:
                        async for piece in r.aiter_bytes():  # as it comes, so that nothing is lost when the connection breaks
                            if have + len(piece) > f.size:
                                raise NoEngine("The file is bigger than it should be, so it was not used.")
                            await asyncio.to_thread(out.write, piece)
                            have += len(piece)
                            self._more(id, len(piece))
            except httpx.HTTPError:
                pass  # the connection broke. What is here stays
            if have < f.size:
                failed = 0 if have > before else failed + 1
                if failed >= TRIES:
                    raise NoEngine("The connection to huggingface.co does not hold. Press the button again later, and it goes on where it stopped.")
                self._more(id, 0, "waiting")
                await asyncio.sleep(min(2 ** failed, 30))
        self._more(id, 0, "checking")
        if await asyncio.to_thread(self._sha256, part) != f.sha256:
            part.unlink()
            raise NoEngine("The file is not the one it should be, so it was deleted. Try again.")
        part.replace(self._path(id, f))

    @staticmethod
    def _sha256(path: Path) -> str:
        with path.open("rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()
