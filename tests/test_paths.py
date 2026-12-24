import os
import subprocess
import sys

import pytest

from laxmana import executor, paths, readers
from laxmana.config import Settings


WINDOWS = sys.platform == "win32"


@pytest.fixture
def s(tmp_path):
    for d in ("docs/sub", "docs/locked", "outside", "docs/data"):
        (tmp_path / d).mkdir(parents=True)
    for f in ("docs/a.txt", "docs/.env", "docs/sudo_pass.txt", "docs/server.key", "outside/x.txt", "docs/data/laxmana.db"):
        (tmp_path / f).write_text("hello")
    root = tmp_path / "docs"
    return Settings(data_dir=root / "data", roots=[root], protected=[root / "locked"])


def test_normal_file_is_readable(s):
    assert readers.read_file({"path": "a.txt"}, s, None)["text"] == "hello"
    if WINDOWS:
        assert readers.read_file({"path": str(s.roots[0] / "A.TXT")}, s, None)["ok"]


@pytest.mark.parametrize("bad", [
    ".env", ".ENV", "sub/../.env", "Sudo_Pass.txt", "server.key", "../outside/x.txt", "data/laxmana.db",
    ".env.", ".env ", "//server/share/x", "", "a\0b",
    *(["a.txt:stream", "a.txt::$DATA", r"\\server\share\x", r"\\?\C:\x", r"\\.\C:"] if WINDOWS else []),
])
def test_blocked_paths(s, bad):
    with pytest.raises(paths.Blocked):
        paths.resolve(bad, s)


def test_link_cannot_escape(s, tmp_path):
    link = s.roots[0] / "link"
    if not WINDOWS:
        link.symlink_to(tmp_path / "outside")
    else:
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(tmp_path / "outside")], check=True, capture_output=True)
    with pytest.raises(paths.Blocked):
        paths.resolve("link/x.txt", s)


@pytest.mark.skipif(not WINDOWS, reason="Windows only")
def test_short_8dot3_name_cannot_hide_a_secret(s):
    import ctypes
    buf = ctypes.create_unicode_buffer(500)
    ctypes.windll.kernel32.GetShortPathNameW(str(s.roots[0] / "sudo_pass.txt"), buf, 500)
    if "~" not in os.path.basename(buf.value):
        pytest.skip("short names are off on this drive")
    with pytest.raises(paths.Blocked):
        paths.resolve(buf.value, s)


@pytest.mark.parametrize("bad", ["locked/x.txt", *(["LOCKED/x.txt"] if WINDOWS else []), ".", "locked", "sub/new.env"])
def test_write_blocked(s, bad):
    with pytest.raises(paths.Blocked):
        paths.resolve(bad, s, write=True)


def test_private_files_hidden_from_listing_and_search(s):  # pytest puts this name in the path, so not "secret"
    items = readers.list_dir({"path": "."}, s, None)["items"]
    assert "a.txt" in items and not {".env", "sudo_pass.txt", "server.key"} & set(items)
    assert readers.search_files({"query": "sudo"}, s, None)["files"] == []


def test_overwrite_and_delete_keep_a_copy(s):
    new = executor.write_file({"path": "a.txt", "content": "new"}, s, None)
    assert open(new["old_version"]).read() == "hello" and (s.roots[0] / "a.txt").read_text() == "new"
    gone = executor.delete_file({"path": "a.txt"}, s, None)
    assert open(gone["moved_to"]).read() == "new" and not (s.roots[0] / "a.txt").exists()


def test_protected_processes_cannot_be_closed(s):
    for name in ("python.exe", "PowerShell.exe", "x.exe /F", "*"):
        assert not executor.close_app({"process": name}, s, None)["ok"]
