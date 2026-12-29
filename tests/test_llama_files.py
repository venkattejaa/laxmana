"""packaging/llama.py takes only the right file, and only what is needed from it."""

import hashlib
import importlib.util
import io
import sys
import tarfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).parent.parent / "packaging"))  # llama.py uses download.py, which is next to it
spec = importlib.util.spec_from_file_location("get_llama", Path(__file__).parent.parent / "packaging" / "llama.py")
llama = importlib.util.module_from_spec(spec)
spec.loader.exec_module(llama)
PROGRAM = "llama-server.exe" if sys.platform == "win32" else "llama-server"


@pytest.fixture
def github(monkeypatch):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name in (PROGRAM, "llama-cli.exe", "ggml-vulkan.dll", "folder/ggml.dll", "../../evil.dll", "LICENSE-httplib", "start.bat"):
            z.writestr(name, "x")
    data = out.getvalue()
    monkeypatch.setattr(llama, "FILES", {kind: ("a.zip", hashlib.sha256(data).hexdigest()) for kind in llama.FILES} | {
        (sys.platform, m): ("a.zip", hashlib.sha256(data).hexdigest()) for m in ("x64", "arm64")})
    asked = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: asked.append(url) or io.BytesIO(github.data))
    github.data = data
    return asked


def test_only_what_is_needed(github, tmp_path):
    target = tmp_path / "project" / "llama"
    llama.fetch(target)
    assert {f.name for f in target.iterdir()} == {PROGRAM, "ggml-vulkan.dll", "ggml.dll", "evil.dll", "LICENSE-httplib", "VERSION"}
    assert [p.name for p in tmp_path.rglob("evil.dll")] == ["evil.dll"]  # in the folder, not above it
    llama.fetch(target)
    assert github == [f"https://github.com/ggml-org/llama.cpp/releases/download/{llama.VERSION}/llama-{llama.VERSION}-a.zip"]


def test_another_file_is_not_used(tmp_path, monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: io.BytesIO(b"something else"))
    monkeypatch.setitem(llama.FILES, (sys.platform, "x64"), ("a.zip", "0" * 64))
    monkeypatch.setitem(llama.FILES, (sys.platform, "arm64"), ("a.zip", "0" * 64))
    with pytest.raises(SystemExit, match="not the one it should be"):
        llama.fetch(tmp_path / "llama")
    assert not list(tmp_path.iterdir())


def test_a_bad_moment_of_github_is_not_the_end(github, tmp_path, monkeypatch):
    good, answers, slept = urllib.request.urlopen, [502, 503], []
    def urlopen(url, timeout):
        if answers:
            raise urllib.error.HTTPError(url, answers.pop(0), "Bad Gateway", {}, None)
        return good(url, timeout)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr("time.sleep", slept.append)
    llama.fetch(tmp_path / "llama")
    assert (tmp_path / "llama" / PROGRAM).is_file() and slept == [5, 15]
    for code, waits in ((404, 0), (502, 4)):  # what is not there is not asked for again, and it ends some time
        answers[:], slept[:] = [code] * 9, []
        with pytest.raises(urllib.error.HTTPError):
            llama.fetch(tmp_path / "other")
        assert len(slept) == waits


def test_a_folder_of_somebody_else_stays(github, tmp_path):
    mine = tmp_path / "llama" / "mine.txt"
    mine.parent.mkdir()
    mine.write_text("x")
    with pytest.raises(SystemExit, match="did not make it"):
        llama.fetch(tmp_path / "llama")
    assert mine.exists() and github == []


@pytest.mark.skipif(sys.platform == "win32", reason="links need extra rights on Windows")
def test_links_between_libraries(tmp_path):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as t:
        for name in ("b1/llama-server", "b1/libllama.so.0"):
            i = tarfile.TarInfo(name)
            i.size = 1
            t.addfile(i, io.BytesIO(b"x"))
        for name, to in (("b1/libllama.so", "libllama.so.0"), ("b1/libevil.so", "/etc/passwd")):
            i = tarfile.TarInfo(name)
            i.type, i.linkname = tarfile.SYMTYPE, to
            t.addfile(i)
    llama.unpack("a.tar.gz", out.getvalue(), tmp_path)
    assert (tmp_path / "libllama.so").read_bytes() == b"x" and not (tmp_path / "libevil.so").exists()
    assert (tmp_path / "llama-server").stat().st_mode & 0o111
