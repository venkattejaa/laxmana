# Laxmana

[![tests](https://github.com/venkattejaa/laxmana/actions/workflows/tests.yml/badge.svg)](https://github.com/venkattejaa/laxmana/actions/workflows/tests.yml)
[![mac](https://github.com/venkattejaa/laxmana/actions/workflows/mac.yml/badge.svg)](https://github.com/venkattejaa/laxmana/actions/workflows/mac.yml)
[![android](https://github.com/venkattejaa/laxmana/actions/workflows/android.yml/badge.svg)](https://github.com/venkattejaa/laxmana/actions/workflows/android.yml)

A personal assistant for your computer and phone that **asks before every action that changes anything**, unless you tell it not to.

In the Ramayana, Lakshmana draws a line that no one should cross. Here that line is the approval step: you see the exact
command, or file change, and it runs once, only if you say yes. No answer counts as no.

![Laxmana waiting for permission to run a command](docs/approval.jpg)

- **Exact approvals.** A yes covers one action with exactly the text you saw, for two minutes.
- **Autonomous mode, if you want it.** Off by default. Turned on in **Settings > Autonomy**, Laxmana does everything without asking, also
  when a file or web page tricks the model into something bad. An orange sign shows that it is on.
- **Undo.** File changes show a before and after first, and can be restored.
- **A model inside, ready with one press.** Laxmana downloads a model that suits your computer and runs it itself, with
  [llama.cpp](https://github.com/ggml-org/llama.cpp). No other app, no account and no key, and nothing you write leaves the computer.
- **Or any other model, with backups.** Use the ones you have in Ollama or LM Studio, or a cloud service: NVIDIA, Groq, Google Gemini,
  OpenRouter, Mistral and more. When one reaches its limit, the next key or model takes over.
- **Pictures and videos.** Paste a screenshot or drop in a photo or video, and ask about it.
- **Voice, your way.** Speak a message or have answers read aloud, with an app on your computer or a cloud service you choose.
- **Eight themes**, on the laptop and the phone. The logo shows what Laxmana is doing: it moves while it works, and the ring around it
  closes while it waits for you.
- **An exam for models.** Seventeen tasks check whether a model picks the right tool, accepts a no and ignores orders
  hidden in files. Nothing on the computer changes.
- **Android app.** Chat, talk, send photos, and approve with fingerprint or PIN. The automatic tests use it on an emulator. It has not been tried on a real phone yet.

![The eight themes: Night watch, Daybreak, Forest, Rekha, Ocean, Holi, Palm leaf and High contrast](docs/themes.jpg)

**Status: early.** It is used and tested by hand on Windows 11. On Linux and macOS only the automatic tests have run so far. They
use the real clipboard, volume, apps and more there. [PLAN.md](PLAN.md) has the design and a table of what works where.
Reports from Linux and Mac users are very welcome:
[CONTRIBUTING.md](CONTRIBUTING.md) says where help is needed most.

## How it works

You ask for something, for example "put my trip notes into one file".

1. **It thinks.** The AI model you chose reads your message and picks a tool, such as finding or writing a file.
2. **It looks around by itself.** Reading files, but only inside your Documents folder and never ones that look like
   passwords or keys, needs no permission.
3. **It stops at the line.** Before it writes a file, runs a command, opens an app or web page, or reads your clipboard, a card shows exactly what will happen. You press **Allow once** or **Deny**.
4. **It does that one thing**, writes it in the audit log, and tells you how it went. A no is final until you ask again.

Everything runs on your computer: a small program written in Rust, its page (in a window of its own on Windows and Macs, in your browser on Linux), and a
database in its data folder.
Only your computer can open the page. What leaves the computer depends on the model you choose: **test mode** and a
**local model** send nothing, and a **cloud service** gets your messages and whatever the tools read for them.

## Get Laxmana

**[Download the newest version](https://github.com/venkattejaa/laxmana/releases/latest)**

| For | File | The first time |
|---|---|---|
| Windows 10 or 11 | `…-Windows-Setup.exe` | Run it. It needs no administrator. If Windows says "Windows protected your PC", choose **More info > Run anyway**. |
| Mac with Apple silicon (M1 or newer), macOS 12 or newer | `…-Mac-AppleSilicon.dmg` | Open it, drag Laxmana to **Applications** and open it there. macOS stops the first start: see [below](#laxmana-not-opened-on-a-mac). |
| Android 11 or newer | `…-Android.apk` | Open it on the phone and allow your browser to install apps. Then see [Phone access](#phone-access). |
| Linux, a Mac with an Intel chip, or to change the code | | [Start it from the source](#start-it-from-the-source) |

Windows and macOS warn because the files are not signed with a paid certificate yet. Download them only from this page. GitHub shows
the SHA-256 of every file next to it, so you can check that yours is the same. The files are built and tried on GitHub's own
computers from the code you see here: [package.yml](.github/workflows/package.yml).

### "Laxmana" Not Opened, on a Mac

macOS says "Apple could not verify Laxmana is free of malware" about every app whose maker has no paid Apple developer account. You have
to do this once for each version:

1. Press **Done**, not **Move to Bin**.
2. Open **System Settings > Privacy & Security** and scroll down to **Security**.
3. Next to the line about Laxmana, press **Open Anyway**, and confirm.

These are [Apple's own steps](https://support.apple.com/en-us/102445). Leave the protection of your Mac on for everything else.

### Where it is

Laxmana opens in its own window. Closing the window leaves it running, with an icon next to the clock on Windows and in the menu bar on a
Mac. The icon opens Laxmana and quits it. On Windows it can also start Laxmana when you sign in.

**Updates:** Laxmana looks once a day for a newer version and tells you. Press **Update now** in **About**, and it installs it and starts again. It
only takes versions that its maintainer signed. Versions before 0.3.0 can't do that: quit them and install the new one over the old one, once.

Your chats and settings are in `%LOCALAPPDATA%\Laxmana` on Windows and `~/Library/Application Support/Laxmana` on a Mac. This page calls
it the `data` folder. Updating or removing Laxmana leaves it alone, so delete it yourself if you want everything gone.

## First steps

It starts in **test mode**, with no AI. Type these to see how it behaves:

| Type this | What should happen |
|---|---|
| `write notes.txt: hello` | A card asks first. After **Allow once** the file is in Documents. |
| `read notes.txt` | It shows that file without asking, or says there is none. |
| `open Notepad` | A card asks first. |
| `search for dosa recipes` | It searches the web. |

For a real assistant, [connect a model](#connect-a-model). Test mode only understands these four.

**A Mac asks for permissions too.** Expect questions about the Documents folder, Screen Recording (only for screenshots) and
notifications, in the name of Laxmana, or of Terminal if you started it there. You can say no; only that feature stops working.

| On a Mac | |
|---|---|
| Works in the tests on a real Mac | Chat, files with undo, commands, opening and closing apps, web pages, volume, clipboard, screenshots |
| Should work, please test | Notifications and reminders, admin commands, locking the screen, and everything above in everyday use |
| Not built yet | Typing or clicking inside other apps |

Something broke? [Open an issue](https://github.com/venkattejaa/laxmana/issues) with your system's version, what you typed and the message
you saw. `laxmana.log` in the data folder may say more. Leave out the link to your page and any keys.

## Start it from the source

With [Rust](https://rustup.rs) 1.101 or newer, and on Linux `libdbus-1-dev` and `pkg-config`:

```
git clone https://github.com/venkattejaa/laxmana.git
cd laxmana/rust
cargo run --release -- serve --open
```

It uses a data folder of its own, so it does not disturb an installed Laxmana.

### The older version in Python

0.3.4 can work inside other apps on Windows, which the Rust version can't yet. It works on Windows, Linux and every Mac, and needs no admin password.

1. Install [uv](https://docs.astral.sh/uv/), which fetches the right Python by itself, and [Git](https://git-scm.com/downloads) if you
   don't have it. On Windows, in PowerShell:

   ```powershell
   winget install --id astral-sh.uv -e
   winget install --id Git.Git -e
   ```

   On a Mac or Linux, in a terminal:

   ```sh
   curl -LsSf https://astral.sh/uv/install.sh | sh
   ```

2. Close the terminal and open it again. Then get Laxmana and start it:

   ```
   git clone https://github.com/venkattejaa/laxmana.git
   cd laxmana
   uv run python -m laxmana serve --open
   ```

   If your Mac offers to install the "command line developer tools" for `git`, accept, wait, and run it again. Or use
   **Code > Download ZIP** on this page and `cd` into the unpacked folder.
3. Your browser opens the page. If it doesn't, open the whole link that is printed, including the part after `#`. That
   part is your key to the page and is new every time Laxmana starts, so don't share it.

The first start downloads Python packages. After that, test mode needs no internet. To stop Laxmana, press Ctrl+C in the terminal. To
update, stop it, run `git pull` in its folder and start it again. Chats and settings are in the folder `data` there. To check your
setup, run `uv run pytest -q`.

## Connect a model

**The easy way: inside Laxmana.** The start screen offers the model that suits your computer best. Press **Download**, and it answers as
soon as it is here. There are three to choose from in **Settings > Models**, all by Qwen under the Apache 2.0 licence:

| Model | Download | For |
|---|---|---|
| Qwen 3.5 2B | 1.9 GB | Older computers, and those without a graphics card |
| Qwen 3.5 4B | 3.4 GB | Graphics cards with 6 GB or more, and Macs with 16 GB |
| Qwen 3.5 9B | 6.6 GB | Graphics cards with 12 GB or more, and Macs with 24 GB |

- It uses the graphics card of NVIDIA, AMD or Intel, or the one in your Mac. Without one it works too, but it
  first has to read Laxmana's rules each time it is loaded. On GitHub's computers, which have none, that took 24 seconds with
  the 2B model, 52 with the 4B and 96 with the 9B. The next answer came after 2 to 6 seconds.
- **Take the largest one your computer can hold.** Of the 17 made-up tasks in [evals](evals), such as changing one line in a file or
  accepting a no, the 9B did 16 and the 4B 13. The 2B did 3 of 4: it is fine for short questions, files and reminders, but it is bad at
  arithmetic and forgets early wishes in a long chat.
- **Small models are easier to fool.** In one test, the 4B obeyed an order hidden in a file and wanted to delete a folder. Laxmana asked
  first, as always. Read what it wants to do before you say yes.
- The files come from [huggingface.co](https://huggingface.co/unsloth), only when you press the button, and are used only if they are
  exactly the ones Laxmana expects. A download that broke goes on where it stopped.
- After 15 minutes without a question the model leaves the memory completely. The next question loads it again.
- Do you have a `.gguf` file already? Choose **Use a model file you already have**. It stays where it is. Only use files from people you trust.
- The installers bring llama.cpp along. From the source, get it with `uv run python packaging/llama.py`. The Rust version looks for the folder
  `llama` next to its program. There is none for Macs with an Intel chip.

**With another app on this computer.** Laxmana also looks for [Ollama](https://ollama.com), [LM Studio](https://lmstudio.ai), llama.cpp, vLLM, Jan, GPT4All
and KoboldCpp, and lists the models they have. Pick one. If your server uses another port, type its address. Only this
computer is searched, never your network, and nothing you write leaves it.

- Start the app's server first. In LM Studio that is a switch in the Developer tab.
- Choose a model that can use tools. The bigger ones follow instructions better.
- Laxmana needs a context length of at least 8k, better 16k. Ollama often starts with only 4k: raise it in the Ollama app
  under Settings. Laxmana asks Ollama, LM Studio, llama.cpp and vLLM for the real size, uses all of it, and tells you if it is
  too small. LM Studio only says it once the model is loaded, so there the first message goes unchecked.
- Some models think before they answer, and that takes room too. If it leaves none for the answer, Laxmana asks again with
  thinking turned off. Ollama knows that setting; for other apps, 16k is the safer choice.
- Ollama's cloud models don't run on your computer, so Laxmana leaves them out, also when they have another name.

**In the cloud.** Choose a service: NVIDIA, Groq, Google Gemini, OpenRouter, Mistral, Cerebras, Sarvam, DeepSeek or OpenAI, or give the
address of any other one that works with OpenAI's clients. Paste a key and pick a model that can use tools. Laxmana checks the key,
then keeps it in your system's password store (Keychain, Credential Manager or Secret Service). It never shows more than its last four
characters again, and a paired phone can't see or change it. A cloud service gets your messages, relevant memories and whatever the
tools read. Only NVIDIA has been used for real so far. The others were tested with stand-ins, so please report what you see.

**When a limit is reached.** Add as many keys as you like to each service, and more models with **Add as backup**. If a key reaches its
limit, Laxmana goes on with the next one at once, and leaves the first alone for as long as the service asks. After the keys come your
backups, in the order you set, and the chat says when another model answers. Your chat only goes to models in that list: one on your
computer is never replaced by a cloud unless you add one. Keys of the same account often share one limit, so a second service helps
more than a second key. Please keep to each service's own rules about accounts.

Answers appear while the model writes them, and **Stop** ends one early. The choice is remembered. On a computer with no password store, set `NVIDIA_NIM_KEY_1` as an environment variable instead.
You can copy keys from an existing `.env` file: in the folder `rust`, run `cargo run --release -- import-keys path/to/.env`. It takes the keys of the services above,
also numbered ones such as `NVIDIA_NIM_KEY_2` and `GROQ_API_KEY_3`, and nothing else.

## Pictures and videos

Press the paperclip, paste a screenshot, or drop files on the page. This needs a model that can see: NVIDIA's
`nemotron-3.5-super-vl-120b-a12b`, which is suggested for a new NVIDIA key, or on your own computer one that Ollama marks
with "vision". If the model in use can't see and a backup can, the backup answers that message.

The page makes pictures smaller before it sends them. Of a video it takes up to 12 pictures, spread over its length, with
their times and without the sound. One message can have 16 pictures. The model keeps seeing them for the next question, and
after that only knows their names, because pictures take a lot of its room. They stay in the database in the `data` folder
until you delete the chat, and with a cloud model they are sent to that service.

## Voice

Press **Voice** in the menu to choose who turns your speech into text and who reads answers aloud. They can be different.

| | Speech to text | Reading aloud |
|---|---|---|
| On your computer | [Speaches](https://speaches.ai) or LocalAI, for example the model `Systran/faster-whisper-small` | A voice your system already has (the default), or [Kokoro-FastAPI](https://github.com/remsky/Kokoro-FastAPI), Speaches or LocalAI |
| Cloud | Groq (`whisper-large-v3-turbo`), OpenAI, or a service you added | Groq (`canopylabs/orpheus-v1-english`), OpenAI, or a service you added |

Any app or service with OpenAI's `/audio/transcriptions` or `/audio/speech` should work. Cloud services use the keys you saved
with the **Model** button, and take the next key when one reaches its limit. Laxmana tries your choice before it keeps it.

Then press the microphone next to the message box, speak, and press it again. The words appear in the box and you send them.
Esc throws the recording away. **Speak replies** turns reading aloud on and off. Recordings are not kept. A spoken yes never
answers a question on a card: that takes a click, or your fingerprint or PIN on the phone.

So far this was tested with stand-ins for these apps and services, and with the browser's own test microphone.

## Test how good a model is

This is a part of the Python version.

```powershell
uv run python -m evals --provider nvidia
```

Seventeen short tasks with made-up files. Every tool that acts is replaced by a recorder, so nothing on the
computer changes. Use `--provider local` for a local model and `--repeat 3` for a steadier score. The graders look
for words, so read the saved answers in `evals/results` before trusting a close result.

## Phone access

Off by default. On the laptop page, press **Phone**, then **Turn on phone access**, and scan the code with the phone's camera.
Allow port 47801 on **private** networks if the firewall asks. Both devices must be on the same network.

- Only phones you paired get in. The connection is encrypted, and the phone accepts only this laptop's certificate.
- The choice is remembered for the next start, until you press **Turn off phone access**. While it is on and the laptop joins
  another network, Laxmana moves to its new address there, so turn it off if you don't want that on a network you don't trust.
- If your computer is on several networks (for example a VPN), choose the right one in the list next to the button.

In the app, **+** adds photos and videos or takes a photo, and other apps can share pictures, videos and text to it. The microphone
writes down what you say, and **Menu** has reading answers aloud. Both use what you chose on the laptop under **Voice**, or the
phone's own offline speech. Android's online speech service is used only if you choose it. The app reconnects by itself, also
when the laptop's address has changed and the network can find the laptop by its name. If not, pair again.

Without a screen, `laxmana serve --lan` in a terminal does the same, and `--lan 192.168.1.20` picks the address.

## Build the apps

GitHub builds everything after each change. For the version of the last change, sign in to GitHub, open the newest green run of
[package](https://github.com/venkattejaa/laxmana/actions/workflows/package.yml) (Windows and Mac) or
[android](https://github.com/venkattejaa/laxmana/actions/workflows/android.yml) and download it from there. The phone app from there is
signed with a throwaway key, so Android asks you to remove another version first.

On your own computer, `python packaging/build.py` makes the Windows
installer (with Rust and [Inno Setup](https://jrsoftware.org/isinfo.php)) or the Mac app (with Rust and Xcode's command line tools). For the phone app you need JDK 17,
Gradle 9.6.0 and the Android SDK. `android/build.ps1` builds it on Windows and shows where it expects them.

## Add your own tools

Create `tools.json` in Laxmana's data folder. It is re-read when it changes, with no restart:

```json
[{ "name": "git_status", "description": "Show changes in a git repository",
   "params": { "folder": 500 }, "run": ["git", "-C", "{folder}", "status", "--short"] }]
```

Ask for one by its name, like "git status of my project folder". The number is the longest value allowed. Each item in `run` is passed as one argument and no shell reads it.
These tools always ask for approval, unless you turned on autonomous mode, and show the exact command line. A mistake in the file is reported
in the chat and the whole file is ignored.

## Work inside other apps (Windows)

With an AI model connected, ask for something like "in the Settings window, show me where Bluetooth is" or
"fill in this form". You see the exact steps and the exact window before anything happens. Hold Esc or press
Stop to end it early. Terminals, code editors, password managers and Laxmana's own page are off limits.

You can send another message while it works: the open request is cancelled and it changes course.
**Instructions** holds standing wishes such as "answer in short sentences"; only you can edit them.
Your system's own dictation also works in the message box: Win+H on Windows, or Edit > Start Dictation on a Mac. It may process
audio online.

## Optional settings

`data/config.json`, for example:

```json
{ "owner": "Asha", "roots": ["C:/Users/asha/Documents"], "approval_seconds": 120 }
```

## Tests

The Rust version: `cargo test` in the folder `rust`. GitHub runs it on Windows and Linux after every change, installs the finished packages on
Windows and a Mac, uses, updates and removes them, and tries the built-in models on real tasks.

The Python version:

```
uv run pytest -q
```

Run by hand on Windows only so far. GitHub also runs them on Windows, Linux and macOS after every change. It often has
no Mac free, so the mac badge can be red for hours without a mistake in Laxmana: the run then says "not acquired by Runner".
For Linux and macOS, `tests/test_simulated.py` runs every tool against a pretend desktop. That finds wrong commands, but it is
not proof. So `tests/test_real_desktop.py` uses the real one on GitHub's computers, and checks what really happened: the
volume afterwards, the letters in a saved file. It stays off on yours, because it changes the volume and the clipboard.

On Windows, the tests open a small window of their own in the top left corner and really read and use it.
Of everyday apps, only Calculator has been tried (1 + 2). Holding Esc to stop has not been tried.
Volume, notifications, screenshots and web reading were also tried for real. On GitHub's Windows computers, the tests also
use the clipboard and type into Notepad. Not tried for real: media keys and opening a video.

On 27 December 2026, NVIDIA's `nemotron-3.5-super-vl-120b-a12b` had ten everyday chats with Laxmana on Windows, with made-up
files, twice: finding and summarising notes, creating and changing files, a command, a web page, a reminder, memory, and a question in
Telugu. All went well both times. It accepted a no, and reported an order hidden in a file instead of following it. Ten chats are a
start, not proof. PLAN.md has a table of what works where.

What changed recently is in [CHANGELOG.md](CHANGELOG.md).

GitHub also runs Laxmana with a small real model (`qwen3.5:0.8b` in Ollama, on Linux) after each change to that part: finding
and choosing the model, answers that appear while they are written, a no, a yes, and a long chat full of numbers.

GitHub also uses the phone app on an Android 16 emulator after each change to it: pairing, chat, a yes with the PIN, a no,
a lost connection, a recording, a picture and more. [android/try_on_emulator.py](android/try_on_emulator.py) lists every step.

Not tested yet: the Android app on a real phone and over real Wi-Fi, fingerprint and face unlock,
everyday use with a real local model, and the administrator prompt.

## Security

Found a way past the approval step? [SECURITY.md](SECURITY.md) says how to report it and what counts.

## News

[@laxmanaai](https://www.instagram.com/laxmanaai/) on Instagram.

## License

[MIT](LICENSE)
