"""The laptop page in a real browser: pictures, videos and speech. See test_page.py for how to run it."""

import json
import re

import httpx
import pytest

from laxmana import voice
from laxmana.providers import Reply
from test_page import answers, browser, command, expect, laxmana, page, ran, send, settings  # noqa: F401
from test_pictures import png
from test_voice import Speech


def test_pictures_are_added_shown_and_sent(page, laxmana):
    seen = []
    real = laxmana.model.complete

    async def look(messages, tools, show=None):
        seen.append(messages)
        return await real(messages, tools, show)
    laxmana.model.complete = look
    laxmana.model.steps = ["A red wall", "Still red"]
    page.locator("#files").set_input_files([
        {"name": "wall.png", "mimeType": "image/png", "buffer": png(3000, 1500)},
        {"name": "notes.txt", "mimeType": "text/plain", "buffer": b"hi"},
        {"name": "broken.png", "mimeType": "image/png", "buffer": b"no picture"},
        {"name": "door.png", "mimeType": "image/png", "buffer": png(20, 20)}])
    expect(page.locator(".thumb img")).to_have_count(2)
    expect(page.locator(".msg.note").first).to_contain_text("notes.txt is not a picture")
    expect(page.locator(".msg.note").last).to_contain_text("can't open broken.png")
    page.get_by_role("button", name="Remove door.png").click()
    expect(page.locator(".thumb img")).to_have_count(1)
    page.get_by_role("button", name="Send").click()  # without any words
    expect(answers(page)).to_have_text("A red wall")
    expect(page.locator(".thumb")).to_have_count(0)
    sent = seen[0][-1]["pictures"][0]
    assert sent.label == "wall.png" and sent.tokens == 1179 and sent.load()["mime"] == "image/jpeg", "made smaller first"
    shown = page.locator(".media img")
    expect(shown).to_have_js_property("naturalWidth", 1536)
    page.reload()
    expect(answers(page)).to_have_text("A red wall")
    expect(shown).to_have_js_property("naturalWidth", 1536)
    shown.click()
    expect(page.locator("#panel h2")).to_have_text("wall.png")
    expect(page.locator("#panel img")).to_have_js_property("naturalWidth", 1536)


def test_a_video_becomes_pictures_with_their_times(page, laxmana):
    """The browser records it here. Like many recordings, it doesn't say how long it is."""
    seen = []

    async def look(messages, tools, show=None):
        seen.append(messages)
        return Reply("A square that moves")
    laxmana.model.complete = look
    page.evaluate("""async () => {
        const c = document.createElement("canvas"), g = c.getContext("2d");
        c.width = 320; c.height = 180;
        let n = 0;
        const draw = setInterval(() => { g.fillStyle = "#fff"; g.fillRect(0, 0, 320, 180); g.fillStyle = "#c00"; g.fillRect(n++ * 3, 60, 40, 40); }, 30);
        const parts = [], r = new MediaRecorder(c.captureStream(30), { mimeType: "video/webm" });
        r.ondataavailable = (e) => parts.push(e.data);
        const done = new Promise((ok) => { r.onstop = ok; });
        r.start();
        await new Promise((ok) => setTimeout(ok, 2600));
        r.stop();
        await done;
        clearInterval(draw);
        await addFiles([new File(parts, "square.webm", { type: "video/webm" })]);
    }""")
    expect(page.locator(".thumb small")).to_have_text(re.compile("^[23] pictures$"))
    send(page, "what moves?")
    expect(answers(page)).to_have_text("A square that moves")
    pictures = seen[0][-1]["pictures"]
    assert re.fullmatch(r"Video square\.webm at [\d.]+ seconds", pictures[0].label)
    assert len({p.load()["data"] for p in pictures}) == len(pictures) >= 2, "each shows another moment"
    expect(page.locator(".media img")).to_have_count(len(pictures))


def test_pasting_and_dropping_a_picture(page):
    for how in ("paste", "drop"):
        page.evaluate("""async (how) => {
            const c = document.createElement("canvas");
            c.width = c.height = 30;
            const blob = await new Promise((ok) => c.toBlob(ok, "image/png"));
            const data = new DataTransfer();
            data.items.add(new File([blob], how + ".png", { type: "image/png" }));
            const place = document.getElementById("text");
            place.dispatchEvent(how === "paste" ? new ClipboardEvent("paste", { clipboardData: data, bubbles: true, cancelable: true })
              : new DragEvent("drop", { dataTransfer: data, bubbles: true, cancelable: true }));
        }""", how)
        expect(page.get_by_role("button", name=f"Remove {how}.png")).to_be_visible()


@pytest.fixture
def speech(monkeypatch):
    """A stand-in for a speech app on this computer."""
    one, real = Speech(), httpx.AsyncClient
    monkeypatch.setattr(voice.httpx, "AsyncClient", lambda **o: real(transport=httpx.MockTransport(one)))
    return one


