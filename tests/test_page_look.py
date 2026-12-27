"""Themes, the answer's layout, jumping to things, and movement, in a real browser."""

import pytest

pytest.importorskip("playwright", reason="needs: uv run --group page pytest")
from playwright.sync_api import expect  # noqa: E402

import laxmana as package  # noqa: E402
from laxmana import app_control  # noqa: E402
from test_page import EVIL, Answer, answers, browser, command, laxmana, page, ran, send  # noqa: E402, F401

OWN = "document.title"
THEME = "document.documentElement.dataset.theme"


def test_a_theme_stays_and_the_system_can_choose(page):
    look = page.locator("html")
    page.emulate_media(color_scheme="light")
    expect(look).to_have_attribute("data-theme", "day")
    page.emulate_media(color_scheme="dark")
    expect(look).to_have_attribute("data-theme", "night")
    page.get_by_role("button", name="Themes").click()
    page.get_by_role("button", name="Rekha").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "rekha")
    expect(page.get_by_role("button", name="Rekha")).to_have_attribute("aria-pressed", "true")
    page.reload()
    expect(page.locator("#doing")).to_have_text("Ready")
    page.emulate_media(color_scheme="light")
    assert page.evaluate(THEME) == "rekha"
    page.get_by_role("button", name="Themes").click()
    page.get_by_role("button", name="Like the system").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "day")


def test_a_wrong_saved_theme_does_no_harm(page):
    for wrong in ("constructor", "\"><img src=x>", "nothing"):
        page.evaluate("t => localStorage.setItem('theme', t)", wrong)
        page.reload()
        expect(page.locator("#doing")).to_have_text("Ready")
        assert page.evaluate(THEME) in ("day", "night")


def test_answers_with_headings_lists_and_tables(page, laxmana):
    laxmana.model.steps = [f"""# Title
Some text
over two lines.

1. one
2. two with `code`
   - deeper
3. three

- a {EVIL}
* b

> said
> twice

| Part | Now |
|:--|--:|
| Disk | **38** |

---
snake_case_name and 2 * 3 * 4 stay. [Click me](javascript:alert(1)) and https://example.com stay text.

```py
# not a title
- not a list
```
"""]
    send(page, "hi")
    a = answers(page)
    expect(a.locator("h3")).to_have_text("Title")
    expect(a.locator("p").first).to_have_text("Some text over two lines.")
    expect(a.locator("ol > li")).to_have_text(["one", "two with code", "three"])
    assert a.locator("ol > li").evaluate_all("all => all.map(li => li.value)") == [1, 2, 3], "the numbers go on after a deeper list"
    expect(a.locator("ul li")).to_have_text(["deeper", f"a {EVIL}", "b"])
    expect(a.locator("blockquote")).to_have_text("said twice")
    expect(a.locator("th")).to_have_text(["Part", "Now"])
    expect(a.locator("td strong")).to_have_text("38")
    expect(a.locator("pre")).to_have_text("# not a title\n- not a list")
    expect(a).to_contain_text("snake_case_name and 2 * 3 * 4 stay. [Click me](javascript:alert(1)) and https://example.com stay text.")
    assert a.locator("a, img, b").count() == 0 and page.evaluate("window.hit") is None
    expect(a.locator("em")).to_have_count(0)


def test_no_state_of_the_page_makes_it_an_ordinary_window(page, laxmana, ran):
    """A model may not use the page that has the Allow button. Only the title tells it apart from other windows."""
    def off_limits():
        title = page.evaluate(OWN)
        return all(app_control.Window(1, 2, title + browser, "chrome.exe").off_limits for browser in ("", " - Google Chrome", " - Personal - Microsoft Edge"))
    assert off_limits()
    laxmana.model.steps = [Answer("thinking")]
    send(page, "hi")
    expect(page.locator("#doing")).to_have_text("Answering")
    assert off_limits()
    laxmana.model.steps = [command("echo one"), "ok"]
    send(page, "Your answer | do it")
    expect(page.locator(".approval")).to_be_visible()
    assert page.evaluate(OWN) == "Laxmana: your answer is needed" and off_limits()
    page.get_by_role("button", name="Deny").click()
    expect(page.locator("#doing")).to_have_text("Ready")
    laxmana.stop()
    expect(page.locator("#doing")).to_have_text("Not connected")
    assert off_limits()
    laxmana.start()
    expect(page.locator("#hello h2")).to_have_text("Open the new link")
    assert off_limits()


