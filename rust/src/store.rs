//! SQLite: chats, saved facts with full-text search, reminders, pictures, paired devices and the record of what the tools did.
//! The tables are those of the Python version, with two more columns, so an old database can be used as it is.

use std::path::Path;
use std::sync::{Mutex, MutexGuard};
use std::time::{SystemTime, UNIX_EPOCH};

use anyhow::Result;
use rand::RngCore;
use rusqlite::{Connection, OptionalExtension, Row, params};
use serde::Serialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

const TABLES: &str = "
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS messages_session ON messages(session_id, id);
CREATE VIRTUAL TABLE IF NOT EXISTS memory USING fts5(fact);
CREATE TABLE IF NOT EXISTS devices(id INTEGER PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE, paired_at REAL NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, at REAL NOT NULL, session_id TEXT, tool TEXT, args TEXT, outcome TEXT, who TEXT);
CREATE TABLE IF NOT EXISTS media(id TEXT PRIMARY KEY, session_id TEXT NOT NULL, message_id INTEGER, label TEXT NOT NULL, mime TEXT NOT NULL,
    tokens INTEGER NOT NULL, data BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS media_session ON media(session_id, message_id);
CREATE TABLE IF NOT EXISTS reminders(id INTEGER PRIMARY KEY, due REAL NOT NULL, message TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS routes(session_id TEXT PRIMARY KEY, goal TEXT NOT NULL, kinds TEXT NOT NULL);
";
const COMMON: &str = " the and for are was what who how why when where which you your can could will would with from this that have has did does do about please tell ";

pub fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0.0, |d| d.as_secs_f64())
}

/// Random text for a token or an id, safe in an address.
pub fn random(bytes: usize) -> String {
    use base64::Engine;
    let mut b = vec![0u8; bytes];
    rand::rng().fill_bytes(&mut b);
    base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(b)
}

pub fn sha256(data: impl AsRef<[u8]>) -> String {
    Sha256::digest(data).iter().map(|b| format!("{b:02x}")).collect()
}

#[derive(Clone, Debug, Serialize)]
pub struct Message {
    pub id: i64,
    pub role: String,
    pub content: String,
    pub at: f64,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub media: Vec<Media>,
    /// What really changed while this answer was made, in words from the program, not from the model.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub did: Vec<String>,
}

#[derive(Clone, Debug, Serialize)]
pub struct Media {
    pub id: String,
    pub label: String,
    pub tokens: i64,
}

#[derive(Clone, Debug)]
pub struct Action {
    pub tool: String,
    pub args: String,
    pub outcome: String,
    pub why: String,
}

/// What the last request in a chat was about, so that "go ahead" means something.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Before {
    pub goal: String,
    pub kinds: Vec<String>,
}

pub struct Store(Mutex<Connection>);

impl Store {
    pub fn open(path: &Path) -> Result<Store> {
        let db = Connection::open(path)?;
        db.pragma_update(None, "journal_mode", "WAL")?;
        db.busy_timeout(std::time::Duration::from_secs(5))?;
        db.execute_batch(TABLES)?;
        for (table, column) in [("messages", "did"), ("audit", "why")] {
            if !db.prepare(&format!("SELECT * FROM {table} LIMIT 0"))?.column_names().contains(&column) {
                db.execute_batch(&format!("ALTER TABLE {table} ADD COLUMN {column} TEXT NOT NULL DEFAULT ''"))?;
            }
        }
        db.execute("DELETE FROM media WHERE message_id IS NULL", [])?; // uploaded, but never sent
        Ok(Store(Mutex::new(db)))
    }

    fn db(&self) -> MutexGuard<'_, Connection> {
        self.0.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn rows<T>(&self, sql: &str, args: impl rusqlite::Params, make: impl FnMut(&Row) -> rusqlite::Result<T>) -> Result<Vec<T>> {
        let db = self.db();
        let mut query = db.prepare_cached(sql)?;
        Ok(query.query_map(args, make)?.collect::<rusqlite::Result<_>>()?)
    }

    // ------------------------------------------------ chats

