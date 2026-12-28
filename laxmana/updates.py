"""Finds out whether there is a newer Laxmana, and fetches it when the owner says so.

Once a day it asks GitHub for the newest release. It says nothing about you or this computer, and can be turned off in About.
A new version is only installed if packaging/sign_release.py signed it on the maintainer's computer. So somebody who takes over
the GitHub account can announce a version, but Laxmana won't install it. The model has no tool for any of this, and no phone can."""

import asyncio
import base64
import contextlib
import hashlib
import json
import re
import sys
from pathlib import Path

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import __version__

FEED = "https://api.github.com/repos/venkattejaa/laxmana/releases/latest"
PAGE = "https://github.com/venkattejaa/laxmana/releases/latest"
KEY = "X7pFihmROeLYoXbagDUtOoBlFuvkrwU+yB1LgmL3gaM="  # who may sign. The other half is only on the maintainer's computer (packaging/sign_release.py)
SIGNED = "laxmana-update.json"
SYSTEM = {"win32": "windows", "darwin": "mac"}.get(sys.platform, "")
FIRST, AGAIN = 20, 24 * 3600  # seconds after the start, and from then on
STUCK = 180  # seconds. The new version ends this program long before that
LARGEST = 500_000_000


class NoUpdate(RuntimeError):
    """The message is for the owner."""


def numbers(version: str) -> tuple[int, ...]:
    """0.10.2 is newer than 0.9.9. Raises ValueError."""
    if not re.fullmatch(r"v?\d{1,4}\.\d{1,4}\.\d{1,4}", version):
        raise ValueError(f"not a version: {version[:40]}")
    return tuple(int(n) for n in version.lstrip("v").split("."))


def newer(version: str) -> bool:
    return numbers(version) > numbers(__version__)


def version_before(file: Path, used: bool = False) -> str:
    """The version that ran here last time, if it was an older one. The file then holds this version. used: Laxmana has worked here
    before. Until 0.3.1 there was no such file."""
    before = "an older version" if used and not file.exists() else ""
    with contextlib.suppress(OSError, ValueError):  # the first start, or somebody changed the file
        said = file.read_text(encoding="utf-8").strip()
        before = said if numbers(__version__) > numbers(said) else ""
    with contextlib.suppress(OSError):
        file.write_text(__version__, encoding="utf-8")
    return before


def opened(text: bytes, key: str) -> dict:
    """What was signed: {"version", "files": {"windows": {"name", "size", "sha256"}, …}}. Everything in it is checked here."""
    try:
        outer = json.loads(text)
        inner = base64.b64decode(outer["signed"], validate=True)
        Ed25519PublicKey.from_public_bytes(base64.b64decode(key, validate=True)).verify(base64.b64decode(outer["signature"], validate=True), inner)
        what = json.loads(inner)
        numbers(what["version"])
        for f in what["files"].values():
            good = (re.fullmatch(r"[\w.\-]{1,100}", f["name"]) and not f["name"].startswith(".")
                    and re.fullmatch(r"[0-9a-f]{64}", f["sha256"]) and type(f["size"]) is int and 0 < f["size"] <= LARGEST)
            if not good:
                raise ValueError("a file is described wrongly")
        return what
    except InvalidSignature:
        raise NoUpdate("The new version is not signed by Laxmana's maintainer, so it was not installed.") from None
    except (ValueError, KeyError, TypeError, AttributeError):
        raise NoUpdate("The new version is not described the way it should be, so it was not installed.") from None


