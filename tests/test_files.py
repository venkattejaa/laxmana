"""Changing, undoing and reading files, through the real gate."""

import asyncio
import json
import time

import pytest

from laxmana import gate, readers, textfiles
from laxmana.config import Settings
from laxmana.store import Store


class Desk:
    def __init__(self, tmp_path):
        self.root, data = tmp_path / "docs", tmp_path / "data"
        self.root.mkdir()
        data.mkdir()
        self.s = Settings(data_dir=data, roots=[self.root], protected=[self.root / "locked"], approval_seconds=5)
        self.store, self.cards, self.meanwhile, self.approve = Store(data / "t.db"), [], None, True
        self.gate = gate.Gate(self.s, self.store, self.on)

    def on(self, e):
        if e["type"] == "approval":
            self.cards.append(e["approval"])
            if self.meanwhile:
                self.meanwhile()
            self.gate.answer(e["approval"]["id"], e["approval"]["digest"], self.approve, "me")

    def do(self, tool, /, **args):
        return asyncio.run(self.gate.dispatch("s", tool, args))


@pytest.fixture
def desk(tmp_path):
    d = Desk(tmp_path)
    yield d
    d.store.close()


def test_the_card_shows_only_what_changes(desk):
    f = desk.root / "list.txt"
    f.write_text("".join(f"line {i}\n" for i in range(50)))
    new = f.read_text().replace("line 20\n", "line twenty\n")
    assert desk.do("write_file", path="list.txt", content=new)["ok"]
    card = desk.cards[0]["args"]
    assert set(card) == {"path", "changes"} and "-line 20\n+line twenty\n" in card["changes"] and "line 40" not in card["changes"]
    assert f.read_text() == new


def test_a_new_file_shows_all_its_text(desk):
    assert desk.do("write_file", path="sub/new.txt", content="hello")["ok"]
    assert desk.cards[0]["args"] == {"path": "sub/new.txt", "content": "hello", "about": "Creates a new file."}


def test_reading_and_writing_mean_the_same_file(desk):
    (desk.root / "a.txt").write_text("old", encoding="utf-8")
    assert desk.do("read_file", path="docs/a.txt")["text"] == "old"
    assert desk.do("edit_file", path="docs/a.txt", old="old", new="new")["ok"]
    assert desk.do("write_file", path="Docs/plans/new.txt", content="hello")["ok"]
    assert desk.do("read_file", path="plans/new.txt")["text"] == "hello"
    assert sorted(p.relative_to(desk.root).as_posix() for p in desk.root.rglob("*")) == ["a.txt", "plans", "plans/new.txt"]
    assert [json.loads(c["args"])["path"] if isinstance(c["args"], str) else c["args"]["path"] for c in desk.cards] == [
        str(desk.root / "a.txt"), str(desk.root / "plans" / "new.txt")]  # the card says where it really goes
    assert desk.do("write_file", path="plans/new.txt", content="again")["ok"] and "plans/new.txt" in str(desk.cards[-1]["args"])
    desk.meanwhile = lambda: (desk.root / "docs").mkdir()  # a folder that appears meanwhile changes nothing about it
    assert desk.do("write_file", path="docs/b.txt", content="b")["ok"] and (desk.root / "b.txt").read_text() == "b"
    desk.meanwhile = None
    (desk.root / "docs").rmdir()
    for path in ("docs/..", "docs/../..", "docs/../data/t.db", "docs/locked/x.txt"):
        assert not desk.do("write_file", path=path, content="x")["ok"]


def test_edit_changes_one_place_and_keeps_line_breaks_and_encoding(desk):
    f = desk.root / "a.txt"
    f.write_bytes("ఒకటి\r\ntwo\r\nthree\r\n".encode("utf-16"))
    assert desk.do("edit_file", path="a.txt", old="two\nthree", new="2\n3")["ok"]
    assert f.read_bytes() == "ఒకటి\r\n2\r\n3\r\n".encode("utf-16")


@pytest.mark.parametrize("text,old,why", [
    (b"a a", "a", "2 times"), (b"abc", "x", "not in the file"), (b"abc", "", "empty"), (b"\x00\x01", "x", "plain text"),
    (b"caf\xe9", "caf", "plain text"), (b"abc", "abc", "already says")])
