"""Themes, the answer's layout, jumping to things, and movement, in a real browser."""

import pytest

pytest.importorskip("playwright", reason="needs: uv run --group page pytest")
from playwright.sync_api import expect  # noqa: E402

import laxmana as package  # noqa: E402
from laxmana import app_control  # noqa: E402
from test_page import EVIL, Answer, answers, browser, command, laxmana, page, ran, send, settings  # noqa: E402, F401

OWN = "document.title"
THEME = "document.documentElement.dataset.theme"


def test_the_font_comes_from_laxmana_itself(page):
    fonts = "document.fonts.ready.then(() => [...document.fonts].map(f => f.family + ' ' + f.status))"
    assert page.evaluate(fonts) == ["Figtree loaded"]


def test_a_theme_stays_and_the_system_can_choose(page):
    look = page.locator("html")
    for scheme in ("light", "dark"):  # the dark one is Laxmana's own look, whatever the system has
        page.emulate_media(color_scheme=scheme)
        expect(look).to_have_attribute("data-theme", "night")
    page.emulate_media(contrast="more")
    expect(look).to_have_attribute("data-theme", "contrast")
    page.emulate_media(contrast="no-preference")
    settings(page, "Themes")
    page.get_by_role("button", name="Rekha").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "rekha")
    expect(page.get_by_role("button", name="Rekha")).to_have_attribute("aria-pressed", "true")
    page.reload()
    expect(page.locator("#doing")).to_have_text("Ready")
    page.emulate_media(color_scheme="light")
    assert page.evaluate(THEME) == "rekha"
    settings(page, "Themes")
    page.get_by_role("button", name="Like the system").click()
    expect(look).to_have_attribute("data-theme", "day")
    page.emulate_media(color_scheme="dark")
    expect(look).to_have_attribute("data-theme", "night")


def test_a_wrong_saved_theme_does_no_harm(page):
    for wrong in ("constructor", "\"><img src=x>", "nothing"):
        page.evaluate("t => localStorage.setItem('theme', t)", wrong)
        page.reload()
        expect(page.locator("#doing")).to_have_text("Ready")
        assert page.evaluate(THEME) == "night"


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


def test_an_update_is_announced_and_only_the_button_installs_it(page, laxmana):
    class Updates:
        newest, percent, installed, problem, wanted = "", None, [], "", True

        def describe(self):
            return {"now": package.__version__, "newest": self.newest, "notes": f"**New** {EVIL}", "page": "https://example.com/new", "automatic": self.wanted,
                    "problem": self.problem, "can_install": True, "percent": self.percent, "installing": False}

        async def look(self):
            self.newest = "9.9.9"
            laxmana.state.bus.publish({"type": "update"})

        async def install(self, version):
            self.installed.append(version)
            self.percent = 40
            laxmana.state.bus.publish({"type": "update"})

    laxmana.state.updates = new = Updates()
    page.reload()
    settings(page, "About")
    place = page.locator("#updates")
    expect(place).to_contain_text(f"You have {package.__version__}. Laxmana knows of no newer version.")
    expect(page.locator("#newer")).to_be_hidden()
    with page.expect_response("**/api/update/automatic"):
        place.get_by_role("checkbox").uncheck()
    assert new.wanted is False
    expect(place.get_by_role("checkbox")).not_to_be_checked()
    place.get_by_role("button", name="Look now").click()
    expect(place).to_contain_text(f"Laxmana 9.9.9 is out. You have {package.__version__}.")
    page.get_by_role("button", name="Close").click()
    page.get_by_role("button", name="Update to 9.9.9").click()
    expect(place.locator("strong")).to_have_text("New")
    expect(place).to_contain_text(EVIL)
    assert page.evaluate("window.hit") is None and place.locator("img").count() == 0 and new.installed == []
    place.get_by_role("button", name="Update now").click()
    expect(place.get_by_role("progressbar")).to_have_attribute("value", "40")
    expect(page.locator("#newer")).to_have_text("Updating, 40 %")
    assert new.installed == ["9.9.9"]
    new.percent, new.problem = None, "The download is not the signed file, so it was not installed."
    page.reload()
    page.locator("#newer").click()
    expect(place.get_by_role("alert")).to_have_text(new.problem)


def test_after_an_update_it_shows_what_is_new_once(page, laxmana):
    from laxmana.updates import Updates
    laxmana.state.updates = Updates(laxmana.settings.data_dir / "updates", lambda e: None)
    laxmana.state.updates.before = "0.0.9"
    page.reload()
    new = page.locator("#newer")
    expect(new).to_have_text(f"What's new in {package.__version__}")
    new.click()
    expect(page.locator("#updates")).to_contain_text("It was 0.0.9 before.")
    expect(page.locator("#updates a")).to_have_attribute("href", f"https://github.com/venkattejaa/laxmana/releases/tag/v{package.__version__}")
    expect(new).to_be_hidden()
    page.reload()
    expect(page.locator("#doing")).to_have_text("Ready")
    expect(new).to_be_hidden()


def test_nothing_moves_while_nothing_happens(page):
    """The ribbon fills half the window. Drawing it all the time would keep the graphics card busy."""
    moving = "document.getAnimations().filter((a) => a.playState === 'running').map((a) => a.animationName || a.transitionProperty)"
    page.wait_for_timeout(2500)
    assert page.evaluate(moving) == []


def test_about(page):
    settings(page, "About")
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
