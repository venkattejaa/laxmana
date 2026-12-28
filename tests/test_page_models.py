"""Choosing a model that Laxmana runs itself, in a real browser. The server for models and huggingface.co are stand-ins."""

import time

import pytest

from laxmana import models
from test_engine import EYES, FAKE, MAIN, SMALL, HuggingFace
from test_page import browser, laxmana, page, send, settings  # noqa: F401

pytest.importorskip("playwright", reason="needs: uv run --group page pytest")
from playwright.sync_api import expect  # noqa: E402

OTHER = models.Model("Big One", "Bigger", 9_000, "someone/Tiny", "a" * 40, SMALL.files)


@pytest.fixture
def ready(laxmana, monkeypatch):  # noqa: F811
    monkeypatch.setattr(models, "MODELS", {"tiny": SMALL, "big": OTHER})
    laxmana.site = HuggingFace()
    laxmana.state.shelf.client, laxmana.state.engine.command = laxmana.site.client, FAKE
    yield laxmana


def test_from_nothing_to_an_answer_with_one_press(ready, page):  # noqa: F811
    page.reload()
    page.locator("#hello").get_by_text("Tiny One suits this computer best").wait_for()
    page.get_by_role("button", name="Download · 0.0 GB").click()
    expect(page.locator("#model")).to_have_text("This computer: Tiny One")
    expect(page.locator(".msg.note")).to_have_text("Tiny One is here, and answers from now on.")
    send(page, "hi")
    expect(page.locator(".assistant")).to_have_text("hello from llama")
    settings(page, "Models")
    card = page.locator(".pick[data-id=tiny]")
    expect(card).to_contain_text("In use")
    expect(card.get_by_role("button")).to_have_count(0)


def test_the_bar_moves_and_stop_works(ready, page):  # noqa: F811
    ready.site.slow = 0.4
    page.reload()
    page.get_by_role("button", name="Download · 0.0 GB").click()
    bar = page.locator("#hello progress")
    expect(bar).to_be_visible()
    settings(page, "Models")
    card = page.locator(".pick[data-id=tiny]")
    expect(page.locator(".pick[data-id=big]").get_by_role("button", name="Download")).to_be_disabled()  # one at a time
    stop = card.get_by_role("button", name="Stop")
    stop.focus()
    first = card.locator("progress").evaluate("b => b.value")
    end = time.monotonic() + 10
    while card.locator("progress").evaluate("b => b.value") == first and time.monotonic() < end:
        time.sleep(0.05)
    assert card.locator("progress").evaluate("b => b.value") > first
    assert stop.evaluate("b => b === document.activeElement")  # the keyboard stays where it was
    stop.click()
    expect(card.get_by_role("button", name="Go on with the download")).to_be_enabled()
    assert ready.state.settings.provider == "fake"


def test_while_it_loads_the_page_says_so(ready, page):  # noqa: F811
    ready.site.files["Tiny.gguf"] = slow = b"GGUF" + b'{"load": 3}   '
    assert len(slow) == len(MAIN)
    shelf = ready.state.shelf
    (shelf.folder / "tiny").mkdir(parents=True)
    (shelf.folder / "tiny" / "Tiny.gguf").write_bytes(slow), (shelf.folder / "tiny" / "mmproj-F16.gguf").write_bytes(EYES)
    page.reload()
    page.get_by_role("button", name="Use Tiny One").click()
    expect(page.locator("#doing")).to_have_text("Loading Tiny One")
    send(page, "hi")
    expect(page.locator("#doing")).to_have_text("Loading Tiny One")
    expect(page.locator(".assistant")).to_have_text("hello from llama")
    expect(page.locator("#doing")).to_have_text("Ready")


def test_a_broken_download_says_why(ready, page):  # noqa: F811
    ready.site.files["Tiny.gguf"] = MAIN[:-1] + b"?"
    page.reload()
    page.get_by_role("button", name="Download · 0.0 GB").click()
    expect(page.locator("#hello .problem")).to_contain_text("not the one it should be")


def test_delete_and_an_own_file(ready, page, tmp_path):  # noqa: F811
    shelf = ready.state.shelf
    (shelf.folder / "tiny").mkdir(parents=True)
    (shelf.folder / "tiny" / "Tiny.gguf").write_bytes(MAIN), (shelf.folder / "tiny" / "mmproj-F16.gguf").write_bytes(EYES)
    mine = tmp_path / "mine.gguf"
    mine.write_bytes(b'GGUF{"says": "from my file"}')
    page.reload()
    settings(page, "Models")
    page.locator(".pick[data-id=tiny]").get_by_role("button", name="Delete").click()
    page.get_by_role("dialog", name="Delete Tiny").get_by_role("button", name="Delete").click()
    expect(page.locator(".pick[data-id=tiny]").get_by_role("button", name="Download")).to_be_visible()
    assert not list(shelf.folder.rglob("*.gguf"))
    page.get_by_text("Use a model file you already have").click()
    where = page.get_by_label("Where the model file is")
    where.fill(str(tmp_path / "none.gguf"))
    where.press("Enter")
    expect(page.locator("details .problem")).to_contain_text("no such file")
    where.fill(str(mine))
    page.get_by_role("button", name="Use this file").click()
    expect(page.locator("#model")).to_have_text("This computer: mine")
    send(page, "hi")
    expect(page.locator(".assistant")).to_have_text("from my file")


def test_without_llama_cpp_nothing_is_offered_that_does_not_work(laxmana, page, tmp_path):  # noqa: F811
    laxmana.state.engine.command = [str(tmp_path / "nothing")]
    page.reload()
    page.get_by_role("button", name="Connect a model").wait_for()
    settings(page, "Models")
    expect(page.locator("#builtin")).to_contain_text("packaging/llama.py")
    expect(page.locator(".pick")).to_have_count(0)
