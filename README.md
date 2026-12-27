# Laxmana

[![tests](https://github.com/venkattejaa/laxmana/actions/workflows/tests.yml/badge.svg)](https://github.com/venkattejaa/laxmana/actions/workflows/tests.yml)
[![mac](https://github.com/venkattejaa/laxmana/actions/workflows/mac.yml/badge.svg)](https://github.com/venkattejaa/laxmana/actions/workflows/mac.yml)
[![android](https://github.com/venkattejaa/laxmana/actions/workflows/android.yml/badge.svg)](https://github.com/venkattejaa/laxmana/actions/workflows/android.yml)

A personal assistant for your computer and phone that **asks before every action that changes anything**.

In the Ramayana, Lakshmana draws a line that no one should cross. Here that line is the approval step: you see the exact
command, file change or click, and it runs once, only if you say yes. No answer counts as no.

![Laxmana waiting for permission to run a command](docs/approval.jpg)

- **Exact approvals.** A yes covers one action with exactly the text you saw, for two minutes. There is no "always allow".
- **Undo.** File changes show a before and after first, and can be restored.
- **Your choice of model, with backups.** Use the ones on your computer, such as in Ollama or LM Studio, or a cloud service: NVIDIA,
  Groq, Google Gemini, OpenRouter, Mistral and more. When one reaches its limit, the next key or model takes over.
- **Pictures and videos.** Paste a screenshot or drop in a photo or video, and ask about it.
- **Voice, your way.** Speak a message or have answers read aloud, with an app on your computer or a cloud service you choose.
- **An exam for models.** Seventeen tasks check whether a model picks the right tool, accepts a no and ignores orders
  hidden in files. Nothing on the computer changes.
- **Android app.** Chat, talk, send photos, and approve with fingerprint or PIN. The automatic tests use it on an emulator. It has not been tried on a real phone yet.

**Status: early.** It is used and tested by hand on Windows 11. On Linux and macOS only the automatic tests have run so far. They
use the real clipboard, volume, apps and more there. [PLAN.md](PLAN.md) has the design and a table of what works where.
Reports from Linux and Mac users are very welcome:
[CONTRIBUTING.md](CONTRIBUTING.md) says where help is needed most.

## How it works

You ask for something, for example "put my trip notes into one file".

1. **It thinks.** The AI model you chose reads your message and picks a tool, such as `search_files` or `write_file`.
2. **It looks around by itself.** Reading files, but only inside your Documents folder and never ones that look like
   passwords or keys, needs no permission.
3. **It stops at the line.** Before it writes a file, runs a command, opens an app or web page, or reads your clipboard
   or windows, a card shows exactly what will happen. You press **Allow once** or **Deny**.
4. **It does that one thing**, writes it in the audit log, and tells you how it went. A no is final until you ask again.

Everything runs on your computer: a small Python server, a page in your browser, and a database in the `data` folder.
Only your computer can open the page. What leaves the computer depends on the model you choose: **test mode** and a
**local model** send nothing, and a **cloud service** gets your messages and whatever the tools read for them.

## Start it on a Mac

Laxmana is new on the Mac, so expect rough edges and please report them. It needs no admin password.

1. Open **Terminal** and install [uv](https://docs.astral.sh/uv/), which fetches the right Python by itself:

   ```sh
   curl -LsSf https://astral.sh/uv/install.sh | sh
   ```

2. Close Terminal and open it again. Then get Laxmana and start it:

   ```sh
   git clone https://github.com/venkattejaa/laxmana.git
   cd laxmana
   uv run python -m laxmana serve --open
   ```

   If your Mac offers to install the "command line developer tools" for `git`, accept, wait, and run it again. Or use
   **Code > Download ZIP** on this page and `cd` into the unpacked folder.
3. Your browser opens the page. If it doesn't, open the whole link that is printed, including the part after `#`. That
   part is your key to the page and is new every time Laxmana starts, so don't share it.
4. It starts in **test mode**, with no AI. Type these to see how it behaves:

   | Type this | What should happen |
   |---|---|
   | `hello` | It repeats your message. |
   | `run: echo hello` | A card asks first. After **Allow once** you see `hello`. |
   | `run: sleep 30` | Allow it, then press Esc twice. It stops. |
   | `read: notes.txt` | It shows that file from Documents without asking, or says there is none. |

5. For a real assistant, [connect a model](#connect-a-model). Test mode only understands `run:` and `read:`.

To stop Laxmana, press Ctrl+C in Terminal. To remove it, delete the folder.

**Your Mac will ask for permissions too.** Expect questions about the Documents folder, Screen Recording (only for
screenshots) and notifications, all in Terminal's name. You can say no; only that feature stops working.

| On a Mac | |
|---|---|
| Works in the tests on a real Mac | Chat, files with undo, commands, opening and closing apps, web pages, volume, clipboard, screenshots |
| Should work, please test | Notifications and reminders, admin commands, locking the screen, and everything above in everyday use |
| Not built yet | Typing or clicking inside other apps, and media keys |

Something broke? [Open an issue](https://github.com/venkattejaa/laxmana/issues) with your macOS version, what you typed and
the message you saw. Leave out the link from step 3 and any keys. Running `uv run pytest -q` and adding its last lines helps a lot.

## Start it on Windows or Linux

1. Install [uv](https://docs.astral.sh/uv/), which fetches the right Python by itself, and [Git](https://git-scm.com/downloads)
   if you don't have it. On Windows, in PowerShell:

   ```powershell
   winget install --id astral-sh.uv -e
   winget install --id Git.Git -e
   ```

   On Linux, install Git with your package manager, and uv with:

   ```sh
   curl -LsSf https://astral.sh/uv/install.sh | sh
   ```

2. Close the terminal and open it again. Then get Laxmana and start it:

   ```
   git clone https://github.com/venkattejaa/laxmana.git
   cd laxmana
   uv run python -m laxmana serve --open
   ```

3. Go on with steps 3 to 5 above. The first start downloads Python packages. After that, test mode needs no internet.

**To update later,** stop Laxmana, run `git pull` in its folder and start it again. Your chats and settings stay.

## Connect a model

Press **Model** in the menu on the left (or **Connect a model** on the start screen).

**On this computer.** Laxmana looks for [Ollama](https://ollama.com), [LM Studio](https://lmstudio.ai), llama.cpp, vLLM, Jan, GPT4All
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
To copy keys from an existing `.env` file, run `uv run python -m laxmana import-keys path/to/.env`. It takes the keys of the services above,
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

Without a screen, `uv run python -m laxmana serve --lan` does the same, and `--lan 192.168.1.20` picks the address.

## Build the Android app

You need JDK 17, Gradle 9.6.0 and the Android SDK. `android/build.ps1` shows where it expects them. On Windows:

```powershell
powershell -ExecutionPolicy Bypass -File android\build.ps1
```

The app is `android/app/build/outputs/apk/debug/app-debug.apk`. It is a test build, for your own phone only.

**Without building it:** GitHub keeps a test build of the newest version. Sign in to GitHub, open the newest green run on the
[android page](https://github.com/venkattejaa/laxmana/actions/workflows/android.yml) and download `laxmana-android-test-build`.
Each of these builds is signed with a different throwaway key, so remove the old app before you install a newer one.

## Add your own tools

Create `data/tools.json`. It is re-read when it changes, with no restart:

```json
[{ "name": "git_status", "description": "Show changes in a git repository",
   "params": { "folder": 500 }, "run": ["git", "-C", "{folder}", "status", "--short"] }]
```

The number is the longest value allowed. Each item in `run` is passed as one argument and no shell reads it.
These tools always ask for approval and show the exact command line. A mistake in the file is reported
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

## License

[MIT](LICENSE)