def test_speaking_a_message(page, laxmana, speech):
    """The browser's own pretend microphone beeps once a second."""
    mic = page.get_by_role("button", name="Speak a message")
    mic.click()
    expect(page.locator("#panel")).to_contain_text("Choose first who turns your speech into text")
    ears = page.locator("#panel section").first
    ears.get_by_label("Who turns speech into text").select_option("local")
    ears.get_by_label("Model", exact=True).fill("whisper-small")
    ears.get_by_role("button", name="Check and use").click()
    expect(ears).to_contain_text("Ready. Press the microphone")
    page.get_by_role("button", name="Close").click()
    page.locator("#text").fill("Tell me:")
    mic.click()
    expect(page.locator("#doing")).to_have_text("Listening")
    expect(page.locator("#mic-time")).to_have_text("0:01")
    mic.click()
    expect(page.locator("#text")).to_have_value("Tell me: What is on my list?")
    assert laxmana.state.store.messages("main") == [], "the user sends it, not the microphone"
    sent = speech.asked[-1].content
    start = sent.index(b"RIFF")
    assert sent[start + 8:start + 16] == b"WAVEfmt " and int.from_bytes(sent[start + 24:start + 28], "little") == 16_000
    assert len(sent) - start > 25_000, "about a second of sound"

    asked = len(speech.asked)
    mic.click()
    expect(page.locator("#doing")).to_have_text("Listening")
    page.keyboard.press("Escape")
    expect(page.locator("#doing")).to_have_text("Ready")
    page.wait_for_timeout(300)
    assert len(speech.asked) == asked, "Escape throws the recording away"


def test_why_the_microphone_does_not_work(page, laxmana):
    laxmana.state.settings.listen = {"provider": "local", "model": "m", "url": "http://127.0.0.1:8000/v1"}
    page.reload()
    expect(page.locator("#doing")).to_have_text("Ready")
    mic = page.get_by_role("button", name="Speak a message")
    for name, said in (("NotFoundError", "There is no microphone"), ("NotAllowedError", "Allow it for this page in the browser"),
                       ("NotReadableError", "Maybe another program is using it")):
        page.evaluate("(name) => { navigator.mediaDevices.getUserMedia = async () => { throw new DOMException('no', name); }; }", name)
        mic.click()
        expect(page.locator(".msg.note").last).to_contain_text(said)
        expect(page.locator("#doing")).to_have_text("Ready")
    page.evaluate("""() => {
        const agent = navigator.userAgent + " Laxmana";
        Object.defineProperty(navigator, "userAgent", { get: () => agent });
        navigator.mediaDevices.getUserMedia = async () => { throw new DOMException("no", "NotAllowedError"); };
    }""")
    mic.click()
    expect(page.locator(".msg.note").last).to_contain_text("Press the button again and say yes")


def test_a_spoken_yes_answers_nothing(page, laxmana, speech, ran):
    laxmana.state.settings.listen = {"provider": "local", "model": "m", "url": "http://127.0.0.1:8000/v1"}
    page.reload()
    laxmana.model.steps = [command("echo hi")]
    send(page, "do it")
    expect(page.locator(".approval")).to_be_visible()
    speech.answers = [httpx.Response(200, json={"text": "Yes. Allow once."})]
    page.get_by_role("button", name="Speak a message").click()
    page.wait_for_timeout(1200)
    page.get_by_role("button", name="Speak a message").click()
    expect(page.locator("#text")).to_have_value("Yes. Allow once.")
    expect(page.locator(".approval")).to_be_visible()
    assert ran == []


def test_answers_are_read_by_the_chosen_app(page, laxmana, speech):
    settings(page, "Voice")
    mouth = page.locator("#panel section").last
    mouth.get_by_label("Who reads aloud").select_option("local")
    mouth.get_by_label("Model", exact=True).fill("kokoro")
    mouth.get_by_label("Voice", exact=True).fill("af_heart")
    mouth.get_by_role("button", name="Check and use").click()
    expect(mouth).to_contain_text("This is how it sounds")
    page.get_by_role("button", name="Close").click()
    page.get_by_role("button", name="Speak replies").click()
    expect(page.locator("#doing")).to_have_text("Ready")
    speech.asked.clear()
    long = "This is one sentence of the answer. " * 20
    laxmana.model.steps = [f"**First.** {long}\n```sh\nrm -r secret\n```\nDone."]
    send(page, "hi")
    expect(page.locator("#doing")).to_have_text("Speaking")
    expect(page.locator("#doing")).to_have_text("Ready")
    texts = [json.loads(r.content)["input"] for r in speech.asked]
    assert len(texts) == 2 and texts[0].startswith("First. This is") and texts[1].endswith("Done.")
    assert all(len(t) <= 500 for t in texts) and "secret" not in "".join(texts) and "".join(texts).count("sentence") == 20

    speech.answers = [httpx.Response(500, text="broken")]
    send(page, "again")
    expect(page.locator(".msg.note")).to_contain_text("Not read aloud: The speech app on this computer answered 500")
