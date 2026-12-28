"""Every tool call goes through Gate.dispatch(). There is no other route to a tool."""

import asyncio
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import unicodedata
from dataclasses import dataclass
from typing import Callable

from . import app_control, custom, desktop, executor, readers, textfiles, web_pages
from .paths import Blocked, redact, resolve

MAX_RESULT = 12_000  # one piece of text
MAX_TOTAL = 24_000  # one whole result
NEW_MESSAGE = "not done: the user sent a new message instead"
# These never show the model text from a file, page, window or program. Any other tool might, your own included.
NO_OUTSIDE_TEXT = {"remember", "recall", "system_info", "notify", "set_timer", "set_reminder", "set_volume", "media_control",
                   "set_clipboard", "lock_screen", "screenshot"}
MEMORY_NOTE = ("This chat has seen files, pictures, pages, windows or programs, so the idea to save this may have come from there. "
               "Allow it only if it is true and you want it kept.")
REFUSED = (SAID_NO, NO_ANSWER) = "the user said no", "nobody approved in time"
SYSTEM_NAME, SHELL = executor.system_name(), executor.shell_name()  # for the model's instructions
mac_possible = app_control.mac_possible


@dataclass(frozen=True)
class Tool:
    description: str
    params: dict[str, int]  # name -> maximum length; every argument is a string
    run: Callable
    approve: bool = True  # a new tool needs approval unless someone deliberately says otherwise
    optional: tuple[str, ...] = ()
    template: tuple[str, ...] = ()  # only for tools from data/tools.json
    check: Callable[[dict], str | None] | None = None  # returns what is wrong, before the user is asked
    note: str = ""  # shown to the user with the request
    prepare: Callable[[dict], dict] | None = None  # finds the exact target, and adds it to what is approved
    preview: Callable[[dict, object], dict] | None = None  # works out exactly what would change in a file
    interrupt: bool = False  # stop part-way when the user sends a new message
    schema: dict | None = None  # parameters that are not plain text for the model