def test_a_huge_answer_does_not_stop_the_page(page, laxmana):
    """Shapes that make a careless pattern take minutes."""
    laxmana.model.steps = ["*" * 30_000 + "\n" + "| " * 20_000 + "\n" + "**a" * 10_000 + "\n" + "- " * 20_000 + "\n" + " " * 30_000 + "x\n" + "`" * 30_001 + "\n| a |\n" + "- " * 60_000 + "x\n\n" + " " * 100_000 + "x\n"
                           + "| a |\n|" + "-|" * 50_000 + "\nthe end"]
    send(page, "hi")
    expect(answers(page)).to_contain_text("the end", timeout=8_000)


def test_copying(page, laxmana):
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    laxmana.model.steps = ["Look:\n```sh\necho one\necho two\n```"]
    send(page, "hi")
    page.get_by_role("button", name="Copy this code").click()
    assert page.evaluate("navigator.clipboard.readText()").replace("\r", "") == "echo one\necho two"
    answers(page).hover()
    page.get_by_role("button", name="Copy the answer").click()
    assert page.evaluate("navigator.clipboard.readText()").replace("\r", "") == "Look:\n```sh\necho one\necho two\n```"


def test_jumping_to_a_chat_a_window_and_a_theme(page, laxmana):
    laxmana.state.store.add_message("b", "user", "Water the plants")
    page.reload()
    expect(page.locator("#chat-list .open")).to_have_count(2)
    for text, what in (("water", ".msg.user"), ("mem", "#panel h2"), ("the", "#panel h2"), ("oce", "html[data-theme=ocean]")):
        page.keyboard.press("ControlOrMeta+k")
        page.keyboard.type(text)
        expect(page.locator("#found [aria-selected=true]")).to_have_count(1)
        page.keyboard.press("Enter")
        expect(page.locator(what)).to_be_visible()
        expect(page.locator("#palette")).to_be_hidden()
        if what == "#panel h2":
            expect(page.locator(what)).to_have_text({"mem": "Memory", "the": "Themes"}[text])
            page.get_by_role("button", name="Close").click()
    page.keyboard.press("ControlOrMeta+k")
    page.keyboard.type("nothing like this")
    page.keyboard.press("Enter")
    expect(page.locator("#found")).to_have_text("Nothing has that name.")


def test_jumping_never_answers_a_question(page, laxmana, ran):
    laxmana.model.steps = [command("echo one"), "ok"]
    send(page, "do it")
    expect(page.get_by_role("button", name="Allow once")).to_be_enabled()
    page.keyboard.press("ControlOrMeta+k")
    for text in ("allow", "yes", "deny"):
        page.locator("#find").fill(text)
        page.keyboard.press("Enter")
    page.keyboard.press("Escape")
    expect(page.locator(".approval")).to_be_visible()
    assert ran == []
    page.get_by_role("button", name="Deny").click()


def test_about(page):
    page.get_by_role("button", name="About").click()
    expect(page.locator("#panel h2")).to_have_text(f"Laxmana {package.__version__}")
    links = page.locator("#panel a")
    assert links.evaluate_all("all => all.map(a => [a.href, a.rel, a.target])") == [
        ["https://www.instagram.com/laxmanaai/", "noreferrer", "_blank"], ["https://github.com/venkattejaa/laxmana", "noreferrer", "_blank"],
        ["https://github.com/venkattejaa/laxmana/issues", "noreferrer", "_blank"]]


def test_nothing_moves_for_people_who_turned_movement_off(page, laxmana, ran):
    page.emulate_media(reduced_motion="reduce")
    laxmana.model.steps = [Answer("thinking")]
    send(page, "hi")
    expect(page.locator("#doing")).to_have_text("Answering")
    moving = "document.getAnimations().filter(a => a instanceof CSSAnimation).length"
    assert page.evaluate(moving) == 0
    laxmana.model.steps = [command("echo one"), "ok"]
    send(page, "do it")
    expect(page.locator(".approval")).to_be_visible()
    assert page.evaluate(moving) == 0
    page.emulate_media(reduced_motion="no-preference")
    assert page.evaluate(moving) > 0
    page.get_by_role("button", name="Deny").click()