    /// media: pictures from add_media, which now belong to this message.
    pub fn add_message(&self, session: &str, role: &str, content: &str, media: &[Media], did: &[String]) -> Result<i64> {
        let mut db = self.db();
        let t = db.transaction()?;
        let did = if did.is_empty() { String::new() } else { serde_json::to_string(did)? };
        t.execute("INSERT INTO messages(session_id, role, content, at, did) VALUES(?,?,?,?,?)", params![session, role, content, now(), did])?;
        let id = t.last_insert_rowid();
        for m in media {
            t.execute("UPDATE media SET message_id=? WHERE id=?", params![id, m.id])?;
        }
        t.commit()?;
        Ok(id)
    }

    /// The newest messages, oldest first. before: only those older than the message with this id.
    pub fn messages(&self, session: &str, limit: usize, before: i64) -> Result<Vec<Message>> {
        let mut found = self.rows(
            "SELECT id, role, content, at, did FROM messages WHERE session_id=? AND id<? ORDER BY id DESC LIMIT ?",
            params![session, before, limit as i64],
            |r| Ok(Message { id: r.get(0)?, role: r.get(1)?, content: r.get(2)?, at: r.get(3)?, media: vec![], did: serde_json::from_str(&r.get::<_, String>(4)?).unwrap_or_default() }),
        )?;
        found.reverse();
        if let (Some(first), Some(last)) = (found.first().map(|m| m.id), found.last().map(|m| m.id)) {
            let media = self.rows(
                "SELECT message_id, id, label, tokens FROM media WHERE session_id=? AND message_id BETWEEN ? AND ? ORDER BY rowid", params![session, first, last],
                |r| Ok((r.get::<_, i64>(0)?, Media { id: r.get(1)?, label: r.get(2)?, tokens: r.get(3)? })),
            )?;
            for (id, m) in media {
                if let Some(message) = found.iter_mut().find(|x| x.id == id) {
                    message.media.push(m);
                }
            }
        }
        Ok(found)
    }

