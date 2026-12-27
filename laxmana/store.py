"""SQLite storage: chats, memory (full-text search), paired devices and the audit log."""

import hashlib
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL,
    content TEXT NOT NULL, at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS messages_session ON messages(session_id, id);
CREATE VIRTUAL TABLE IF NOT EXISTS memory USING fts5(fact);
CREATE TABLE IF NOT EXISTS devices(id INTEGER PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
    paired_at REAL NOT NULL, revoked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, at REAL NOT NULL, session_id TEXT, tool TEXT,
    args TEXT, outcome TEXT, who TEXT);
CREATE TABLE IF NOT EXISTS media(id TEXT PRIMARY KEY, session_id TEXT NOT NULL, message_id INTEGER, label TEXT NOT NULL,
    mime TEXT NOT NULL, tokens INTEGER NOT NULL, data BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS media_session ON media(session_id, message_id);
CREATE TABLE IF NOT EXISTS reminders(id INTEGER PRIMARY KEY, due REAL NOT NULL, message TEXT NOT NULL);
"""


COMMON = set("the and for are was what who how why when where which you your can could would will with from this that "
             "have has did does about please tell".split())


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()  # tokens are 256-bit random, so a plain hash is enough


class Store:
    def __init__(self, path: Path):
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock, self._db:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)
            self._db.execute("DELETE FROM media WHERE message_id IS NULL")  # uploaded, but never sent

    def close(self):
        with self._lock:
            self._db.close()

    def _write(self, sql: str, args=()) -> int:
        with self._lock, self._db:
            return self._db.execute(sql, args).lastrowid

    def _read(self, sql: str, args=()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    # chats
    def add_message(self, session_id: str, role: str, content: str, media: list[dict] = ()) -> int:
        """media: pictures from add_media(), which now belong to this message."""
        with self._lock, self._db:
            id = self._db.execute("INSERT INTO messages(session_id, role, content, at) VALUES(?,?,?,?)",
                                  (session_id, role, content, time.time())).lastrowid
            self._db.executemany("UPDATE media SET message_id=? WHERE id=?", [(id, m["id"]) for m in media])
        return id

    def messages(self, session_id: str, limit: int = 40, before: int = 2**62) -> list[dict]:
        """The NEWEST messages, oldest first. before: only those older than the message with this id."""
        rows = self._read("SELECT id, role, content, at FROM messages WHERE session_id=? AND id<? ORDER BY id DESC LIMIT ?",
                          (session_id, max(0, min(before, 2**62)), limit))
        if rows:
            by_id = {r["id"]: r for r in rows}
            for m in self._read("SELECT id, message_id, label, tokens FROM media WHERE session_id=? AND message_id BETWEEN ? AND ? "
                                "ORDER BY rowid", (session_id, rows[-1]["id"], rows[0]["id"])):
                by_id[m.pop("message_id")].setdefault("media", []).append(m)
        return rows[::-1]

    # pictures
    def add_media(self, session_id: str, label: str, mime: str, tokens: int, data: bytes) -> str:
        """Keeps a picture until add_message() gives it a message."""
        id = secrets.token_hex(16)
        self._write("INSERT INTO media(id, session_id, label, mime, tokens, data) VALUES(?,?,?,?,?,?)",
                    (id, session_id, label, mime, tokens, data))
        return id

    def waiting_media(self, session_id: str, ids: list[str]) -> list[dict] | None:
        """These uploaded pictures, in this order, or None if one of them is unknown or was sent already."""
        found = {m["id"]: m for m in self._read("SELECT id, label, tokens FROM media WHERE session_id=? AND message_id IS NULL", (session_id,))}
        return [found[i] for i in ids] if len(set(ids)) == len(ids) and set(ids) <= found.keys() else None

    def media(self, media_id: str) -> dict | None:
        rows = self._read("SELECT mime, data FROM media WHERE id=?", (media_id,))
        return rows[0] if rows else None

    def has_media(self, session_id: str) -> bool:
        return bool(self._read("SELECT 1 FROM media WHERE session_id=? AND message_id IS NOT NULL LIMIT 1", (session_id,)))

    def said_before(self, session_id: str, before: int, limit: int = 200) -> list[str]:
        """What the user wrote in this chat before the message with this id, oldest first."""
        rows = self._read("SELECT content FROM messages WHERE session_id=? AND id<? AND role='user' ORDER BY id DESC LIMIT ?",
                          (session_id, before, limit))
        return [r["content"] for r in rows[::-1]]

    def chats(self) -> list[dict]:
        """Every chat, the most recently used first, named after its first message."""
        return self._read("""SELECT session_id AS id, MAX(at) AS at, COUNT(*) AS messages,
            substr((SELECT content FROM messages f WHERE f.session_id=m.session_id AND role='user' AND content!='' ORDER BY id LIMIT 1), 1, 60)
            AS title FROM messages m GROUP BY session_id ORDER BY MAX(id) DESC""")

    def delete_chat(self, session_id: str):
        """Removes the messages and their pictures. The audit log keeps its record of what the tools did."""
        with self._lock, self._db:
            for table in ("messages", "media"):
                self._db.execute(f"DELETE FROM {table} WHERE session_id=?", (session_id,))

    # memory
    def remember(self, fact: str) -> tuple[int, bool]:
        """Returns (id, True if it was new). The same fact is kept once, ignoring upper and lower case."""
        for row in self.all_memory():
            if row["fact"].casefold() == fact.casefold():
                return row["id"], False
        return self._write("INSERT INTO memory(fact) VALUES(?)", (fact,)), True

    def recall(self, query: str, limit: int = 5) -> list[str]:
        # Split on spaces and punctuation, not on \w: Telugu vowel signs are not \w and would break words apart.
        words = [w for w in re.split(r"[\s!-/:-@\[-`{-~…–—‘’“”]+", query) if len(w) >= 3 and w.lower() not in COMMON][:20]
        if not words:
            return []
        # * also finds longer forms: "like" finds "likes", and "dosas" finds "dosa".
        match = " OR ".join(f'"{w[:-1] if len(w) > 4 and w.endswith("s") else w}"*' for w in words)
        return [r["fact"] for r in
                self._read("SELECT fact FROM memory WHERE memory MATCH ? ORDER BY rank LIMIT ?", (match, limit))]

    def all_memory(self) -> list[dict]:
        return self._read("SELECT rowid AS id, fact FROM memory ORDER BY rowid DESC")

    def forget(self, memory_id: int):
        self._write("DELETE FROM memory WHERE rowid=?", (memory_id,))

    # reminders
    def add_reminder(self, due: float, message: str) -> int:
        return self._write("INSERT INTO reminders(due, message) VALUES(?,?)", (due, message))

    def reminders(self) -> list[dict]:
        return self._read("SELECT id, due, message FROM reminders ORDER BY due, id")

    def delete_reminder(self, reminder_id: int):
        self._write("DELETE FROM reminders WHERE id=?", (reminder_id,))

    def deliver_due(self, now: float) -> list[str]:
        """Moves due reminders into the main chat, all or nothing, so none is lost if nobody is looking."""
        with self._lock, self._db:
            rows = self._db.execute("DELETE FROM reminders WHERE due<=? RETURNING due, message", (now,)).fetchall()
            texts = []
            for r in sorted(rows, key=lambda r: r["due"]):
                late = time.strftime(" (was due %d %B, %H:%M)", time.localtime(r["due"])) if now - r["due"] > 120 else ""
                texts.append(f"Reminder: {r['message']}{late}")
            self._db.executemany("INSERT INTO messages(session_id, role, content, at) VALUES('main', 'assistant', ?, ?)",
                                 [(t, now) for t in texts])
        return texts

    # devices
    def add_device(self, name: str) -> str:
        token = secrets.token_urlsafe(32)
        self._write("INSERT INTO devices(name, token_hash, paired_at) VALUES(?,?,?)", (name, _hash(token), time.time()))
        return token

    def device_for(self, token: str) -> dict | None:
        rows = self._read("SELECT id, name FROM devices WHERE token_hash=? AND revoked=0", (_hash(token),))
        return rows[0] if rows else None

    def devices(self) -> list[dict]:
        return self._read("SELECT id, name, paired_at, revoked FROM devices ORDER BY id")

    def revoke(self, device_id: int):
        self._write("UPDATE devices SET revoked=1 WHERE id=?", (device_id,))

    # audit
    def audit(self, session_id: str, tool: str, args: str, outcome: str, who: str):
        self._write("INSERT INTO audit(at, session_id, tool, args, outcome, who) VALUES(?,?,?,?,?,?)",
                    (time.time(), session_id, tool, args, outcome, who))

    def actions(self, session_id: str, since: float, limit: int = 12) -> list[dict]:
        """What the tools did in this chat, oldest first."""
        return self._read("SELECT tool, args, outcome FROM audit WHERE session_id=? AND at>=? AND outcome!='started' "
                          "ORDER BY id DESC LIMIT ?", (session_id, since, limit))[::-1]

    def used_other_than(self, session_id: str, tools: set[str]) -> bool:
        """True if any other tool ever ran in this chat. Survives restarts, and deleting the chat's messages."""
        rows = self._read("SELECT DISTINCT tool FROM audit WHERE session_id=? AND outcome='started'", (session_id,))
        return any(r["tool"] not in tools for r in rows)

    def audit_rows(self, limit: int = 100) -> list[dict]:
        return self._read("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))
