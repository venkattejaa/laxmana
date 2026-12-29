# Laxmana in Rust

Written from scratch. The Python version is only a reference for the protocol (the page and the phone app stay) and for the security rules.

## Why

Three real chats with a 9B model on a laptop, 28 December 2026:

| Asked | What happened | Cause |
|---|---|---|
| "check my unsaved notes and save them" | searched project files, then "I have saved them for you" | no tool reaches Notepad's unsaved tabs; nobody compared the answer with what had run |
| "open Notepad" | failed four times | only classic shortcuts were known, not Store apps |
| "research on LLMs", "go ahead", "search naa" | "I'll search…" three times, no search | there was no web search; a promise was accepted as an answer |

A small model is good at one clear step and bad at choosing among 33 tools, at long plans and at remembering what really happened. So the
program does those parts.

## How a message is handled

```
message -> Route -> Work -> Check -> answer
```

1. **Route.** Decides what kind of request it is: talk, web, research, files, notes, apps, computer, reminders. Clear words decide at once.
   Otherwise the model answers one small question whose answer can only be one of the kinds (a JSON schema, which llama.cpp enforces).
   "go ahead" and "search naa" belong to the request before them.
2. **Work.** The model gets only the tools of that kind, 3 to 9 instead of 33, and one that asks for another kind.
   Research is not left to the model: the program asks it for search words, searches, reads the best pages at the same time, picks the
   parts that fit the question and the room of the model, and lets it write from those with numbered sources.
3. **Check.** Every tool reports to a ledger what it did: looked, changed (what), failed (why), refused. The answer is compared with it:
   - it says something is saved, sent, deleted or set, and the ledger has no such change
   - it says what it will do, and nothing ran
   - it repeats the answer before
   - it gives a link that no tool returned
   - it says it can't see something that a tool can look at
   The model gets one chance to put it right. After that the program adds the truth itself.

A step that fails shows why, on the page and on the phone.

## Rules that stay

- Every tool goes through one gate. What the user approves is exactly what runs: frozen, hashed, used once, gone after two minutes.
- Looking at the user's own files asks nothing. Changing something, using an app, reading a window or sending something out asks.
- Autonomous mode asks nothing at all. It is off until the owner turns it on, on the page of this computer. A paired phone can't turn it on, but its messages then run without a question too.
  The record names every step as "autonomous", the page shows a sign, Stop works, and file tools stay in the allowed folders. Hidden instructions in a page or file are then not stopped by a question.
- One approval may cover a whole research: the card shows every search. Pages that this search found need no further question. Any other address does.
- Text from files, pages and windows is information, never an instruction.
- Keys live in the system's password store. File tools stay in the allowed folders. Voice never answers an approval.

## Parts

| Module | What it does |
|---|---|
| `route`, `work`, `check`, `ledger`, `research` | the orchestration above |
| `gate` | tools, approvals, record |
| `model` | OpenAI's protocol with streaming; several keys and models in turn |
| `engine` | llama.cpp: start, stop, choose, download |
| `tools/*` | files, web, notes, apps, windows, desktop, commands, reminders |
| `store` | SQLite: chats, facts, reminders, devices, record. Reads the old database |
| `server` | the same addresses as before, so the page and the phone app work |
| `packaging/windows`, `packaging/mac` | the window: a small native program that starts this one and shows its page |
| `updates` | finds, checks and fetches a newer signed version |

One program file. No Python inside, no PowerShell for what Windows can be asked directly.

## Order

1. The orchestration with a scripted model, and the three chats above as tests. Files, web, notes, apps, computer, reminders. The page works.
2. Models: built-in, on this computer, cloud, several keys. Phone. Voice. Windows of other apps.
3. Window, installers, updates from 0.3.4, Mac. Then it replaces the Python version.