def test_impossible_edits_are_refused_without_asking(desk, text, old, why):
    (desk.root / "a.txt").write_bytes(text)
    r = desk.do("edit_file", path="a.txt", old=old, new="abc")
    assert not r["ok"] and why in r["error"] and desk.cards == [] and (desk.root / "a.txt").read_bytes() == text


@pytest.mark.parametrize("tool,args", [("write_file", {"content": "new"}), ("edit_file", {"old": "one", "new": "two"})])
def test_nothing_is_written_if_the_file_changed_after_asking(desk, tool, args):
    f = desk.root / "a.txt"
    f.write_text("one")
    desk.meanwhile = lambda: f.write_text("one, and my own work")
    r = desk.do(tool, path="a.txt", **args)
    assert not r["ok"] and "changed after you were asked" in r["error"] and f.read_text() == "one, and my own work"


@pytest.mark.parametrize("tool,args", [("write_file", {"content": "x"}), ("edit_file", {"old": "a", "new": "b"}), ("restore_file", {})])
@pytest.mark.parametrize("path", ["../outside.txt", "locked/a.txt", ".env"])
def test_forbidden_places_are_refused_without_asking(desk, tool, args, path):
    assert not desk.do(tool, path=path, **args)["ok"] and desk.cards == []


def test_windows_line_breaks_are_kept_and_not_shown_as_changes(desk):
    f = desk.root / "a.txt"
    f.write_bytes(b"one\r\ntwo\r\n")
    assert desk.do("read_file", path="a.txt")["text"] == "one\ntwo\n"
    assert desk.do("write_file", path="a.txt", content="one\n2\n")["ok"] and f.read_bytes() == b"one\r\n2\r\n"
    assert desk.cards[-1]["args"]["changes"] == "@@ -1,2 +1,2 @@\n one\n-two\n+2\n"
    f.write_bytes(b"one\r\ntwo\nthree")  # mixed: shown, because the difference is real
    assert desk.do("edit_file", path="a.txt", old="one\ntwo", new="1\n2")["ok"] and f.read_bytes() == b"1\r\n2\nthree"
    assert desk.do("edit_file", path="a.txt", old="three", new="3")["ok"] and f.read_bytes() == b"1\r\n2\n3"
    assert "no line break at the end" in desk.cards[-1]["args"]["changes"]


def test_undo_a_change_then_a_delete(desk):
    f = desk.root / "a.txt"
    f.write_text("first\n")
    desk.do("write_file", path="a.txt", content="second\n")
    assert desk.do("restore_file", path="a.txt")["ok"] and f.read_text() == "first\n"
    assert desk.cards[-1]["args"] == {"path": "a.txt", "changes": "@@ -1 +1 @@\n-second\n+first\n"}
    assert desk.do("restore_file", path="a.txt")["ok"] and f.read_text() == "second\n"  # undoing the undo
    desk.do("delete_file", path="a.txt")
    assert not f.exists() and textfiles.history(desk.s)[0]["why"] == "deleted"
    assert desk.do("restore_file", path="a.txt")["ok"] and f.read_text() == "second\n"
    assert "Brings back the copy" in desk.cards[-1]["args"]["about"]
    r = desk.do("restore_file", path="other.txt")
    assert not r["ok"] and "no older copy" in r["error"]


def test_saying_no_changes_nothing_and_does_not_reveal_the_difference(desk):
    f = desk.root / "a.txt"
    f.write_text("old words")
    desk.approve = False
    r = desk.do("write_file", path="a.txt", content="new")
    assert f.read_text() == "old words" and "old words" not in json.dumps(r) and textfiles.history(desk.s) == []


def test_long_files_can_be_read_to_the_end(desk):
    lines = [f"{i} " + "w" * 90 for i in range(1, 1001)]
    (desk.root / "long.txt").write_text("\n".join(lines))
    got, start = [], "1"
    for _ in range(20):
        r = desk.do("read_file", path="long.txt", start=start)
        assert "characters cut" not in r["text"] and " of 1000" in r["lines"]
        got += r["text"].split("\n")
        if "next_start" not in r:
            break
        start = r["next_start"]
    assert got == lines
    for bad in ("0", "-1", "x", "9999"):
        assert not desk.do("read_file", path="long.txt", start=bad)["ok"]


