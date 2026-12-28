"""Uses the phone app on an Android emulator: pairs it with a Laxmana in test mode, chats, and answers its questions.

    uv run python android/try_on_emulator.py android/app/build/outputs/apk/debug/app-debug.apk

Start the emulator first. The test sets a PIN on it, and refuses to run on a real phone. Pictures and logs go to
android/app/build/emulator."""

import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

APP, PIN, WRONG_PIN = "app.laxmana", "1234", "9999"
OUT = Path(__file__).parent / "app" / "build" / "emulator"


class Problem(Exception):
    pass


def need(ok, problem: str):
    if not ok:
        raise Problem(problem)


@dataclass
class Node:
    text: str
    kind: str
    x: int
    y: int


class Phone:
    def __init__(self):
        self.path = shutil.which("adb") or str(Path(os.environ.get("ANDROID_HOME", "")) / "platform-tools" / "adb")
        self.pictures = 0
        self.keyboards = []

    def adb(self, *args: str, seconds: float = 90) -> bytes:
        r = subprocess.run([self.path, *args], capture_output=True, timeout=seconds)
        need(r.returncode == 0, f"adb {' '.join(args)[:300]}\n{(r.stdout + r.stderr).decode('utf-8', 'replace')[-800:]}")
        return r.stdout

    def shell(self, command: str) -> str:
        return self.adb("shell", command).decode("utf-8", "replace")

    def get_ready(self, apk: str):
        self.adb("wait-for-device", seconds=300)
        end = time.time() + 300
        while self.shell("getprop sys.boot_completed").strip() != "1":
            need(time.time() < end, "the emulator did not finish starting")
            time.sleep(3)
        need("1" in self.shell("getprop ro.boot.qemu; getprop ro.kernel.qemu"), "this is not an emulator, so nothing was done")
        print("Android", self.shell("getprop ro.build.version.release").strip(), flush=True)
        # A test needs a screen that stays on, without animations or messages from other apps in front of it.
        self.shell("svc power stayon true; settings put system screen_off_timeout 1800000; "
                   "settings put global hide_error_dialogs 1; settings put global animator_duration_scale 0; "
                   "settings put global window_animation_scale 0; settings put global transition_animation_scale 0")
        self.unlock()
        # The keyboard app also handles typed keys: it changes capitals, and loses letters while it is starting.
        self.keyboards = self.shell("ime list -s").split()
        self.keyboard(False)
        self.adb("install", "-r", "-g", apk, seconds=240)
        self.shell(f"locksettings set-pin {PIN}")
        self.unlock(PIN)
        self.shell("logcat -c")

    def unlock(self, pin: str = ""):
        """Leaves the lock screen. After a slow start it can still come up when the test has already begun."""
        for _ in range(10):
            self.shell("input keyevent KEYCODE_WAKEUP; wm dismiss-keyguard")
            time.sleep(2)
            if "NotificationShade" not in self.shell("dumpsys window | grep mCurrentFocus; true"):  # the lock screen is a part of it
                return
            if pin:
                self.type(pin)
                self.key("ENTER")
                time.sleep(2)
        raise Problem("the emulator stayed locked")

    def keyboard(self, on: bool):
        """Turns the keyboard on the screen on or off."""
        for k in self.keyboards:
            self.shell(f"ime {'enable' if on else 'disable'} {k}")
        if on:
            self.shell(f"settings put secure show_ime_with_hard_keyboard 1; ime set {self.keyboards[0]}")

    def open_keyboard(self):
        closed = self.see("Send").y
        self.press(next(n for n in self.nodes() if n.kind == "EditText"))
        end = time.time() + 30
        while self.see("Send").y > closed - 200:  # it pushes this up
            need(time.time() < end, "the keyboard did not open")
            time.sleep(1)

    def nodes(self) -> list[Node]:
        """Everything on the screen. Android only describes a screen that was still for a second, so it may take a few tries."""
        said = ""
        for _ in range(6):
            said = self.shell("rm -f /sdcard/ui.xml; uiautomator dump /sdcard/ui.xml 2>&1; cat /sdcard/ui.xml 2>/dev/null; true")
            if "<?xml" in said:
                break
        need("<?xml" in said, f"Android could not describe the screen: {said.strip()[-300:]}")
        found = []
        for n in ET.fromstring(said[said.index("<?xml"):].strip().encode()).iter("node"):
            box = [int(b) for b in re.findall(r"-?\d+", n.get("bounds", ""))]
            if len(box) == 4:
                found.append(Node(n.get("text") or n.get("content-desc") or "", n.get("class", "").rsplit(".", 1)[-1],
                                  (box[0] + box[2]) // 2, (box[1] + box[3]) // 2))
        return found

    def see(self, text: str, part: bool = False, seconds: float = 45) -> Node:
        """Waits until this text is on the screen."""
        end = time.time() + seconds
        while True:
            nodes = self.nodes()
            for n in nodes:
                if n.text == text or (part and text in n.text):
                    return n
            need(time.time() < end, f"never saw {text!r}. On the screen: {[n.text for n in nodes if n.text]}")
            time.sleep(0.5)

    def press(self, node: Node):
        self.shell(f"input tap {node.x} {node.y}")

    def tap(self, text: str):
        self.press(self.see(text))

    def type(self, text: str):
        self.shell("input text " + shlex.quote(text.replace(" ", "%s")))

    def key(self, name: str):
        self.shell(f"input keyevent KEYCODE_{name}")

    def turn(self, sideways: bool):
        self.shell(f"settings put system accelerometer_rotation 0; settings put system user_rotation {int(sideways)}")
        time.sleep(2)

    def shows(self, text: str) -> bool:
        return any(n.text == text for n in self.nodes())

    def scroll_up_to(self, text: str):
        for _ in range(15):
            if self.shows(text):
                return
            self.shell("input swipe 500 600 500 1100 250")
        raise Problem(f"scrolled up, but never saw {text!r}")

    def send(self, text: str):
        """Types a message in the chat and sends it."""
        typed = []
        for _ in range(4):  # a slow emulator can lose a letter
            self.see("Send")
            self.press(next(n for n in self.nodes() if n.kind == "EditText"))
            time.sleep(1)
            self.type(text)
            typed.append(next(n.text for n in self.nodes() if n.kind == "EditText"))
            if typed[-1] == text:
                return self.tap("Send")
            self.keyboard(False)  # after a restart of an app, Android can turn it on again, and it changes words
            self.shell("input keyevent KEYCODE_MOVE_END" + " KEYCODE_DEL" * (len(typed[-1]) + 5))
        raise Problem(f"could not type {text!r}. The field had {typed}")

    def pick_a_picture(self):
        """The newest one in Android's own photo picker. Its words can change between versions of Android."""
        for words in (r"(?i)\b(photo|image|picture|media)\b.*(taken|\d)", r"(Add|Done|Select)( ?\(?\d+\)?)?"):
            end = time.time() + 60
            while True:
                nodes = self.nodes()
                if found := next((n for n in nodes if re.match(words + "$" if words.startswith("(Add") else words, n.text)), None):
                    self.press(found)
                    break
                need(time.time() < end, f"the photo picker shows nothing like {words}: {[n.text for n in nodes if n.text]}")

    def open(self, link: str = ""):
        what = f"-a android.intent.action.VIEW -d {shlex.quote(link)} {APP}" if link else f"-n {APP}/.MainActivity"
        for _ in range(3):
            said = self.shell(f"am start -W {what} 2>&1")
            need("Error" not in said, said)
            if "NotificationShade" not in self.shell("dumpsys window | grep mCurrentFocus; true"):
                return
            self.unlock(PIN)  # the lock screen can come back while a slow emulator is still starting

    def picture(self, name: str):
        self.pictures += 1
        (OUT / f"{self.pictures:02}-{name}.png").write_bytes(self.adb("exec-out", "screencap", "-p"))

    def explain(self):
        """Where everything is, for a failure that can't be seen in the texts alone."""
        print("Middle of each text:", [(n.text[:30], n.x, n.y) for n in self.nodes() if n.text])
        print(self.shell("wm size; wm density; ime list -s; dumpsys input_method | grep -E 'mInputShown|mImeWindowVis' | head -n 4"))

    def save_logs(self):
        (OUT / "logcat.txt").write_bytes(self.adb("logcat", "-d"))
        crashes = self.shell("logcat -d -b crash")
        need(APP not in crashes, f"the app crashed:\n{crashes[-3000:]}")

    def clean_up(self):
        self.shell(f"locksettings clear --old {PIN}")
        self.adb("uninstall", APP)


def quiet_sound() -> bytes:
    file = io.BytesIO()
    with wave.open(file, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16_000)
        w.writeframes(bytes(16_000))
    return file.getvalue()


class SlowModel(BaseHTTPRequestHandler):
    """A stand-in for a model server on this computer. It writes half an answer, and the rest when the test says so."""
    go_on = threading.Event()
    heard: list[int] = []  # how long each recording was, in bytes
    spoken: list[str] = []  # what it was asked to read aloud
    asked: list[str] = []  # each question for the model, as it arrived
    STORY = "Once upon a time" + "\nand then" * 60

    def log_message(self, *args):
        pass

    def do_GET(self):
        found = self.path == "/v1/models"
        self.send_response(200 if found else 404)
        self.end_headers()
        self.wfile.write(b'{"data": [{"id": "stand-in"}]}' if found else b"{}")

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        if self.path == "/v1/audio/transcriptions":
            self.heard.append(len(body))
            self.end_headers()
            return self.wfile.write(b'{"text": "words from my voice"}')
        if self.path == "/v1/audio/speech":
            self.spoken.append(json.loads(body)["input"])
            self.end_headers()
            return self.wfile.write(quiet_sound())
        self.asked.append(body.decode())
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        try:
            for text in (self.STORY, "\nthe end."):
                self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': text}}]})}\n\n".encode())
                self.wfile.flush()
                self.go_on.wait(200)
            self.wfile.write(b'data: {"choices": [{"delta": {}, "finish_reason": "stop"}]}\n\ndata: [DONE]\n\n')
        except OSError:
            pass  # Stop was pressed


class Laptop:
    """A real Laxmana in test mode, with phone access on."""

    def __init__(self, data: Path):
        self.data, self.process, self.url, self.token = data, None, "", ""

    def start(self, provider: str = "fake", version: str = ""):
        """version: what it says about itself, as if there was an update on the laptop."""
        run = ["-c", f"import laxmana, runpy; laxmana.__version__ = {version!r}; runpy.run_module('laxmana', run_name='__main__', alter_sys=True)"]
        self.process = subprocess.Popen(
            [sys.executable, *(run if version else ["-m", "laxmana"]), "serve", "--lan", "--provider", provider, "--data", str(self.data)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        said = []
        for line in self.process.stdout:
            said.append(line)
            if link := re.search(r"(http://127\.0\.0\.1:\d+)/#(\S+)", line):
                self.url, self.token = link.groups()
            if line.startswith("Phone access: https"):
                break
        else:
            raise Problem("Laxmana did not start:\n" + "".join(said))

        def keep_reading(stream):
            with open(OUT / "laxmana.log", "a", encoding="utf-8") as log:
                for line in stream:
                    log.write(line)
        threading.Thread(target=keep_reading, args=[self.process.stdout], daemon=True).start()
        end = time.time() + 20
        while True:
            try:
                return self.call("GET", "/api/status")
            except httpx.TransportError:
                need(time.time() < end, "Laxmana does not answer")
                time.sleep(0.3)

    def call(self, method: str, path: str, body: dict | None = None):
        r = httpx.request(method, self.url + path, json=body, headers={"Authorization": f"Bearer {self.token}"}, timeout=20)
        need(r.is_success, f"{method} {path}: {r.status_code} {r.text[:300]}")
        return r.json()

    def settings(self, **new):
        """Changes data/config.json. It counts from the next start."""
        path = self.data / "config.json"
        old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        path.write_text(json.dumps({**old, **new}), encoding="utf-8")

    def outcomes(self, words: str) -> list[tuple[str, str]]:
        """What the record says about commands with these words, the oldest first: how it went, and who answered."""
        return [(a["outcome"], a["who"]) for a in reversed(self.call("GET", "/api/audit")) if words in (a["args"] or "")]

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            self.process.wait(20)


def use_the_app(phone: Phone, laptop: Laptop, step):
    link = laptop.call("POST", "/api/pair/start")["link"]

    step("refuses to pair with another computer")
    phone.open(re.sub(r"f=[0-9a-f]{64}", "f=" + "0" * 64, link))
    phone.see("Pair with this laptop?")
    phone.tap("Pair")
    phone.see("This is not the laptop you paired with")
    phone.tap("Cancel")
    phone.see("Pair with your laptop")
    need(laptop.call("GET", "/api/devices") == [], "it paired although the certificate was wrong")

    step("says in plain words that it can't reach the laptop")
    phone.open(re.sub(r"(%3A|:)\d+(?=&|$)", r"\g<1>9", link))  # nothing answers on port 9
    phone.see("Pair with this laptop?")
    phone.tap("Pair")
    phone.see("Can't reach the laptop. Is Laxmana running there", part=True)
    phone.tap("Cancel")

    step("pairs")
    phone.open(link)
    phone.see("Pair with this laptop?")
    phone.turn(sideways=True)
    phone.see("Pair with this laptop?")
    phone.turn(sideways=False)
    phone.see("Pair with this laptop?")
    phone.picture("pair")
    phone.tap("Pair")
    phone.see("Ready")
    phone.see("What should I do?")
    phone.picture("ready")
    name = "phone: " + laptop.call("GET", "/api/devices")[0]["name"]  # as the record calls it

    step("chats")
    phone.send("hello from the phone")
    phone.see("You said: hello from the phone", part=True)

    step("shows a request, and a no is a no")
    phone.send("run: echo first")
    phone.see("Let Laxmana run a command?")
    phone.see("echo first")
    phone.picture("request")
    phone.tap("Deny")
    phone.see("Not done: you said no.")
    need(laptop.outcomes("echo first") == [("refused: the user said no", name)], f"the record says {laptop.outcomes('echo first')}")

    step("does nothing with a wrong PIN")
    phone.send("run: echo second")
    phone.see("echo second")
    phone.tap("Allow once")
    phone.see("PIN", part=True)
    phone.picture("pin")
    phone.type(WRONG_PIN)
    phone.key("ENTER")
    time.sleep(3)
    need(laptop.outcomes("echo second") == [], f"a wrong PIN was enough: {laptop.outcomes('echo second')}")

    step("runs it once with the right PIN")
    phone.type(PIN)
    phone.key("ENTER")
    phone.see("The command ran and printed", part=True)
    phone.picture("allowed")
    need(laptop.outcomes("echo second") == [("started", name), ("ok", name)], f"the record says {laptop.outcomes('echo second')}")

    step("does nothing when the PIN is cancelled")
    phone.send("run: echo third")
    phone.see("echo third")
    phone.tap("Allow once")
    phone.see("PIN", part=True)
    for _ in range(3):
        phone.key("BACK")
        time.sleep(1)
        if not any("PIN" in n.text for n in phone.nodes()):
            break
    phone.see("Not allowed:", part=True)
    phone.tap("Deny")
    phone.see("echo third", part=True)
    end = time.time() + 20
    while not laptop.outcomes("echo third") and time.time() < end:
        time.sleep(0.5)
    need(laptop.outcomes("echo third") == [("refused: the user said no", name)], f"the record says {laptop.outcomes('echo third')}")

    step("keeps the newest message in view on a small screen")
    phone.shell("wm size 720x1280; wm density 360")  # 320 x 569, smaller than nearly every phone
    phone.send("run: echo small")
    phone.see("Let Laxmana run a command?")
    phone.see("run: echo small", seconds=10)  # the request takes room from the chat, which must stay at its end
    phone.picture("small")
    phone.tap("Deny")
    phone.see("Ready")

    step("keeps the buttons in reach when a request is long")
    laptop.call("POST", "/api/chat", {"session_id": "main", "text": "run: echo long " + "and longer " * 40})
    phone.see("Allow once")
    phone.picture("long")
    phone.tap("Deny")
    phone.see("Ready")

    step("keeps the buttons in reach while you type")
    phone.keyboard(True)
    phone.open_keyboard()
    phone.type("half a")
    laptop.call("POST", "/api/chat", {"session_id": "main", "text": "run: echo keys"})
    phone.see("Allow once")
    phone.see("half a")
    phone.picture("typing")
    phone.tap("Deny")
    phone.see("Ready")
    phone.keyboard(False)
    for words in ("echo small", "echo long", "echo keys"):
        need(laptop.outcomes(words) == [("refused: the user said no", name)], f"the record says {laptop.outcomes(words)}")
    phone.shell("wm size reset; wm density reset")

    step("is still paired after a restart")
    phone.shell(f"am force-stop {APP}")
    phone.open()
    phone.see("Ready")
    phone.see("Not done: you said no.")

    step("tells you about a request while you use something else")
    phone.key("HOME")
    laptop.call("POST", "/api/chat", {"session_id": "main", "text": "run: echo fourth"})
    end = time.time() + 30
    while "Laxmana needs your approval" not in phone.shell("dumpsys notification --noredact"):
        need(time.time() < end, "no notification came")
        time.sleep(1)
    phone.shell("cmd statusbar expand-notifications")
    phone.see("Laxmana needs your approval")
    phone.picture("notification")
    phone.tap("Laxmana needs your approval")
    phone.see("echo fourth")
    phone.tap("Deny")

    step("finds the laptop again after it was off")
    laptop.stop()
    phone.see("retrying", part=True, seconds=60)
    model = ThreadingHTTPServer(("127.0.0.1", 0), SlowModel)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    here = f"http://127.0.0.1:{model.server_port}/v1"
    laptop.settings(local_url=here, local_model="stand-in", listen={"provider": "local", "url": here, "model": "ears", "language": ""},
                    speak={"provider": "local", "url": here, "model": "mouth", "voice": "calm"})
    laptop.start("local")
    phone.see("Ready", seconds=60)

    step("shows an answer while it is written")
    phone.send("tell me a story")
    phone.see(SlowModel.STORY)
    phone.see("Answering")
    phone.picture("answering")
    need(not phone.shows("tell me a story"), "it does not follow a long answer")

    step("does not pull you away from what you read")
    phone.scroll_up_to("tell me a story")
    SlowModel.go_on.set()
    phone.see("Ready")
    need(phone.shows("tell me a story"), "the end of the answer pulled the chat down")

    step("keeps what was written when you press Stop")
    SlowModel.go_on.clear()
    phone.send("another one")
    phone.see(SlowModel.STORY)
    phone.tap("Stop")
    phone.see(SlowModel.STORY + "\n\n[stopped]")
    phone.see("Ready")
    need(sum("Once upon" in n.text for n in phone.nodes()) == 1, "the answer is on the screen twice")

    step("writes down what you say")
    SlowModel.go_on.set()
    phone.tap("Speak")
    phone.see("Listening")
    phone.picture("listening")
    phone.tap("Done speaking")
    phone.see("words from my voice", part=True)
    need(SlowModel.heard and SlowModel.heard[0] > 10_000, f"the recording was empty: {SlowModel.heard}")

    step("reads an answer aloud")
    phone.tap("Menu")
    phone.tap("Read answers aloud: off")
    phone.tap("Send")
    end = time.time() + 40
    while not SlowModel.spoken:
        need(time.time() < end, "nothing was read aloud")
        time.sleep(0.5)
    need(SlowModel.spoken[0].startswith("Once upon a time"), f"it read {SlowModel.spoken[0][:100]!r}")
    phone.see("Ready")
    phone.tap("Menu")
    phone.tap("Voice")
    phone.see("Chosen there: This computer")
    phone.picture("voice")
    phone.tap("Close")

    step("changes its theme, and keeps it")
    phone.tap("Menu")
    phone.tap("Themes")
    phone.picture("themes")
    phone.tap("Holi")
    phone.tap("Close")
    phone.shell(f"am force-stop {APP}")
    phone.open()
    phone.see("Ready")
    phone.picture("holi")
    phone.tap("Menu")
    phone.tap("About")
    phone.see("Instagram: @laxmanaai")
    phone.picture("about")
    phone.tap("Close")

    step("says when the laptop has a newer version")
    phone.tap("Menu")
    phone.see("About")
    need(not [n for n in phone.nodes() if n.text.startswith("Update to")], "it offers an update although both have the same version")
    phone.key("BACK")
    laptop.stop()
    laptop.start("local", version="99.0.0")
    phone.see("Ready", seconds=90)
    phone.tap("Menu")
    phone.tap("Update to 99.0.0")
    phone.see("Your laptop has version 99.0.0", part=True)
    phone.see("Get the new version")
    phone.picture("update")
    phone.tap("Close")

    step("sends a picture")
    phone.shell("mkdir -p /sdcard/Pictures; screencap -p /sdcard/Pictures/view.png; "
                "content call --uri content://media --method scan_file --arg /storage/emulated/0/Pictures/view.png")
    phone.tap("Add a picture")
    phone.tap("Pictures and videos")
    phone.pick_a_picture()
    phone.see("Remove ", part=True)
    phone.picture("tray")
    phone.tap("Send")
    end = time.time() + 40
    while "data:image/jpeg;base64," not in SlowModel.asked[-1]:
        need(time.time() < end, "the model never got the picture")
        time.sleep(0.5)
    phone.see("Ready")
    phone.picture("sent")

    step("is shut out when the laptop removes it")
    laptop.call("DELETE", f"/api/devices/{laptop.call('GET', '/api/devices')[0]['id']}")
    phone.see("This phone was removed. Pair it again.", seconds=60)
    phone.picture("removed")

    step("forgets the laptop")
    phone.tap("Menu")
    phone.tap("Unpair this phone")
    phone.see("Unpair this phone?")
    phone.tap("Unpair")
    phone.see("Pair with your laptop")


def main(apk: str) -> int:
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True)
    phone, began, doing = Phone(), time.time(), ["gets ready"]

    def step(name: str):
        print(f"ok      {doing[-1]}\n...     {name}", flush=True)
        doing.append(name)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data:
        laptop = Laptop(Path(data))
        try:
            phone.get_ready(apk)
            laptop.start()
            use_the_app(phone, laptop, step)
            step("did not crash")
            phone.save_logs()
            print(f"ok      {doing[-1]}\n\nAll {len(doing)} steps passed in {time.time() - began:.0f} seconds.")
            return 0
        except (Problem, OSError, subprocess.SubprocessError, httpx.HTTPError) as e:
            print(f"FAILED  {doing[-1]}\n{type(e).__name__}: {e}", flush=True)
            for save in (lambda: phone.picture("problem"), phone.explain, phone.save_logs):
                try:
                    save()
                except (Problem, OSError, subprocess.SubprocessError) as more:
                    print(more, flush=True)
            return 1
        finally:
            laptop.stop()
            try:
                phone.clean_up()
            except (Problem, OSError, subprocess.SubprocessError) as e:
                print(f"could not clean up the emulator: {e}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1]))
