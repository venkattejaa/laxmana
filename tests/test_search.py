"""Finding files and folders, asked the way people and small models ask."""

import os
import sys
import time

import pytest

from laxmana import paths, readers
from laxmana.config import Settings


@pytest.fixture
def docs(tmp_path):
    top = tmp_path / "Documents"
    for f in ("tesseract/README.md", "tesseract/src/main.cpp", "notes/Trip to Goa.txt", "notes/base.txt", "code/deep/er/tesseract-old.txt",
              "node_modules/tesseract/index.js", "photos/cat.PNG", ".env"):
        (top / f).parent.mkdir(parents=True, exist_ok=True)
        (top / f).write_text("a cube", encoding="utf-8")
    return top


@pytest.fixture
def find(docs):
    s = Settings(data_dir=docs.parent / "data", roots=[docs], protected=[])

    def one(query, path=None, tool=readers.search_files):
        out = tool({"query": query} | ({"path": path} if path else {}), s, None)
        for kind in ("folders", "files"):
            out[kind] = [os.path.relpath(p, docs).replace(os.sep, "/") for p in out.get(kind, [])]
        return out
    one.settings = s
    return one


def test_a_folder_is_found_by_its_name(find):
    out = find("tesseract")
    assert out["folders"] == ["tesseract"] and out["files"] == ["code/deep/er/tesseract-old.txt"] and out["complete"]
    assert "note" not in out


def test_more_words_than_the_name_has(find):
    out = find("my Tesseract code base")
    assert out["folders"] == ["tesseract"] and out["files"] == ["code/deep/er/tesseract-old.txt"] and "only some" in out["note"]
    assert find("goa trip")["files"] == ["notes/Trip to Goa.txt"] and "note" not in find("goa trip")
    assert find("tesseract_old")["files"] == ["code/deep/er/tesseract-old.txt"]


def test_patterns(find):
    assert find("*.png")["files"] == ["photos/cat.PNG"] and find("main.*")["files"] == ["tesseract/src/main.cpp"]
    assert find("nothing like this")["files"] == [] and not find("  ")["ok"]


@pytest.mark.parametrize("name", ["Documents", "documents", "Documents/tesseract", "tesseract", "."])
def test_the_allowed_folder_by_its_own_name(find, name):
    assert "tesseract/README.md" in find("readme", name)["files"]
    assert find("a cube", name, readers.search_text)["matches"]
    assert readers.list_dir({"path": name}, find.settings, None)["ok"]


def test_a_folder_inside_wins_over_the_allowed_one_with_the_same_name(find, docs):
    (docs / "Documents").mkdir()
    (docs / "Documents" / "readme.txt").write_text("x", encoding="utf-8")
    assert find("readme", "Documents")["files"] == ["Documents/readme.txt"]


def test_a_wrong_folder_is_said_and_not_just_empty(find):
    for tool in (readers.search_files, readers.search_text):
        out = find("readme", "document directory", tool)
        assert not out["ok"] and "document directory does not exist" in out["error"] and paths.allowed(find.settings) in out["error"]
    assert "not a folder" in readers.list_dir({"path": "notes/base.txt"}, find.settings, None)["error"]


def test_nothing_private_and_nothing_outside(find, docs):
    (docs.parent / "outside").mkdir()
    (docs.parent / "outside" / "tesseract.txt").write_text("x", encoding="utf-8")
    assert find(".env")["files"] == []
    for path in ("..", "Documents/../..", "Documents/../outside", str(docs.parent)):
        with pytest.raises(paths.Blocked):
            find("tesseract", path)


@pytest.mark.skipif(sys.platform == "win32", reason="links need a permission on Windows")
def test_links_do_not_lead_round_in_circles_or_outside(find, docs):
    (docs.parent / "outside").mkdir()
    (docs.parent / "outside" / "secret plan.txt").write_text("x", encoding="utf-8")
    (docs / "notes" / "up").symlink_to(docs)
    (docs / "plan").symlink_to(docs.parent / "outside")
    assert find("goa")["files"] == ["notes/Trip to Goa.txt"]
    assert find("plan") == {"ok": True, "folders": [], "files": [], "complete": True}


def test_a_list_that_was_cut_is_not_called_complete(find, docs):
    for n in range(120):
        (docs / "photos" / f"goa {n}.jpg").write_text("x", encoding="utf-8")
    out = find("goa beach pictures")
    assert len(out["files"]) == 100 and not out["complete"] and "only some" in out["note"]


def test_what_is_near_is_found_before_the_time_is_up(find, docs, monkeypatch):
    for n in range(40):
        (docs / "a big project" / f"{n}" / "x").mkdir(parents=True)
    clock = iter(range(1000))  # every look takes a second
    monkeypatch.setattr(time, "monotonic", lambda: next(clock))
    out = find("tesseract")
    assert out["folders"] == ["tesseract"] and not out["complete"]


def test_reading_a_folder_shows_what_is_in_it(docs):
    """A GLM model asked read_file for the folder, got only "is a folder, not a file", and gave up."""
    s = Settings(data_dir=docs.parent / "data", roots=[docs], protected=[])
    out = readers.read_file({"path": "Documents/tesseract"}, s, None)
    assert out["ok"] and out["items"] == ["README.md", "src/"] and "read_file" in out["note"]
    assert readers.read_file({"path": str(docs)}, s, None)["items"] == ["code/", "node_modules/", "notes/", "photos/", "tesseract/"]  # no .env
    assert not readers.read_file({"path": "tesseract/none.md"}, s, None)["ok"]


def test_a_path_outside_comes_with_the_right_one(docs):
    """A very small model kept trying folders that it invented, for a file whose name was enough."""
    s = Settings(data_dir=docs.parent / "data", roots=[docs], protected=[])
    outside = str(docs.parent / "hello.txt")
    with pytest.raises(paths.Blocked, match="give the path as: hello.txt$"):
        paths.resolve(outside, s, write=True)
    with pytest.raises(paths.Blocked) as e:
        paths.resolve(outside, s)
    assert "give the path as" not in str(e.value)
    with pytest.raises(paths.Blocked) as e:
        paths.resolve("..", s, write=True)
    assert "give the path as" not in str(e.value)