TOOLS: dict[str, Tool] = {
    "run_command": Tool(f"Run a {executor.shell_name()} command.", {"command": 8000}, executor.run_command),
    "run_admin": Tool(f"Run a {executor.shell_name()} command as administrator. The system also asks the user.",
                      {"command": 4000}, executor.run_admin),
    "run_python": Tool("Run a short Python script.", {"code": 20_000}, executor.run_python),
    "write_file": Tool("Create a text file or replace all of it. To change part of a file, use edit_file.",
                       {"path": 500, "content": 200_000}, executor.write_file, preview=textfiles.preview_write),
    "edit_file": Tool("Change one place in a text file. old is copied exactly from read_file and must be in the file once.",
                      {"path": 500, "old": 50_000, "new": 50_000}, executor.edit_file, preview=textfiles.preview_edit),
    "restore_file": Tool("Undo the last change to a file, or bring it back after delete_file. Only for files Laxmana changed.",
                         {"path": 500}, executor.restore_file, preview=textfiles.preview_restore),
    "delete_file": Tool("Move one file to Laxmana's trash.", {"path": 500}, executor.delete_file),
    "open_app": Tool("Open an installed app by name.", {"name": 100}, executor.open_app),
    "close_app": Tool("Ask a program to close, by process name.", {"process": 100}, executor.close_app),
    "open_url": Tool("Open a web link in the laptop's browser.", {"url": 2000}, executor.open_url,
                     check=web_pages.check_link),
    "lock_screen": Tool("Lock the laptop.", {}, executor.lock_screen),
    "set_volume": Tool("Change the volume: 0 to 100, up, down, mute or unmute.", {"change": 10}, desktop.set_volume,
                       check=desktop.check_volume),
    "media_control": Tool("Control what is playing: play_pause, next, previous or stop.", {"action": 20},
                          desktop.media_control, check=desktop.check_media),
    "play_media": Tool("Search YouTube and play the first result in the browser.", {"search": 200}, executor.play_media,
                       note="Opens the first YouTube result, whatever it is."),
    "get_clipboard": Tool("Read the text on the clipboard.", {}, desktop.get_clipboard,
                          note="The AI model will see whatever you copied last. Say no if it is a password."),
    "set_clipboard": Tool("Put text on the clipboard.", {"text": 3000}, desktop.set_clipboard,
                          note="Replaces what is on the clipboard now."),
    "notify": Tool("Show a notification on the laptop.", {"title": 100, "message": 500}, desktop.notify),
    "set_timer": Tool("Show a message after a number of seconds, up to one day.", {"seconds": 5, "message": 300},
                      desktop.set_timer, check=desktop.check_timer),
    "set_reminder": Tool("Show a message at a date and time, up to a year ahead. at is local time, like 2026-12-31 18:30.",
                         {"at": 16, "message": 300}, desktop.set_timer, check=desktop.check_reminder),
    "screenshot": Tool("Save a picture of the screen for the user. You will not see it.", {}, desktop.screenshot,
                       note="Saves everything on your screens to Pictures/Laxmana. The AI model does not see it."),
    "type_text": Tool("Type text into an open window. window is part of its title. A line break presses Enter, which sends "
                      "the message in many chat apps. Never use this for passwords.",
                      {"window": 200, "text": 3000}, desktop.type_text, prepare=desktop.prepare_text, interrupt=True,
                      note="After you allow this, click that window if it does not come to the front (10 seconds)."),
    "press_key": Tool("Press one key or shortcut, like enter or ctrl+s, in an open window. window is part of its title.",
                      {"window": 200, "keys": 40}, desktop.press_key, check=desktop.check_key,
                      prepare=desktop.prepare_key, interrupt=True,
                      note="After you allow this, click that window if it does not come to the front (10 seconds)."),
    "list_windows": Tool("List the titles of open windows.", {}, app_control.list_windows, prepare=app_control.prepare_list,
                         note="The AI model will see the titles of your open windows."),
    "read_window": Tool("Read the text, buttons and fields inside one open window. window is part of its title.",
                        {"window": 200}, app_control.read_window, prepare=app_control.prepare_read, interrupt=True,
                        note="The AI model will see the text in this window, except password boxes."),
    "do_steps": Tool("Use buttons and fields inside one open window, as 1 to 10 exact steps approved together. Call "
                     "read_window first and copy control types, names and ids from it. Returns the window as it is "
                     "afterwards. Use the show action to point at something when the user wants to learn how. "
                     "Prefer this to type_text and press_key.",
                     {"window": 200, "steps": 8000}, app_control.do_steps, prepare=app_control.prepare_steps,
                     interrupt=True, schema={"steps": app_control.STEPS_SCHEMA},
                     note=("Hold Esc" if SYSTEM_NAME.startswith("Windows") else "Press Stop on this page")
                     + " to stop between steps. Afterwards the AI model will see the text in this window."),
    "read_web_page": Tool("Read a public web page as text.", {"url": 2000}, web_pages.read_web_page,
                          check=web_pages.check_url),
    "search_text": Tool("Find text inside files.", {"query": 200, "path": 500}, readers.search_text,
                        approve=False, optional=("path",)),
    "read_file": Tool("Read a text file. Long files come in parts: start is the first line to read, 1 if left out.",
                      {"path": 500, "start": 9}, readers.read_file, approve=False, optional=("start",)),
    "list_dir": Tool("List a folder.", {"path": 500}, readers.list_dir, approve=False),
    "search_files": Tool("Find files by name.", {"query": 200, "path": 500}, readers.search_files,
                         approve=False, optional=("path",)),
    "system_info": Tool("CPU, memory, disk and battery.", {}, readers.system_info, approve=False),
    "remember": Tool("Save one fact about the user, in their words. May need the user's approval.", {"fact": 500}, readers.remember, approve=False),
    "recall": Tool("Search saved facts.", {"query": 200}, readers.recall, approve=False),
}


def tool_schemas(tools: dict[str, Tool]) -> list[dict]:
    return [{"type": "function", "function": {
        "name": name, "description": t.description + (" Needs the user's approval." if t.approve else ""),
        "parameters": {"type": "object", "additionalProperties": False,
                       "properties": {p: (t.schema or {}).get(p, {"type": "string"}) for p in t.params},
                       "required": [p for p in t.params if p not in t.optional]}}} for name, t in tools.items()]


# Counted as letters or symbols by Unicode, but nobody can see them. U+FE0E and U+FE0F are left out: normal emoji have them.
UNSEEN = {0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x2800, 0x3164, 0xFFA0, *range(0x180B, 0x1810), *range(0xFE00, 0xFE0E), *range(0xE0100, 0xE01F0)}


