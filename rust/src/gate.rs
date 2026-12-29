//! Every tool runs through Gate::run. There is no other way to one.
//!
//! What the user approves is what runs: the plan is frozen as text, the approval names its hash, works once and is gone after two minutes
//! or with the user's next message. The record is written before anything happens.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::Duration;

use serde_json::{Map, Value, json};
use tokio::sync::oneshot;

use crate::bus::Bus;
use crate::ledger::{End, Entry, Ledger};
use crate::safe::visible;
use crate::store::{now, random, sha256};
use crate::tools::{self, Cancel, Job, World};

pub const SAID_NO: &str = "the user said no";
pub const NO_ANSWER: &str = "nobody approved in time";
pub const NEW_MESSAGE: &str = "not done: the user sent a new message instead";
const ONE_TEXT: usize = 12_000;
const WHOLE_RESULT: usize = 24_000;
const FROM_OUTSIDE: &str = "This chat has seen files, pictures, pages, windows or programs, so the idea to save this may have come from there. Allow it only if it is true and you want it kept.";

struct Pending {
    session: String,
    tool: &'static str,
    card: Map<String, Value>,
    digest: String,
    expires: f64,
    answer: oneshot::Sender<(Option<bool>, String)>, // None: a new message came
}

impl Pending {
    fn public(&self, id: &str) -> Value {
        json!({"id": id, "session_id": self.session, "tool": self.tool, "digest": self.digest, "expires": self.expires, "args": self.card})
    }
}

pub struct Gate {
    pub world: Arc<World>,
    pub bus: Arc<Bus>,
    pending: Mutex<HashMap<String, Pending>>,
    /// How often each chat was interrupted, and what runs there now.
    interrupts: Mutex<HashMap<String, (u64, Vec<Cancel>)>>,
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

/// Closes the card however the waiting ends, also when the user presses Stop.
struct Card<'a> {
    gate: &'a Gate,
    id: String,
    session: String,
}

impl Drop for Card<'_> {
    fn drop(&mut self) {
        lock(&self.gate.pending).remove(&self.id);
        self.gate.bus.send(json!({"type": "approval_closed", "session_id": self.session, "id": self.id}));
    }
}

/// Stops a tool that nobody waits for any more, and writes that down.
struct Running<'a> {
    gate: &'a Gate,
    cancel: Cancel,
    line: Option<(String, &'static str, String, String)>,
}

impl Drop for Running<'_> {
    fn drop(&mut self) {
        self.cancel.set();
        if let Some((session, tool, args, who)) = self.line.take() {
            let _ = self.gate.world.store.audit(&session, tool, &args, "cancelled", &who, "stopped");
        }
    }
}

impl Gate {
    pub fn new(world: Arc<World>, bus: Arc<Bus>) -> Gate {
        Gate { world, bus, pending: Mutex::default(), interrupts: Mutex::default() }
    }

    /// The user sent a new message: open requests are dropped, and work that can stop part-way stops.
    pub fn interrupt(&self, session: &str) {
        {
            let mut all = lock(&self.interrupts);
            let entry = all.entry(session.into()).or_default();
            entry.0 += 1;
            entry.1.drain(..).for_each(|c| c.set());
        }
        let mut pending = lock(&self.pending);
        let ids: Vec<String> = pending.iter().filter(|(_, p)| p.session == session).map(|(id, _)| id.clone()).collect();
        for id in ids {
            if let Some(p) = pending.remove(&id) {
                let _ = p.answer.send((None, String::new()));
            }
        }
    }

    fn interrupted(&self, session: &str) -> u64 {
        lock(&self.interrupts).get(session).map_or(0, |e| e.0)
    }

    pub fn open_requests(&self) -> Vec<Value> {
        lock(&self.pending).iter().filter(|(_, p)| p.expires > now()).map(|(id, p)| p.public(id)).collect()
    }