    /// Every chat, the most recently used first, named after its first message.
    pub fn chats(&self) -> Result<Vec<Value>> {
        self.rows(
            "SELECT session_id, MAX(at), COUNT(*), substr((SELECT content FROM messages f WHERE f.session_id=m.session_id AND role='user' AND content!=''
             ORDER BY id LIMIT 1), 1, 60) FROM messages m GROUP BY session_id ORDER BY MAX(id) DESC",
            [],
            |r| Ok(json!({"id": r.get::<_, String>(0)?, "at": r.get::<_, f64>(1)?, "messages": r.get::<_, i64>(2)?, "title": r.get::<_, Option<String>>(3)?})),
        )
    }

    /// Removes the messages and their pictures. The record of what the tools did stays.
    pub fn delete_chat(&self, session: &str) -> Result<()> {
        let mut db = self.db();
        let t = db.transaction()?;
        for table in ["messages", "media", "routes"] {
            t.execute(&format!("DELETE FROM {table} WHERE session_id=?"), [session])?;
        }
        Ok(t.commit()?)
    }

    pub fn before(&self, session: &str) -> Result<Before> {
        let found = self.db().query_row("SELECT goal, kinds FROM routes WHERE session_id=?", [session], |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?))).optional()?;
        Ok(found.map(|(goal, kinds)| Before { goal, kinds: kinds.split_whitespace().map(str::to_owned).collect() }).unwrap_or_default())
    }

    pub fn set_before(&self, session: &str, b: &Before) -> Result<()> {
        self.db().execute("INSERT OR REPLACE INTO routes(session_id, goal, kinds) VALUES(?,?,?)", params![session, b.goal, b.kinds.join(" ")])?;
        Ok(())
    }

    // ------------------------------------------------ pictures

    pub fn add_media(&self, session: &str, label: &str, mime: &str, tokens: i64, data: &[u8]) -> Result<String> {
        let id = random(16);
        self.db().execute("INSERT INTO media(id, session_id, label, mime, tokens, data) VALUES(?,?,?,?,?,?)", params![id, session, label, mime, tokens, data])?;
        Ok(id)
    }

    /// These uploaded pictures, in this order, or None if one of them is unknown or was sent already.
    pub fn waiting_media(&self, session: &str, ids: &[String]) -> Result<Option<Vec<Media>>> {
        let found = self.rows("SELECT id, label, tokens FROM media WHERE session_id=? AND message_id IS NULL", [session], |r| Ok(Media { id: r.get(0)?, label: r.get(1)?, tokens: r.get(2)? }))?;
        let mut out: Vec<Media> = vec![];
        for id in ids {
            match found.iter().find(|m| m.id == *id) {
                Some(m) if out.iter().all(|o| o.id != *id) => out.push(m.clone()),
                _ => return Ok(None),
            }
        }
        Ok(Some(out))
    }

    pub fn media(&self, id: &str) -> Result<Option<(String, Vec<u8>)>> {
        Ok(self.db().query_row("SELECT mime, data FROM media WHERE id=?", [id], |r| Ok((r.get(0)?, r.get(1)?))).optional()?)
    }

    pub fn has_media(&self, session: &str) -> Result<bool> {
        Ok(self.db().query_row("SELECT EXISTS(SELECT 1 FROM media WHERE session_id=? AND message_id IS NOT NULL)", [session], |r| r.get(0))?)
    }

    // ------------------------------------------------ saved facts

    /// The same fact is kept once, ignoring upper and lower case. Returns its number, and whether it is new.
    pub fn remember(&self, fact: &str) -> Result<(i64, bool)> {
        if let Some((id, _)) = self.facts()?.into_iter().find(|(_, f)| f.to_lowercase() == fact.to_lowercase()) {
            return Ok((id, false));
        }
        let db = self.db();
        db.execute("INSERT INTO memory(fact) VALUES(?)", [fact])?;
        Ok((db.last_insert_rowid(), true))
    }

    pub fn recall(&self, query: &str, limit: usize) -> Result<Vec<String>> {
        // Split on spaces and punctuation, not on letters: the vowel signs of Telugu don't count as letters and would break words apart.
        let split = |c: char| c.is_whitespace() || (c.is_ascii_punctuation() && c != '_') || "…–—‘’“”".contains(c);
        let words: Vec<String> = query.split(split)
            .filter(|w| w.chars().count() >= 3 && !COMMON.contains(&format!(" {} ", w.to_lowercase())))
            .take(20)
            .map(|w| format!("\"{}\"*", if w.chars().count() > 4 { w.strip_suffix('s').unwrap_or(w) } else { w })) // * also finds longer forms
            .collect();
        if words.is_empty() {
            return Ok(vec![]);
        }
        self.rows("SELECT fact FROM memory WHERE memory MATCH ? ORDER BY rank LIMIT ?", params![words.join(" OR "), limit as i64], |r| r.get(0))
    }

    pub fn facts(&self) -> Result<Vec<(i64, String)>> {
        self.rows("SELECT rowid, fact FROM memory ORDER BY rowid DESC", [], |r| Ok((r.get(0)?, r.get(1)?)))
    }

    pub fn forget(&self, id: i64) -> Result<()> {
        self.db().execute("DELETE FROM memory WHERE rowid=?", [id])?;
        Ok(())
    }

    // ------------------------------------------------ reminders

    pub fn add_reminder(&self, due: f64, message: &str) -> Result<i64> {
        let db = self.db();
        db.execute("INSERT INTO reminders(due, message) VALUES(?,?)", params![due, message])?;
        Ok(db.last_insert_rowid())
    }

    pub fn reminders(&self) -> Result<Vec<Value>> {
        self.rows("SELECT id, due, message FROM reminders ORDER BY due, id", [], |r| Ok(json!({"id": r.get::<_, i64>(0)?, "due": r.get::<_, f64>(1)?, "message": r.get::<_, String>(2)?})))
    }

    pub fn delete_reminder(&self, id: i64) -> Result<()> {
        self.db().execute("DELETE FROM reminders WHERE id=?", [id])?;
        Ok(())
    }

    /// Moves due reminders into the main chat, all or nothing, so none is lost if nobody is looking.
    pub fn deliver_due(&self, at: f64, when: impl Fn(f64) -> String) -> Result<Vec<String>> {
        let mut db = self.db();
        let t = db.transaction()?;
        let mut due: Vec<(f64, String)> = t.prepare("DELETE FROM reminders WHERE due<=? RETURNING due, message")?.query_map([at], |r| Ok((r.get(0)?, r.get(1)?)))?.collect::<rusqlite::Result<_>>()?;
        due.sort_by(|a, b| a.0.total_cmp(&b.0));
        let texts: Vec<String> = due.into_iter().map(|(d, m)| if at - d > 120.0 { format!("Reminder: {m} (was due {})", when(d)) } else { format!("Reminder: {m}") }).collect();
        for text in &texts {
            t.execute("INSERT INTO messages(session_id, role, content, at) VALUES('main', 'assistant', ?, ?)", params![text, at])?;
        }
        t.commit()?;
        Ok(texts)
    }

    // ------------------------------------------------ devices

    /// Only a hash of the token is kept. It has 256 random bits, so a plain hash is enough.
    pub fn add_device(&self, name: &str) -> Result<String> {
        let token = random(32);
        self.db().execute("INSERT INTO devices(name, token_hash, paired_at) VALUES(?,?,?)", params![name, sha256(&token), now()])?;
        Ok(token)
    }

    pub fn device_for(&self, token: &str) -> Result<Option<String>> {
        Ok(self.db().query_row("SELECT name FROM devices WHERE token_hash=? AND revoked=0", [sha256(token)], |r| r.get(0)).optional()?)
    }

    pub fn devices(&self) -> Result<Vec<Value>> {
        self.rows("SELECT id, name, paired_at, revoked FROM devices ORDER BY id", [],
                  |r| Ok(json!({"id": r.get::<_, i64>(0)?, "name": r.get::<_, String>(1)?, "paired_at": r.get::<_, f64>(2)?, "revoked": r.get::<_, i64>(3)?})))
    }

    pub fn revoke(&self, id: i64) -> Result<()> {
        self.db().execute("UPDATE devices SET revoked=1 WHERE id=?", [id])?;
        Ok(())
    }

    // ------------------------------------------------ record

    pub fn audit(&self, session: &str, tool: &str, args: &str, outcome: &str, who: &str, why: &str) -> Result<()> {
        self.db().execute("INSERT INTO audit(at, session_id, tool, args, outcome, who, why) VALUES(?,?,?,?,?,?,?)", params![now(), session, tool, args, outcome, who, why])?;
        Ok(())
    }

    /// What the tools did in this chat, oldest first.
    pub fn actions(&self, session: &str, since: f64, limit: usize) -> Result<Vec<Action>> {
        let mut found = self.rows(
            "SELECT tool, args, outcome, why FROM audit WHERE session_id=? AND at>=? AND outcome!='started' ORDER BY id DESC LIMIT ?", params![session, since, limit as i64],
            |r| Ok(Action { tool: r.get(0)?, args: r.get(1)?, outcome: r.get(2)?, why: r.get(3)? }),
        )?;
        found.reverse();
        Ok(found)
    }

    /// Tools that ever ran in this chat. Survives restarts, and deleting the chat's messages.
    pub fn tools_used(&self, session: &str) -> Result<Vec<String>> {
        self.rows("SELECT DISTINCT tool FROM audit WHERE session_id=? AND outcome='started'", [session], |r| r.get(0))
    }

    pub fn audit_rows(&self, limit: usize) -> Result<Vec<Value>> {
        self.rows("SELECT id, at, session_id, tool, args, outcome, who, why FROM audit ORDER BY id DESC LIMIT ?", [limit as i64], |r| {
            Ok(json!({"id": r.get::<_, i64>(0)?, "at": r.get::<_, f64>(1)?, "session_id": r.get::<_, Option<String>>(2)?, "tool": r.get::<_, Option<String>>(3)?,
                      "args": r.get::<_, Option<String>>(4)?, "outcome": r.get::<_, Option<String>>(5)?, "who": r.get::<_, Option<String>>(6)?, "why": r.get::<_, String>(7)?}))
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn store() -> (tempfile::TempDir, Store) {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::open(&dir.path().join("laxmana.db")).unwrap();
        (dir, store)
    }

    #[test]
    fn a_database_of_the_python_version_opens() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("laxmana.db");
        let old = Connection::open(&path).unwrap();
        old.execute_batch("CREATE TABLE messages(id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, at REAL NOT NULL);
            INSERT INTO messages(session_id, role, content, at) VALUES('main','user','hello',1.0);
            CREATE VIRTUAL TABLE memory USING fts5(fact); INSERT INTO memory VALUES('Likes masala dosa');").unwrap();
        drop(old);
        for _ in 0..2 {
            let s = Store::open(&path).unwrap();
            assert_eq!(s.messages("main", 10, i64::MAX).unwrap()[0].content, "hello");
            assert_eq!(s.recall("what dosas do I like?", 5).unwrap(), ["Likes masala dosa"]);
        }
    }

    #[test]
    fn chats_facts_and_reminders() {
        let (_d, s) = store();
        for i in 0..5 {
            s.add_message("a", "user", &format!("m{i}"), &[], &[]).unwrap();
        }
        let two = s.messages("a", 2, i64::MAX).unwrap();
        assert_eq!(two.iter().map(|m| m.content.as_str()).collect::<Vec<_>>(), ["m3", "m4"]);
        assert_eq!(s.messages("a", 2, two[0].id).unwrap()[1].content, "m2");
        s.add_message("a", "assistant", "done", &[], &["Created x.txt".into()]).unwrap();
        assert_eq!(s.messages("a", 1, i64::MAX).unwrap()[0].did, ["Created x.txt"]);
        assert_eq!(s.chats().unwrap()[0]["title"], "m0");
        assert!(s.remember("తెలుగు భాష ఇష్టం").unwrap().1);
        assert!(!s.remember("తెలుగు భాష ఇష్టం").unwrap().1);
        assert_eq!(s.recall("తెలుగు", 5).unwrap().len(), 1);
        assert!(s.recall("\" OR ( * -- \"\"", 5).unwrap().is_empty());
        s.add_reminder(10.0, "tea").unwrap();
        assert_eq!(s.deliver_due(500.0, |_| "then".into()).unwrap(), ["Reminder: tea (was due then)"]);
        assert!(s.reminders().unwrap().is_empty());
        assert_eq!(s.messages("main", 5, i64::MAX).unwrap().len(), 1);
        s.delete_chat("a").unwrap();
        assert!(s.messages("a", 5, i64::MAX).unwrap().is_empty());
    }

    #[test]
    fn a_device_is_known_by_its_token_until_it_is_removed() {
        let (_d, s) = store();
        let token = s.add_device("phone").unwrap();
        assert_eq!(s.device_for(&token).unwrap().as_deref(), Some("phone"));
        assert!(s.device_for("").unwrap().is_none());
        s.revoke(1).unwrap();
        assert!(s.device_for(&token).unwrap().is_none());
    }

    #[test]
    fn pictures_are_sent_once() {
        let (_d, s) = store();
        let id = s.add_media("a", "Picture", "image/png", 10, b"x").unwrap();
        assert!(s.waiting_media("b", std::slice::from_ref(&id)).unwrap().is_none());
        assert!(s.waiting_media("a", &[id.clone(), id.clone()]).unwrap().is_none());
        let media = s.waiting_media("a", std::slice::from_ref(&id)).unwrap().unwrap();
        s.add_message("a", "user", "look", &media, &[]).unwrap();
        assert!(s.waiting_media("a", &[id]).unwrap().is_none());
        assert_eq!(s.messages("a", 5, i64::MAX).unwrap()[0].media.len(), 1);
        assert!(s.has_media("a").unwrap() && !s.has_media("b").unwrap());
    }
}
