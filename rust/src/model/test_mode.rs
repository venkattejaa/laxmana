//! Test mode, for trying Laxmana without a model, and a model that says what a test tells it to.

use std::collections::VecDeque;
use std::sync::Mutex;

use futures_util::{FutureExt, future::BoxFuture};
use serde_json::{Value, json};

use super::{Ask, Call, Message, Model, Reply, Role, Trouble};

/// Understands a few fixed sentences.
pub struct TestMode;

impl TestMode {
    fn say(&self, m: &[Message]) -> Reply {
        let text = |t: &str| Reply { text: t.into(), calls: vec![] };
        let call = |name: &str, args: Value| Reply { text: String::new(), calls: vec![Call { name: name.into(), args }] };
        if let Some(last) = m.last().filter(|l| l.role == Role::Tool) {
            let r: Value = serde_json::from_str(&last.text).unwrap_or_default();
            if r["ok"] != true {
                return text(&format!("That did not work: {}", r["error"].as_str().unwrap_or("no reason was given")));
            }
            let shown = ["text", "items", "files", "results", "reminders", "note"].iter().find_map(|k| r.get(*k)).map(|v| v.as_str().map_or(v.to_string(), str::to_owned)).unwrap_or("Done.".into());
            return text(&crate::safe::visible(crate::gate::start(&shown, 1500)));
        }
        let said = m.iter().rev().find(|m| m.role == Role::User).map_or("", |m| m.text.rsplit("</background>").next().unwrap_or("")).trim().to_owned();
        let after = |start: &str| said.to_lowercase().starts_with(start).then(|| said[start.len()..].trim().to_owned()).filter(|r| !r.is_empty());
        if let Some(path) = after("read ") {
            return call("read_file", json!({"path": path}));
        }
        if let Some(query) = after("search for ") {
            return call("web_search", json!({"query": query}));
        }
        if let Some(name) = after("open ") {
            return call("open_app", json!({"name": name}));
        }
        if let Some((path, content)) = after("write ").and_then(|r| r.split_once(": ").map(|(a, b)| (a.to_owned(), b.to_owned()))) {
            return call("write_file", json!({"path": path, "content": content}));
        }
        text("This is the test mode, without an AI model. Press the Model button to choose one. You can try: \"read notes.txt\", \"write notes.txt: hello\", \"open Notepad\" or \"search for dosa recipes\".")
    }
}

impl Model for TestMode {
    fn strong(&self) -> bool {
        true
    }
    fn room(&self) -> BoxFuture<'_, Result<usize, Trouble>> {
        async { Ok(100_000) }.boxed()
    }
    fn ask<'a>(&'a self, ask: Ask<'a>) -> BoxFuture<'a, Result<Reply, Trouble>> {
        let r = self.say(ask.messages);
        async move { Ok(r) }.boxed()
    }
}

/// For tests: gives these answers one after the other, and keeps what it was asked.
#[derive(Default)]
pub struct Script {
    pub answers: Mutex<VecDeque<Reply>>,
    pub asked: Mutex<Vec<(Vec<Message>, Vec<String>)>>,
    pub strong: bool,
}

impl Script {
    pub fn new(answers: Vec<Reply>) -> Script {
        Script { answers: Mutex::new(answers.into()), ..Default::default() }
    }
    pub fn text(t: &str) -> Reply {
        Reply { text: t.into(), calls: vec![] }
    }
    pub fn call(name: &str, args: Value) -> Reply {
        Reply { text: String::new(), calls: vec![Call { name: name.into(), args }] }
    }
}

impl Model for Script {
    fn strong(&self) -> bool {
        self.strong
    }
    fn room(&self) -> BoxFuture<'_, Result<usize, Trouble>> {
        async { Ok(6000) }.boxed()
    }
    fn ask<'a>(&'a self, ask: Ask<'a>) -> BoxFuture<'a, Result<Reply, Trouble>> {
        let tools = ask.tools.iter().filter_map(|t| t["function"]["name"].as_str().map(str::to_owned)).collect();
        self.asked.lock().unwrap().push((ask.messages.to_vec(), tools));
        let next = self.answers.lock().unwrap().pop_front();
        async move { next.ok_or(Trouble::Other("the script has no more answers".into())) }.boxed()
    }
}
