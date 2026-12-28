"""Test mode has no AI, so it has to say itself how an action went. It is the first thing every new user sees."""

import asyncio
import json

import pytest

from laxmana import gate, readers
from laxmana.config import Settings
from laxmana.providers import FakeProvider


def said(result):
    messages = [{"role": "user", "content": "x"}, {"role": "tool", "content": json.dumps(result)}]
    return asyncio.run(FakeProvider().complete(messages, [])).text


def ran(code=0, out="", err="", **more):
    return {"ok": code == 0 and not more, "exit_code": code, "stdout": out, "stderr": err, **more}


@pytest.mark.parametrize("result, words", [
    (ran(out="hello"), "The command ran and printed:\nhello"),
    (ran(), "The command ran and printed nothing."),
    (ran(2, "half", "no such option"), "The command failed (code 2) and printed:\nhalf\nno such option"),
    (ran(1, note="stopped by user"), "The command was stopped by user and printed nothing."),
    ({"ok": True, "text": "milk\neggs"}, "milk\neggs"),
    ({"ok": True, "text": ""}, "The file is empty."),
    ({"ok": True, "text": "a", "lines": "1 to 1 of 9", "next_start": "2"}, "a\n\n(Lines 1 to 1 of 9.)"),
    ({"ok": False, "error": gate.SAID_NO}, "Not done: you said no."),
    ({"ok": False, "error": gate.NEW_MESSAGE}, "Not done: you sent a new message instead."),
])
def test_results_are_said_in_plain_words(result, words):
    assert said(result) == words


def test_a_file_that_is_not_there_is_named(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", roots=[tmp_path])
    (tmp_path / "trips").mkdir()
    missing = readers.read_file({"path": str(tmp_path / "notes.txt")}, settings, None)
    assert said(missing) == "Not done: there is no file called notes.txt."
    folder = {"path": str(tmp_path / "trips")}
    assert said(readers.read_file(folder, settings, None)) == "It is a folder, and it is empty."
    (tmp_path / "trips" / "goa.txt").write_text("sun")
    assert said(readers.read_file(folder, settings, None)) == "It is a folder with:\ngoa.txt"
