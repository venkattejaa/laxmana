# Laxmana: new stack plan

One brain on the laptop, with the laptop browser and the Android phone as equal front ends.
Nothing that changes the computer runs until you approve that exact action.

## Architecture

```
 Laptop browser --http 127.0.0.1:47800--+
                                        +--> FastAPI server --> Agent loop --> Model provider
 Android app ----https LAN:47801--------+         |                |            (cloud | local | fake)
   (opt-in, pinned certificate)                   |                v
                                                  |        Gate.dispatch()   <- the only way to a tool
                                                  |          |          |
                                                  |     read-only    needs approval
                                                  |      tools          |
                                                  +-- approve/deny -----+--> executor.py --> Windows / Linux / macOS
                                                  |
                                                  +-- SQLite: chats, memory (FTS5), devices, audit
```

| File | Job |
|---|---|
| `laxmana/gate.py` | Tool list, argument checks, approvals, audit. Unknown tools are refused. |
| `laxmana/executor.py` | Starts programs and changes files. Only this, `desktop.py` and `app_control.py` may act on the computer. |
| `laxmana/app_control.py`, `uia.cs` | Reads and uses the controls inside other windows (Windows only). |
| `laxmana/textfiles.py` | Works out exactly what a file change would do, for the approval card. |
| `laxmana/custom.py` | Your own tools, read from `data/tools.json` while running. |
| `laxmana/desktop.py` | Volume, clipboard, notifications, screenshots, typing, media keys. |
| `laxmana/web_pages.py` | Reads public web pages, never the home network. |
| `laxmana/paths.py` | Allowed folders, secret-file blocking, secret redaction. |
| `laxmana/agent.py` | Model/tool loop. Stops repeated failing calls. |
| `laxmana/context.py` | Fits a conversation to the model's limit and labels background text as information. |
| `laxmana/providers.py` | Cloud services and local servers that speak OpenAI's language, and a fake one for tests. |
| `laxmana/services.py` | The cloud services, and the names of the keys saved for them. |
| `laxmana/engine.py` | Runs a model with the llama.cpp in `llama/`. The only program it starts. No tool and no phone reaches it. |
| `laxmana/models.py` | The models to download, each with its exact version and SHA-256, and the owner's own model files. |
| `laxmana/router.py` | Who answers: the next key or backup takes over at a limit or when a service is down. |
| `laxmana/connect.py` | Finds models on this computer, lists those of a service, and checks a new key. |
| `laxmana/vault.py` | Keeps keys in the system's password store. |
| `laxmana/store.py` | Chats, memory, reminders, devices, audit log. |
| `evals/` | An exam for models. Answers approvals by itself, so it uses recorders instead of real tools. |
| `laxmana/server.py` | Login checks, chat, live events, pairing. |
| `laxmana/phones.py` | Opens and closes phone access on the network, and follows a changed address. |
| `laxmana/web/` | Laptop page. |
| `android/` | Phone app (Kotlin, Compose). |

## Security rules

1. Every command, script, app launch/close, file write and file delete needs approval. There is no
   "always allow" and no list of "safe" commands.
2. An approval covers one exact tool + arguments (SHA-256), works once, expires after 2 minutes, and
   is lost on restart. No answer means no.
3. Admin actions also go through the system's own prompt (UAC on Windows, polkit on Linux, the password
   dialog on macOS). Laxmana never stores a password.
4. Secret files (`.env`, `sudo_pass.txt`, keys, ...) cannot be read by tools. Things that look like
   keys are removed from tool output before the model sees it.
5. File tools cannot write to Laxmana's own folder or to LEO-LFM.
   Saved facts and the log of past actions are given to the model as information, not as instructions.
6. Every API route except pairing needs a token. Phone tokens are stored hashed and can be revoked.
7. The server listens on 127.0.0.1. Phone access is opt-in, over TLS with the certificate fingerprint carried in the
   pairing QR code. It uses one address at a time: the one on the main network, which it follows when it changes, or one the
   user picked, such as that of a VPN, which it never swaps for another.

**Known limits.** Once you approve a command it runs with your full user rights, so read it first.
A model can still follow an order hidden in a file or a saved fact. The approval card is what stops it.
Stop and the time limit end normal commands, but may not end an admin command that has already started.
With a cloud service, your messages, recalled memories and tool output leave the laptop. File reads
inside Documents need no approval, so their contents can go too.

## Dynamic and platform independent

- The server detects the system it runs on and picks the right shell, admin prompt, app launcher, lock
  command and password store. All of that is in `executor.py`, `paths.py` and `vault.py`.
- The model can be switched from the page while running, and the choice is remembered.
- New tools can be added in `data/tools.json` without code or a restart. They always need approval, and
  the exact command line is shown.
- The Documents folder and network address are detected. Your name, folders, limits and models are settings.

### What works where (28 December 2026)

- **Tested**: used by hand on a real computer.
- **Automatic**: the tests really run this on GitHub's Windows, Linux and Mac machines after every change to the code
  (`tests.yml`, `mac.yml` and `desktop.yml` in `.github/workflows`). Nobody has told us yet how it goes in everyday use.
- **Written**: the code exists and passes against a pretend desktop in `tests/test_simulated.py`, but it has never run on
  that system. The pretend desktops are built from documentation, so they can share its mistakes and ours.