    /// "ok", "gone" (used, too late or unknown) or "mismatch".
    pub fn answer(&self, id: &str, digest: &str, approve: bool, who: &str) -> &'static str {
        let mut pending = lock(&self.pending);
        match pending.get(id) {
            Some(p) if p.expires > now() => {
                if p.digest != digest {
                    return "mismatch";
                }
            }
            _ => return "gone",
        }
        match pending.remove(id).map(|p| p.answer.send((Some(approve), who.to_owned()))) {
            Some(Ok(())) => "ok",
            _ => "gone",
        }
    }

    /// Err: why not. The text says who answered.
    async fn ask(&self, session: &str, tool: &'static str, card: Map<String, Value>, frozen: &str) -> Result<String, (&'static str, String)> {
        let seconds = self.world.settings().approval_seconds;
        let id = random(12);
        let (answer, wait) = oneshot::channel();
        let digest = sha256([id.as_str(), tool, frozen].join("\0"));
        let p = Pending { session: session.into(), tool, card, digest, expires: now() + seconds as f64, answer };
        let public = p.public(&id);
        lock(&self.pending).insert(id.clone(), p);
        let _card = Card { gate: self, id, session: session.into() };
        self.bus.send(json!({"type": "approval", "session_id": session, "approval": public}));
        match tokio::time::timeout(Duration::from_secs(seconds), wait).await {
            Ok(Ok((Some(true), who))) => Ok(who),
            Ok(Ok((Some(false), who))) => Err((SAID_NO, who)),
            Ok(_) => Err((NEW_MESSAGE, "new message".into())),
            Err(_) => Err((NO_ANSWER, "timeout".into())),
        }
    }

    /// Long texts are shortened one by one, so the record stays readable and names its file.
    fn for_log(&self, card: &Map<String, Value>) -> String {
        let short = |v: &Value| match v {
            Value::String(s) => {
                let s = self.world.hide(s);
                let n = s.chars().count();
                Value::String(if n <= 3000 { s } else { format!("{}...[{} characters left out]...{}", start(&s, 2500), n - 3000, end(&s, 500)) })
            }
            other => other.clone(),
        };
        let short: Map<String, Value> = card.iter().map(|(k, v)| (k.clone(), short(v))).collect();
        self.world.hide(&Value::Object(short).to_string())
    }

    fn audit(&self, session: &str, tool: &str, args: &str, outcome: &str, who: &str, why: &str) {
        if let Err(e) = self.world.store.audit(session, tool, args, outcome, who, &self.world.hide(why)) {
            eprintln!("the record could not be written: {e}");
        }
    }

    /// Runs one tool for the model or for a button. The answer always has "ok", and "error" if it is false.
    pub async fn run(&self, session: &str, name: &str, args: &Value, ledger: &mut Ledger) -> Value {
        let before = self.interrupted(session);
        let Some(tool) = tools::find(name) else {
            let short: String = name.chars().take(80).collect();
            self.audit(session, &short, "", "refused: unknown tool", "", "");
            return json!({"ok": false, "error": format!("there is no tool called {short}")});
        };
        let mut note_down = |end: End, did: Option<String>| ledger.entries.push(Entry { tool: name.to_owned(), end, changes: tool.changes, did });
        let refuse = |why: &str| json!({"ok": false, "error": why});

        let args = match tool.arguments(args) {
            Ok(args) => args,
            Err(why) => {
                self.audit(session, name, "", "refused: bad arguments", "", &why);
                note_down(End::Failed(why.clone()), None);
                return refuse(&why);
            }
        };
        let job = Arc::new(Job { session: session.into(), args: args.clone(), world: self.world.clone(), cancel: Cancel::default() });
        let plan = match tool.plan.go(job.clone(), Value::Null).await.and_then(|p| p) {
            Ok(plan) => plan,
            Err(why) => {
                let why = self.world.hide(&why);
                let given: Map<String, Value> = args.iter().map(|(k, v)| (k.clone(), json!(v))).collect();
                self.audit(session, name, &self.for_log(&given), "refused", "policy", &why);
                self.bus.send(json!({"type": "tool", "session_id": session, "tool": name, "state": "failed", "why": visible(&why)}));
                note_down(End::Failed(why.clone()), None);
                return refuse(&why);
            }
        };
        let (mut asks, mut note) = (plan.asks.unwrap_or(tool.asks), if plan.note.is_empty() { tool.note.to_owned() } else { plan.note });
        if name == "remember" && self.has_seen_outside_text(session) {
            (asks, note) = (true, FROM_OUTSIDE.into()); // saved facts come back in later chats, so a planted one would last
        }
        let frozen = plan.exact.to_string();
        let mut card: Map<String, Value> = plan.card.iter().map(|(k, v)| (k.clone(), json!(visible(v.as_str().unwrap_or_default())))).collect();
        if !note.is_empty() {
            card.insert("please note".into(), json!(note));
        }
        let log = self.for_log(&plan.card);
        let mut who = "auto".to_owned();
        if asks && self.world.settings().autonomous {
            (asks, who) = (false, "autonomous".into()); // the record shows what ran without a question
            if self.interrupted(session) != before {
                self.audit(session, name, &log, "refused", &who, NEW_MESSAGE);
                note_down(End::Refused(NEW_MESSAGE.into()), None);
                return refuse(NEW_MESSAGE);
            }
        }
        if asks {
            let mut no = None;
            if self.interrupted(session) == before {
                match self.ask(session, tool.name, card, &frozen).await {
                    Ok(by) => who = by,
                    Err((why, by)) => (no, who) = (Some(why), by),
                }
            }
            if self.interrupted(session) != before {
                no = Some(NEW_MESSAGE); // even if it was allowed a moment earlier
            }
            if let Some(why) = no {
                self.audit(session, name, &log, "refused", &who, why);
                self.bus.send(json!({"type": "tool", "session_id": session, "tool": name, "state": "refused", "why": why}));
                note_down(End::Refused(why.into()), None);
                return refuse(why);
            }
        }

        self.audit(session, name, &log, "started", &who, ""); // before running, so a crash still leaves a record
        self.bus.send(json!({"type": "tool", "session_id": session, "tool": name, "state": "running"}));
        {
            let mut all = lock(&self.interrupts);
            let running = &mut all.entry(session.into()).or_default().1;
            running.retain(|c| !c.is_set()); // the finished ones
            running.push(job.cancel.clone());
        }
        let mut running = Running { gate: self, cancel: job.cancel.clone(), line: Some((session.into(), tool.name, log.clone(), who.clone())) };
        let exact = serde_json::from_str(&frozen).unwrap_or_default();
        let end = tool.run.go(job, exact).await.and_then(|o| o);
        running.line = None;
        drop(running);

        match end {
            Ok(done) => {
                self.audit(session, name, &log, "ok", &who, "");
                let did = done.did.map(|d| visible(&self.world.hide(&d)));
                self.bus.send(json!({"type": "tool", "session_id": session, "tool": name, "state": "done", "did": did}));
                note_down(End::Ok, did);
                ledger.pictures.extend(done.picture);
                let mut result = done.result;
                if let Some(o) = result.as_object_mut() {
                    o.shift_insert(0, "ok".into(), json!(true));
                }
                let result = self.clean(result, &mut WHOLE_RESULT.clone());
                ledger.see(&result);
                result
            }
            Err(why) => {
                let why = self.clean(json!(why), &mut 3000).as_str().unwrap_or_default().to_owned();
                self.audit(session, name, &log, "failed", &who, start(&why, 500));
                self.bus.send(json!({"type": "tool", "session_id": session, "tool": name, "state": "failed", "why": visible(start(&why, 300))}));
                note_down(End::Failed(why.clone()), None);
                refuse(&why)
            }
        }
    }

    /// Whether text from a file, page, window or program was in this chat. If that is not known, it counts as yes.
    fn has_seen_outside_text(&self, session: &str) -> bool {
        let store = &self.world.store;
        store.has_media(session).unwrap_or(true) || store.tools_used(session).map_or(true, |used| used.iter().any(|t| tools::find(t).is_none_or(|t| t.outside)))
    }

    /// Hides secrets and limits the size, at any depth. left: how many characters may still come.
    fn clean(&self, value: Value, left: &mut usize) -> Value {
        match value {
            Value::String(s) => {
                let mut s = self.world.hide(&s);
                let n = s.chars().count();
                if n > ONE_TEXT {
                    s = format!("{}\n...[{} characters cut]...\n{}", start(&s, ONE_TEXT / 2), n - ONE_TEXT, end(&s, ONE_TEXT / 2));
                }
                let n = s.chars().count();
                if n > *left {
                    s = format!("{}[cut: too long]", start(&s, *left));
                }
                *left = left.saturating_sub(n);
                Value::String(s)
            }
            Value::Array(items) => {
                let mut out = vec![];
                for v in items {
                    if *left == 0 {
                        out.push(json!("[cut: too long]"));
                        break;
                    }
                    out.push(self.clean(v, left));
                }
                Value::Array(out)
            }
            Value::Object(o) => Value::Object(o.into_iter().map(|(k, v)| (self.world.hide(&k), self.clean(v, left))).collect()),
            other => other,
        }
    }
}

/// The first n characters.
pub fn start(text: &str, n: usize) -> &str {
    text.char_indices().nth(n).map_or(text, |(i, _)| &text[..i])
}

/// The last n characters.
pub fn end(text: &str, n: usize) -> &str {
    if n == 0 {
        return "";
    }
    text.char_indices().rev().nth(n - 1).map_or(text, |(i, _)| &text[i..])
}