class Updates:
    def __init__(self, folder: Path, publish, wanted: bool = True, hand_over=None, client=None):
        """await hand_over(path) lets Laxmana.exe or Laxmana.app install the file. Without it (started from the source) there is only the news."""
        self.folder, self.publish, self.wanted, self.hand_over = folder, publish, wanted, hand_over
        self.client = client or (lambda: httpx.AsyncClient(follow_redirects=True, timeout=30, headers={"User-Agent": "Laxmana"}))
        self.version = self.notes = self.problem = self.before = ""  # before: the one that ran until the last update
        self.assets: dict[str, str] = {}
        self.done: int | None = None  # percent, while it is fetched
        self.ready, self.watch = False, None  # handed over, and who looks whether that helped
        self.lock = asyncio.Lock()

    def describe(self) -> dict:
        return {"now": __version__, "before": self.before, "newest": self.version, "notes": self.notes, "page": PAGE, "automatic": self.wanted, "problem": self.problem,
                "can_install": bool(self.version and self.hand_over and KEY and SYSTEM and SIGNED in self.assets),
                "percent": self.done, "installing": self.ready}

    def _tell(self):
        self.publish({"type": "update"})

    async def run(self):
        await asyncio.sleep(FIRST)
        while True:
            if not self.lock.locked() and not self.ready:
                self._tidy()  # this version came from there, and the file is large
            if self.wanted:
                with contextlib.suppress(NoUpdate):  # no network now is no news. The owner sees problems only after asking
                    await self.look()
            await asyncio.sleep(AGAIN)

    def _tidy(self):
        with contextlib.suppress(OSError):  # not there, or the installer is still at work
            for old in self.folder.iterdir():  # only ever filled by _fetch
                old.unlink()

    async def look(self):
        """Asks GitHub. Raises NoUpdate if that did not work."""
        try:
            async with self.client() as c:
                r = await c.get(FEED, headers={"Accept": "application/vnd.github+json"})
                r.raise_for_status()
                found = r.json()
            version = found["tag_name"].lstrip("v")
            is_new = newer(version)
            assets = {a["name"]: a["browser_download_url"] for a in found["assets"]}
        except httpx.HTTPError:
            raise NoUpdate("GitHub could not be reached. Try again later.") from None
        except (ValueError, KeyError, TypeError, AttributeError):
            raise NoUpdate("GitHub's answer could not be read. Try again later.") from None
        before = self.version
        self.version, self.assets, self.problem = (version, assets, "") if is_new else ("", {}, "")
        self.notes = str(found.get("body") or "")[:20_000] if is_new else ""
        if self.version != before:
            self._tell()

    async def install(self, version: str):
        """The owner pressed the button for exactly this version."""
        if self.lock.locked() or self.ready:
            raise NoUpdate("The update is already on its way.")
        if version != self.version or not self.describe()["can_install"]:
            raise NoUpdate("This version can't be installed from here. Get it from the download page.")
        async with self.lock:
            self.problem, self.done = "", 0
            self._tell()
            try:
                path = await self._fetch(version)
                self.ready = True
                self._tell()
                await self.hand_over(path)
                self.watch = asyncio.create_task(self._still_here())
            except NoUpdate as e:
                self.problem = str(e)
                raise
            except (httpx.HTTPError, OSError):
                self.ready = False
                self.problem = "The download did not work. Nothing was changed. Try again later."
                raise NoUpdate(self.problem) from None
            finally:
                self.done = None
                self._tell()

    async def _still_here(self):
        """The installer did not do its work. Say so, and let the owner try again, instead of "ready" forever."""
        await asyncio.sleep(STUCK)
        self.ready, self.problem = False, "The update did not start, so nothing was changed. Try again, or get it from the download page."
        self._tell()

    async def _fetch(self, version: str) -> Path:
        async with self.client() as c:
            about = opened(await self._small(c, self.assets[SIGNED]), KEY)
            # The signature covers the version, so an old one with a known hole can't come back under a new name.
            if about["version"] != version or not newer(about["version"]):
                raise NoUpdate("The signed version is not the one that was announced, so it was not installed.")
            file = about["files"].get(SYSTEM)
            if not file or file["name"] not in self.assets:
                raise NoUpdate("This version has no file for your system yet.")
            self.folder.mkdir(parents=True, exist_ok=True)
            for old in self.folder.iterdir():  # only ever filled by this function
                old.unlink()
            path, part = self.folder / file["name"], self.folder / "fetching"
            size, digest = 0, hashlib.sha256()
            async with c.stream("GET", self.assets[file["name"]]) as r:
                r.raise_for_status()
                with part.open("wb") as out:
                    async for piece in r.aiter_bytes(1 << 18):
                        size += len(piece)
                        if size > file["size"]:
                            break
                        digest.update(piece)
                        await asyncio.to_thread(out.write, piece)
                        if (now := size * 100 // file["size"]) != self.done:
                            self.done = now
                            self._tell()
        if size != file["size"] or digest.hexdigest() != file["sha256"]:
            part.unlink()
            raise NoUpdate("The download is not the signed file, so it was not installed.")
        part.replace(path)
        return path

    @staticmethod
    async def _small(c: httpx.AsyncClient, url: str) -> bytes:
        data = b""
        async with c.stream("GET", url) as r:
            r.raise_for_status()
            async for piece in r.aiter_bytes():
                data += piece
                if len(data) > 20_000:
                    raise NoUpdate("The new version is not described the way it should be, so it was not installed.")
        return data