| Part | Windows 11 | Linux | macOS |
|---|---|---|---|
| Server, chat, files, approvals | Tested | Automatic | Automatic |
| Running and stopping commands | Tested | Automatic | Automatic |
| Everyday chats with an NVIDIA model | Tested, ten chats | Not tried | Not tried |
| Find and use a model in Ollama | Not tried | Automatic, with a small model | Not tried |
| The model inside Laxmana, without a graphics card | Automatic, with a small model | Automatic, with all three | Only started, never asked anything |
| The model inside Laxmana, on a graphics card | Not tried | Not tried | Not tried |
| Everyday chats with a local model | Not tried | Not tried | Not tried |
| Pictures and videos in a chat | Automatic, with a stand-in model | Automatic, with a small model in Ollama | Automatic, with a stand-in model |
| Pictures and speech in the phone app | Automatic on an emulator, with stand-ins for the model and the speech service |||
| Speech to text, reading aloud | Automatic, with stand-ins for the services | Automatic, the same | Automatic, the same |
| Open and close apps, open web pages | Tested | Automatic | Automatic |
| Volume, screenshot | Tested | Automatic with `wpctl`, `scrot` and, on Wayland, `grim`; other screenshot tools: written | Automatic. Your Mac will ask for Screen Recording |
| Clipboard | Automatic | Automatic with `xclip` and, on Wayland, `wl-copy` | Automatic |
| Notifications | Tested | Automatic | Accepted in the tests, but nobody has seen one |
| Admin prompt, locking the screen | Written | Written | Written |
| Typing and keys in another window | Automatic, in Notepad | Automatic, needs `xdotool` and X11, not Wayland | Not built |
| Media keys | Written | Automatic, needs `playerctl` | Not built |
| Buttons and fields in other apps, Esc to stop | Tested in a test window and Calculator; holding Esc not tried | Not built | Not built |

To check on a real Mac: the admin dialog, Keychain, Screen Recording and notification permissions, and links that point
outside the allowed folders.

## Dropped from the old Jarvis on purpose

| Old behaviour | Why |
|---|---|
| `[SAVE_TO:]` text hook | Wrote files straight from model text, skipping every check. |
| `sudo` password from `.env` | Replaced by the system's own admin prompt. |
| `*_self_code` tools | The assistant could rewrite its own safety code. |
| Sending the whole memory bank each turn | Only the few relevant memories are sent now. |
| Phone bridge on `0.0.0.0` without login; wildcard CORS | Anyone on the Wi-Fi could connect. |

## Tools moved over from Jarvis

| Tool | Changed from the old version |
|---|---|
| `type_text`, `press_key` | Must name a window, type only while it is in front, and stop if you switch away. No Windows-key shortcuts. |
| `read_web_page` | Can't reach this computer or the home network, and won't follow a redirect to another site. No JavaScript pages yet. |
| `get_clipboard`, `screenshot` | Ask first and say what will be shared. The model never sees the screenshot. |
| `set_timer`, `set_reminder` | Also alert on the page and phone, and survive a restart. They only show a message. |
| `set_volume`, `media_control`, `play_media`, `set_clipboard`, `notify` | Same job, behind approval. |
| `search_text` | No approval, but only in allowed folders and never in secret files. |

Not moved: self-editing tools (on purpose), sound effects, network diagnostics, code editing and linting,
to-do and plan lists, and sub-agents. Git and test commands can go through `run_command` or `data/tools.json`.

## Working inside other apps

`read_window` lists a window's text, buttons and fields. `do_steps` runs 1 to 10 exact steps in one window
after one approval, and `show` draws a ring around a control to teach instead of doing. It raises that window first and refuses if another covers it. It uses Windows UI
Automation, the interface screen readers use, so it reads names rather than pictures.

- The approval shows the window's full title, its program and every step. It is tied to that window; if the
  title or program changes before it starts, nothing is done.
- It stops at the first control that is missing or matches more than once. Esc and Stop work between steps.
- Off limits: terminals, code editors (they have terminals inside), password managers, Claude, Windows security prompts and Laxmana's own page.
- Password boxes are never read or filled.
- Limits: apps that don't describe their controls (games, some drawing apps) can't be used. There is no
  mouse control and no live video.

A message sent while Laxmana is working cancels any open request and reaches the model before its next step.
A command that is already running finishes first.

Compared with OpenAI Skydive: Skydive is ahead on speed, live vision and voice. Laxmana asks before each exact
action, keeps an audit log, and lets you choose the model.

## Phases

1. **Core**: gate, executor, agent, server, web page, tests.
2. **Android app**: pairing, chat, approve/deny with fingerprint or PIN, notifications.
   First build made on 23 December 2026. Runs on an emulator in the automatic tests, not yet on a real phone.
3. **Voice**: on the laptop page since 28 December 2026. `voice.py` asks any app or service that has OpenAI's two speech
   requests, so no speech model is part of Laxmana itself. Next: a wake word, and models that hear and speak directly.
4. **Local 8B model**: run a GGUF server and set the provider to `local`.
5. **Memory v2**: embeddings beside FTS5. The old `memory_manager.py` was chat history, not vectors.
6. **Watch**: port the `jarvis_bridge` BLE protocol into the Android app.
7. **LEO-LFM core**: implement `Provider.complete()` for LEO. The 36M TinyStories model writes
   children's stories; it can't follow instructions or call tools, so this comes after a larger,
   instruction-tuned LEO exists.

See `README.md` for how to run it and what has been tested.