def visible(text: str) -> str:
    """Show hidden and direction-changing characters, so the approval text can't mislead. Many empty lines, which could push
    the rest out of sight, become a note that counts them."""
    text = "".join(c if c in "\n\t" or (unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cn", "Zl", "Zp") and ord(c) not in UNSEEN)
                   else f"<U+{ord(c):04X}>" for c in text)
    return re.sub(r"\n(?:[^\S\n]*\n){5,}", lambda m: f"\n<{m.group().count(chr(10)) - 1} empty lines>\n", text)


def check_args(tool: Tool, args) -> str | None:
    if not isinstance(args, dict):
        return "arguments must be an object"
    if extra := set(args) - set(tool.params):
        return f"unknown arguments: {sorted(extra)}"
    if missing := set(tool.params) - set(args) - set(tool.optional):
        return f"missing arguments: {sorted(missing)}"
    for key, value in args.items():
        if not isinstance(value, str):
            return f"{key} must be text"
        if len(value) > tool.params[key]:
            return f"{key} is too long"
    return None


@dataclass
class Pending:
    id: str
    session_id: str
    tool: str
    args_json: str
    expires: float
    answer: asyncio.Future

    @property
    def digest(self) -> str:
        return hashlib.sha256("\0".join([self.id, self.tool, self.args_json]).encode()).hexdigest()

    def public(self) -> dict:
        args = json.loads(self.args_json)
        if self.tool not in TOOLS:  # your own tools may use any of these names, so show everything
            return self._card(args)
        # Left out to keep the request readable, but still covered by the digest: the user sees the
        # exact window title and program, and the steps as "will do".
        if "window id" in args:
            del args["window id"], args["window"]
        if "will do" in args:
            del args["steps"]
            args = {"will do": args.pop("will do"), **args}
        if "changes" in args:  # says everything the full texts would
            args = {"path": args["path"], "changes": args["changes"]}
        args.pop("file version", None)
        args.pop("copy", None)
        return self._card(args)

    def _card(self, args: dict) -> dict:
        return {"id": self.id, "session_id": self.session_id, "tool": self.tool, "digest": self.digest,
                "expires": self.expires, "args": {k: visible(v) for k, v in args.items()}}


class Gate:
    def __init__(self, settings, store, publish: Callable[[dict], None]):
        self.settings, self.store, self.publish = settings, store, publish
        self._pending: dict[str, Pending] = {}  # memory only: a restart cancels everything
        self._custom: dict[str, Tool] = {}
        self._custom_stamp = None
        self._new_reminder = asyncio.Event()
        self._interrupts: dict[str, int] = {}  # how often each session was interrupted
        self._running: dict[str, threading.Event] = {}  # work that a new message may stop part-way
        self.private: list[str] = []  # exact secrets, such as the laptop token, removed from every result

    def interrupt(self, session_id: str):
        """The user sent a new message: drop open requests and stop work inside windows."""
        self._interrupts[session_id] = self._interrupts.get(session_id, 0) + 1
        for item in list(self._pending.values()):
            if item.session_id == session_id and not item.answer.done():
                del self._pending[item.id]
                item.answer.set_result((False, "new message", item.digest))
        if event := self._running.get(session_id):
            event.set()

    def _hide(self, text: str) -> str:
        for secret in self.private:
            text = text.replace(secret, "[REDACTED]")
        return redact(text)

    def _for_log(self, args: dict) -> str:
        """Long texts are shortened one by one, so the record always stays readable and names its file."""
        def short(v):
            v = self._hide(v)
            return v if len(v) <= 3000 else f"{v[:2500]}...[{len(v) - 3000} characters left out]...{v[-500:]}"
        return self._hide(json.dumps({k: short(v) if isinstance(v, str) else v for k, v in args.items()}, ensure_ascii=False))

    async def run_reminders(self):
        """Shows saved reminders when they are due. It only shows them: no model, no tools."""
        self._new_reminder = asyncio.Event()  # belongs to the loop that waits on it
        while True:
            self._new_reminder.clear()
            for text in self.store.deliver_due(time.time()):  # now also saved in the main chat
                self.publish({"type": "notice", "alert": True, "detail": text})
                try:
                    shown = await asyncio.to_thread(desktop.notify, {"title": "Laxmana", "message": text},
                                                    self.settings, threading.Event())
                except Exception:
                    shown = {"ok": False}
                if not shown.get("ok"):
                    self.publish({"type": "notice", "detail": "The desktop notification could not be shown."})
            waiting = self.store.reminders()
            # Never sleeps long: the laptop may have been asleep, or its clock changed.
            pause = min(30, max(0, waiting[0]["due"] - time.time())) if waiting else 30
            try:
                await asyncio.wait_for(self._new_reminder.wait(), pause)
            except asyncio.TimeoutError:
                pass

    def tools(self) -> dict[str, Tool]:
        """Built-in tools plus the ones in data/tools.json, re-read when that file changes."""
        path = self.settings.data_dir / "tools.json"
        try:
            info = path.stat()
            stamp = (info.st_mtime_ns, info.st_size)
        except FileNotFoundError:
            stamp = None
        if stamp != self._custom_stamp:
            self._custom_stamp, self._custom = stamp, {}
            if stamp:
                try:
                    self._custom = {
                        name: Tool(t["description"], t["params"], executor.run_custom, template=tuple(t["run"]))
                        for name, t in custom.parse(path.read_text(encoding="utf-8"), set(TOOLS)).items()}
                except (ValueError, OSError) as e:
                    self.publish({"type": "notice", "detail": f"tools.json was ignored: {e}"})
        return {**self._custom, **TOOLS}

    def mac_apps(self, do: str = "") -> dict:
        """The owner's buttons for using other apps on a Mac. There is no tool for this, so no model can turn it on."""
        if do in ("on", "off"):
            self.store.audit("", f"mac apps {do}", "", "started", "laptop")
        return app_control.mac_apps(do)

    def close(self):
        """When Laxmana ends."""
        app_control.close()

    def pending(self) -> list[dict]:
        return [p.public() for p in self._pending.values() if p.expires > time.time()]

    def answer(self, approval_id: str, digest: str, approve: bool, who: str) -> str:
        """Returns ok, gone (used, expired or unknown) or mismatch."""
        item = self._pending.get(approval_id)
        if item is None or item.expires <= time.time() or item.answer.done():
            return "gone"
        if not hmac.compare_digest(item.digest, digest):
            return "mismatch"
        del self._pending[approval_id]  # single use
        item.answer.set_result((approve, who, digest))
        return "ok"

    async def _ask(self, session_id: str, name: str, args_json: str) -> tuple[str | None, str]:
        """Returns (reason it was refused or None, who answered)."""
        item = Pending(secrets.token_urlsafe(12), session_id, name, args_json,
                       time.time() + self.settings.approval_seconds, asyncio.get_running_loop().create_future())
        self._pending[item.id] = item
        self.publish({"type": "approval", "session_id": session_id, "approval": item.public()})
        try:
            approved, who, digest = await asyncio.wait_for(item.answer, self.settings.approval_seconds)
            if approved is True and hmac.compare_digest(digest, item.digest):
                return None, who
            return (NEW_MESSAGE if who == "new message" else SAID_NO), who
        except asyncio.TimeoutError:
            return NO_ANSWER, "timeout"
        finally:
            self._pending.pop(item.id, None)
            self.publish({"type": "approval_closed", "session_id": session_id, "id": item.id})

    async def dispatch(self, session_id: str, name: str, args) -> dict:
        tool = self.tools().get(name) if isinstance(name, str) else None
        if tool is None:
            self.store.audit(session_id, str(name)[:80], "", "refused: unknown tool", "")
            return {"ok": False, "error": "no such tool, or the call was not written correctly"}
        before = self._interrupts.get(session_id, 0)
        if tool.schema and isinstance(args, dict):
            args = {k: json.dumps(v, ensure_ascii=False) if k in tool.schema and not isinstance(v, str) else v
                    for k, v in args.items()}
        problem = check_args(tool, args)
        if not problem and tool.check:
            problem = tool.check(args)
        if problem:
            self.store.audit(session_id, name, "", "refused: bad arguments", "")
            return {"ok": False, "error": problem}

        if tool.prepare or tool.preview:
            try:
                if tool.prepare:
                    args = {**args, **await asyncio.to_thread(tool.prepare, args)}
                if tool.preview:
                    args = {**args, **await asyncio.to_thread(tool.preview, args, self.settings)}
            except (Blocked, OSError) as e:
                why = str(e) if isinstance(e, Blocked) else f"the file could not be read ({type(e).__name__})"
                self.store.audit(session_id, name, self._for_log(args), f"refused: {why}", "policy")
                return {"ok": False, "error": why}
        if tool.template:
            # Part of what is shown, hashed and run, so editing tools.json meanwhile changes nothing.
            args = {**args, "will run": json.dumps(custom.fill(list(tool.template), args), ensure_ascii=False)}
        approve, note = tool.approve, tool.note
        if name == "remember" and (self.store.has_media(session_id) or self.store.used_other_than(session_id, NO_OUTSIDE_TEXT)):
            approve, note = True, MEMORY_NOTE  # saved facts come back in later chats, so a planted one would last
        if note:
            args = {**args, "please note": note}
        args_json = json.dumps(args, sort_keys=True, ensure_ascii=True)  # frozen here
        log_args = self._for_log(args)
        who = "auto"
        try:
            if name in ("write_file", "edit_file", "restore_file", "delete_file"):
                resolve(args["path"], self.settings, write=True)  # refuse before bothering the user
            if approve:
                refused = NEW_MESSAGE
                if self._interrupts.get(session_id, 0) == before:
                    refused, who = await self._ask(session_id, name, args_json)
                if self._interrupts.get(session_id, 0) != before:  # even if it was allowed a moment earlier
                    refused = NEW_MESSAGE
                if refused:
                    self.store.audit(session_id, name, log_args, f"refused: {refused}", who)
                    return {"ok": False, "error": refused}
        except Blocked as e:
            self.store.audit(session_id, name, log_args, f"refused: {e}", "policy")
            return {"ok": False, "error": str(e)}

        # Written before running, so a crash still leaves a record.
        self.store.audit(session_id, name, log_args, "started", who)
        self.publish({"type": "tool", "session_id": session_id, "tool": name, "state": "running"})
        cancel = threading.Event()
        if tool.interrupt:
            self._running[session_id] = cancel
        try:
            last = cancel if tool.approve else self.store
            result = await asyncio.to_thread(tool.run, json.loads(args_json), self.settings, last)
        except asyncio.CancelledError:
            cancel.set()
            self.store.audit(session_id, name, log_args, "cancelled", who)
            raise
        except Blocked as e:
            result = {"ok": False, "error": str(e)}
        except Exception as e:
            result = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        finally:
            if self._running.get(session_id) is cancel:  # not something else running in the same chat
                del self._running[session_id]
        if name in ("set_timer", "set_reminder") and result.get("ok"):
            due = time.time() + int(args["seconds"]) if name == "set_timer" else desktop.reminder_time(args["at"])
            self.store.add_reminder(due, args["message"])
            self._new_reminder.set()
        if name == "remember" and result.get("new"):  # often saved without asking, so always say so
            self.publish({"type": "notice", "detail": f"Saved to memory: {self._hide(args['fact'])}"})
        self.store.audit(session_id, name, log_args, "ok" if result.get("ok") else "failed", who)
        self.publish({"type": "tool", "session_id": session_id, "tool": name,
                      "state": "done" if result.get("ok") else "failed"})
        return self._clean(result, [MAX_TOTAL])

    def _clean(self, value, left: list[int]):
        """Hide secrets and limit size, at any depth. left holds how many characters are still allowed."""
        if isinstance(value, str):
            value = self._hide(value)
            if len(value) > MAX_RESULT:
                half = MAX_RESULT // 2
                value = f"{value[:half]}\n...[{len(value) - MAX_RESULT} characters cut]...\n{value[-half:]}"
            if len(value) > left[0]:
                value = value[:left[0]] + "[cut: too long]"
            left[0] = max(0, left[0] - len(value))
        elif isinstance(value, dict):
            value = {self._hide(str(k)): self._clean(v, left) for k, v in value.items()}
        elif isinstance(value, (list, tuple)):
            items = []
            for v in value:
                if left[0] <= 0:
                    items.append("[cut: too long]")
                    break
                items.append(self._clean(v, left))
            value = items
        return value