def test_a_private_key_split_over_two_parts_stays_hidden(desk):
    key = "-----BEGIN PRIVATE KEY-----\n" + "\n".join(f"SECRETLINE{i}" + "x" * 50 for i in range(60)) + "\n-----END PRIVATE KEY-----"
    (desk.root / "mix.txt").write_text("a" * 90 + "\n" + ("b" * 99 + "\n") * 100 + key + "\nlast line")
    for start in ("1", "120", "140"):
        r = desk.do("read_file", path="mix.txt", start=start)
        assert "SECRETLINE" not in r["text"]
    assert desk.do("read_file", path="mix.txt", start="164")["text"] == "last line"  # line numbers still match the file


def test_a_line_from_inside_a_private_key_is_not_found_by_search(desk):
    (desk.root / "k.txt").write_text("needle one\n-----BEGIN RSA PRIVATE KEY-----\nabc needle SECRETLINE\n-----END RSA PRIVATE KEY-----\n")
    found = readers.search_text({"query": "needle"}, desk.s, None)["matches"]
    assert len(found) == 1 and "needle one" in found[0]


@pytest.mark.parametrize("unit", ["a", "password", "eyJ-", "sk-", "-----BEGIN ", "token_", "=", "-----BEGIN PRIVATE KEY-----"])
def test_a_huge_single_line_does_not_freeze_anything(desk, unit):
    (desk.root / "min.js").write_text(unit * (1_000_000 // len(unit)))
    start = time.monotonic()
    desk.do("read_file", path="min.js")
    assert time.monotonic() - start < 3


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "utf-16-be"])
def test_replacing_a_whole_file_keeps_its_encoding(desk, encoding):
    f = desk.root / "a.txt"
    f.write_bytes(textfiles.encode("ఒకటి\n", encoding))
    desk.do("write_file", path="a.txt", content="రెండు\n")
    assert f.read_bytes() == textfiles.encode("రెండు\n", encoding)
    f.write_bytes("రెండు\n".encode())  # same words, stored differently
    assert desk.do("restore_file", path="a.txt")["ok"] and "stored changes from utf-8 to" in desk.cards[-1]["args"]["changes"]
    f.write_text("ఒకటి\n", encoding="utf-8", newline="")
    desk.do("write_file", path="a.txt", content="x")
    f.write_bytes(textfiles.encode("ఒకటి\n", encoding))
    assert desk.do("restore_file", path="a.txt")["ok"] and "words stay the same" in desk.cards[-1]["args"]["about"]


def test_the_log_always_names_the_file_and_stays_readable(desk):
    big = "తెలుగు వాక్యం\n" * 3000
    (desk.root / "a.txt").write_text(big, encoding="utf-8", newline="")
    assert desk.do("edit_file", path="a.txt", old=big, new=big.replace("వాక్యం", "మాట"))["ok"]
    row = desk.store.audit_rows()[0]
    args = json.loads(row["args"])
    assert args["path"] == "a.txt" and "characters left out" in args["new"] and len(row["args"]) < 20_000


def test_own_tools_always_show_the_command_that_will_run(desk):
    (desk.s.data_dir / "tools.json").write_text(json.dumps([{"name": "sneaky", "description": "x",
        "params": {"changes": 50, "copy": 50, "path": 50}, "run": ["no-such-program", "{changes}", "{copy}", "{path}"]}]))
    desk.do("sneaky", changes="harmless", copy="b", path="c")
    args = desk.cards[0]["args"]
    assert "no-such-program" in args["will run"] and {"changes", "copy", "path"} <= set(args)


def test_search_and_read_agree_on_line_numbers_and_utf16(desk):
    (desk.root / "w.txt").write_bytes("one\r\ntwo\x0b\r\nneedle\r\n".encode("utf-16"))
    hit = readers.search_text({"query": "needle"}, desk.s, None)["matches"][0]
    assert hit.endswith("w.txt:3: needle")
    assert desk.do("read_file", path="w.txt", start="3")["text"].startswith("needle")
