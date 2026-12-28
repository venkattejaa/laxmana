"""Updates: only newer ones, only signed ones, only when the owner says so. GitHub is played by a stand-in."""

import asyncio
import base64
import hashlib
import importlib.util
import json
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from laxmana import __version__, config, updates
from laxmana.updates import NoUpdate, Updates
from test_server import bearer, pair, server  # noqa: F401

MINE = Ed25519PrivateKey.generate()
FILE = b"a new Laxmana " * 60_000


def signed(what: dict | bytes, key=MINE) -> bytes:
    inner = what if isinstance(what, bytes) else json.dumps(what).encode()
    return json.dumps({"signed": base64.b64encode(inner).decode(), "signature": base64.b64encode(key.sign(inner)).decode()}).encode()


def about(version="99.0.0", data=FILE, **changes) -> dict:
    return {"version": version, "files": {"windows": {"name": "Laxmana-Setup.exe", "size": len(data),
                                                      "sha256": hashlib.sha256(data).hexdigest(), **changes}}}


class GitHub:
    def __init__(self, tag="v99.0.0", manifest=None, file=FILE, down=False, extra=None):
        self.tag, self.manifest, self.file, self.down, self.asked = tag, signed(about()) if manifest is None else manifest, file, down, []
        self.extra = extra or {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(str(request.url))
        if self.down:
            raise httpx.ConnectError("no network")
        if str(request.url) == updates.FEED:
            assets = [{"name": n, "browser_download_url": f"https://github.com/x/{n}"} for n in (updates.SIGNED, "Laxmana-Setup.exe")]
            return httpx.Response(200, json={"tag_name": self.tag, "body": "- Better", "assets": assets, **self.extra})
        return httpx.Response(200, content=self.manifest if request.url.path.endswith(".json") else self.file)


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setattr(updates, "KEY", base64.b64encode(MINE.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode())
    monkeypatch.setattr(updates, "SYSTEM", "windows")

    def one(github, launcher=True):
        async def hand_over(path):
            u.given.append(path)
        u = Updates(tmp_path / "updates", lambda e: u.events.append(e), True, hand_over if launcher else None,
                    lambda: httpx.AsyncClient(transport=httpx.MockTransport(github)))
        u.events, u.given = [], []
        return u
    return one


def look(u):
    asyncio.run(u.look())


def install(u, version="99.0.0"):
    async def both():
        await u.look()
        await u.install(version)
    asyncio.run(both())


def test_versions_are_compared_as_numbers():
    assert updates.numbers("0.10.0") > updates.numbers("0.9.9") and updates.numbers("v1.0.0") == (1, 0, 0)
    for bad in ("", "1.0", "1.0.0-beta", "1.0.0\n", "99999.0.0", "1.0.0/../x"):
        with pytest.raises(ValueError):
            updates.numbers(bad)


def test_the_first_start_after_an_update_is_noticed_once(tmp_path):
    file = tmp_path / "version.txt"
    assert updates.version_before(file) == "" and file.read_text("utf-8") == __version__  # a new computer has no news
    for old, seen in (("0.0.9", "0.0.9"), (__version__, ""), ("99.0.0", ""), ("<b>0.0.1</b>", ""), ("", "")):
        file.write_text(old, encoding="utf-8")
        assert updates.version_before(file) == seen and updates.version_before(file) == ""
    file.unlink()  # 0.3.1 and older did not write it
    assert updates.version_before(file, used=True) == "an older version" and updates.version_before(file, used=True) == ""
    file.write_bytes(b"\xff\xfe\x00")
    assert updates.version_before(file) == "" and file.read_text("utf-8") == __version__


def test_a_newer_version_is_announced_and_installed(make):
    github = GitHub()
    u = make(github)
    look(u)
    seen = u.describe()
    assert (seen["newest"], seen["notes"], seen["can_install"]) == ("99.0.0", "- Better", True) and u.events == [{"type": "update"}]
    assert len(github.asked) == 1, "only asking must not download anything"
    install(u)
    assert u.given[0].read_bytes() == FILE and u.given[0].name == "Laxmana-Setup.exe"
    assert u.describe()["installing"] and u.describe()["percent"] is None
    with pytest.raises(NoUpdate, match="already"):
        install(u)
    assert len(u.given) == 1


def test_an_installer_that_does_nothing_does_not_block_the_next_try(make, monkeypatch):
    monkeypatch.setattr(updates, "STUCK", 0.01)
    u = make(GitHub())

    async def twice():
        await u.look()
        await u.install("99.0.0")
        assert u.describe()["installing"] and not u.problem
        await u.watch
        seen = u.describe()
        assert not seen["installing"] and "did not start" in seen["problem"] and seen["can_install"]
        await u.install("99.0.0")
        assert not u.problem
    asyncio.run(twice())
    assert len(u.given) == 2


@pytest.mark.parametrize("tag", [f"v{__version__}", "v0.0.1"])
def test_the_same_or_an_older_version_is_no_news(make, tag):
    u = make(GitHub(tag))
    look(u)
    assert u.describe()["newest"] == "" and not u.describe()["can_install"] and not u.events


@pytest.mark.parametrize("name, github", {
    "signed by somebody else": GitHub(manifest=signed(about(), Ed25519PrivateKey.generate())),
    "changed after signing": GitHub(manifest=signed(about()).replace(b'"signed": "e', b'"signed": "f')),
    "not signed": GitHub(manifest=json.dumps(about()).encode()),
    "no answer": GitHub(manifest=b""),
    "a list": GitHub(manifest=signed([])),
    "an old version under a new name": GitHub(manifest=signed(about("0.2.0"))),
    "another new version": GitHub(manifest=signed(about("98.0.0"))),
    "a name with a path": GitHub(manifest=signed(about(name="..\\..\\evil.exe"))),
    "a size that is not a number": GitHub(manifest=signed(about(size=True))),
    "huge": GitHub(manifest=signed(about(size=10**12))),
    "a huge description": GitHub(manifest=b" " * 30_000),
    "no file for this system": GitHub(manifest=signed({"version": "99.0.0", "files": {}})),
    "another file": GitHub(file=FILE[:-1] + b"!"),
    "a longer file": GitHub(file=FILE + b"!"),
    "a shorter file": GitHub(file=FILE[:-1]),
}.items())
def test_nothing_else_is_ever_installed(make, name, github):
    u = make(github)
    with pytest.raises(NoUpdate):
        install(u)
    assert not u.given and u.problem and not u.describe()["installing"], name
    left = [f.name for f in u.folder.iterdir()] if u.folder.exists() else []
    assert left == [], name


def test_after_a_failed_download_it_can_be_tried_again(make):
    github = GitHub(file=b"broken")
    u = make(github)
    with pytest.raises(NoUpdate):
        install(u)
    github.file = FILE
    install(u)
    assert len(u.given) == 1 and u.problem == ""


def test_only_the_announced_version_can_be_chosen(make):
    u = make(GitHub())
    for version in ("98.0.0", "", "99.0.1"):
        with pytest.raises(NoUpdate, match="download page"):
            install(u, version)
    assert not u.given


def test_from_the_source_or_without_a_key_there_is_only_the_news(make, monkeypatch):
    u = make(GitHub(), launcher=False)
    look(u)
    assert u.describe()["newest"] == "99.0.0" and not u.describe()["can_install"]
    with pytest.raises(NoUpdate):
        install(u)
    monkeypatch.setattr(updates, "KEY", "")
    u = make(GitHub())
    with pytest.raises(NoUpdate):
        install(u)
    assert not u.given


@pytest.mark.parametrize("github", [GitHub(down=True), GitHub(tag="nightly"), GitHub(extra={"assets": None}), GitHub(extra={"tag_name": 5})])
def test_strange_answers_are_a_clear_problem(make, github):
    with pytest.raises(NoUpdate, match="again later"):
        look(make(github))


def test_the_file_of_an_update_does_not_stay_behind(make, monkeypatch):
    monkeypatch.setattr(updates, "FIRST", 0)
    u = make(GitHub())
    u.folder.mkdir()
    (u.folder / "Laxmana-0.0.9-Windows-Setup.exe").write_bytes(FILE)

    async def work():
        task = asyncio.create_task(u.run())
        while not u.version:
            await asyncio.sleep(0.01)
        assert not list(u.folder.iterdir())
        task.cancel()
    asyncio.run(asyncio.wait_for(work(), 10))


def test_the_daily_look_can_be_turned_off(make, monkeypatch):
    monkeypatch.setattr(updates, "FIRST", 0)
    monkeypatch.setattr(updates, "AGAIN", 0.01)

    async def some_days(u):
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(u.run(), 0.3)
    github = GitHub(down=True)
    asyncio.run(some_days(make(github)))
    assert len(github.asked) > 1, "one day without a network must not be the last"
    github = GitHub()
    u = make(github)
    u.wanted = False
    asyncio.run(some_days(u))
    assert github.asked == []


def test_only_the_owner_reaches_it(server, make):  # noqa: F811
    state, app, client = server
    state.updates = make(GitHub())
    me, phone = bearer(state.owner_token), bearer(pair(state, client))
    calls = [("GET", "/api/update", None), ("POST", "/api/update/look", None), ("POST", "/api/update/automatic", {"on": False}),
             ("POST", "/api/update/install", {"version": "99.0.0"})]
    for method, path, body in calls:
        assert client.request(method, path, json=body, headers=phone).status_code == 403, path
    assert state.updates.wanted and not state.updates.given
    assert client.post("/api/update/look", headers=me).json()["newest"] == "99.0.0"
    assert client.post("/api/update/automatic", json={"on": False}, headers=me).json()["automatic"] is False
    assert config.load(state.settings.data_dir).check_updates is False
    assert client.post("/api/update/install", json={"version": "1.0.0"}, headers=me).status_code == 409
    state.turns["main"] = None  # an answer is being written
    assert "wait" in client.post("/api/update/install", json={"version": "99.0.0"}, headers=me).json()["detail"]
    state.turns.clear()
    assert client.post("/api/update/install", json={"version": "99.0.0"}, headers=me).json()["installing"]
    assert len(state.updates.given) == 1
    assert not any("update" in name for name in state.gate.tools()), "the model must have no tool for this"


def packaging(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parent.parent / "packaging" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_what_the_maintainer_signs_is_what_laxmana_accepts(tmp_path, make, monkeypatch):
    """From the files of a release to the installed file, with the real scripts and a key that is only for this test."""
    (tmp_path / "laxmana-windows").mkdir()
    (tmp_path / "laxmana-windows" / "Laxmana-99.0.0-Windows-Setup.exe").write_bytes(FILE)
    (tmp_path / "laxmana-windows" / "notes.txt").write_text("not for anybody")
    files = packaging("describe").describe(tmp_path)
    assert list(files) == ["windows"]
    sign = packaging("sign_release")
    text = sign.signed(files, "99.0.0", MINE).encode()
    assert updates.opened(text, sign.public(MINE)) == {"version": "99.0.0", "files": files}
    name = files["windows"]["name"]
    github = GitHub(manifest=text, extra={"assets": [{"name": n, "browser_download_url": f"https://github.com/x/{n}"} for n in (updates.SIGNED, name)]})
    u = make(github)
    install(u)
    assert u.given[0].name == name and u.given[0].read_bytes() == FILE


def test_the_key_for_updates_is_made_once_and_must_fit(monkeypatch):
    sign, kept = packaging("sign_release"), {}
    monkeypatch.setattr(sign.keyring, "get_password", lambda store, name: kept.get((store, name)))
    monkeypatch.setattr(sign.keyring, "set_password", lambda store, name, value: kept.__setitem__((store, name), value))
    with pytest.raises(SystemExit, match="no key for updates"):
        sign.update_key()
    sign.main(["--new-key"])
    with pytest.raises(SystemExit, match="already"):
        sign.main(["--new-key"])
    with pytest.raises(SystemExit, match="not the one"):  # updates.py knows another one
        sign.update_key()
    assert len(kept) == 1
