//! Language models: what is asked, what comes back, and what can go wrong.

pub mod context;
pub mod http;
pub mod several;
pub mod test_mode;
pub mod words;

use std::sync::Arc;

use futures_util::future::BoxFuture;
use serde_json::Value;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Role {
    System,
    User,
    Assistant,
    /// The result of a tool. Results stand right after the message with their calls, in the same order.
    Tool,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Call {
    pub name: String,
    pub args: Value,
}

#[derive(Clone, Debug)]
pub struct Picture {
    pub label: String,
    pub mime: String,
    pub tokens: usize,
    pub data: Arc<Vec<u8>>,
    /// Sent with the message that is answered now. Without a model that sees, that is an error, not something to leave out.
    pub new: bool,
}

#[derive(Clone, Debug)]
pub struct Message {
    pub role: Role,
    pub text: String,
    pub calls: Vec<Call>,
    pub pictures: Vec<Picture>,
}

impl Message {
    fn new(role: Role, text: impl Into<String>) -> Message {
        Message { role, text: text.into(), calls: vec![], pictures: vec![] }
    }
    pub fn system(text: impl Into<String>) -> Message {
        Message::new(Role::System, text)
    }
    pub fn user(text: impl Into<String>) -> Message {
        Message::new(Role::User, text)
    }
    pub fn assistant(text: impl Into<String>) -> Message {
        Message::new(Role::Assistant, text)
    }
    pub fn calls(text: impl Into<String>, calls: Vec<Call>) -> Message {
        Message { calls, ..Message::new(Role::Assistant, text) }
    }
    pub fn result(value: &Value) -> Message {
        Message::new(Role::Tool, value.to_string())
    }
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Reply {
    pub text: String,
    pub calls: Vec<Call>,
}

pub struct Ask<'a> {
    pub messages: &'a [Message],
    /// Where the message that is answered now begins. Everything before it may be left out if there is too little room.
    pub turn: usize,
    pub tools: &'a [Value],
    /// The answer has to be JSON of this form.
    pub schema: Option<&'a Value>,
    /// Longest answer in tokens, if it should be shorter than usual.
    pub most: Option<usize>,
    /// Gets the answer so far, again and again while it is written. An empty text means that it starts again.
    pub show: &'a (dyn Fn(&str) + Send + Sync),
}

pub fn quiet(_: &str) {}

impl<'a> Ask<'a> {
    pub fn of(messages: &'a [Message]) -> Ask<'a> {
        Ask { messages, turn: messages.len().saturating_sub(1), tools: &[], schema: None, most: None, show: &quiet }
    }
}

/// Why a model did not answer. The text is for the user.
#[derive(Clone, Debug, PartialEq)]
pub enum Trouble {
    /// Too many requests for now, and for how many seconds if that is known.
    Limit(String, Option<f64>),
    Key(String),
    /// This service does not have the model.
    Gone(String),
    Down(String),
    /// It can't look at pictures.
    Blind(String),
    Other(String),
}

impl std::fmt::Display for Trouble {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let (Trouble::Limit(t, _) | Trouble::Key(t) | Trouble::Gone(t) | Trouble::Down(t) | Trouble::Blind(t) | Trouble::Other(t)) = self;
        f.write_str(t)
    }
}

pub trait Model: Send + Sync {
    /// A big model gets all tools and plans by itself. A small one gets a few tools, and the program plans for it.
    fn strong(&self) -> bool;
    /// How many tokens it can take in now. A model on this computer may have to be loaded for that.
    fn room(&self) -> BoxFuture<'_, Result<usize, Trouble>>;
    fn ask<'a>(&'a self, ask: Ask<'a>) -> BoxFuture<'a, Result<Reply, Trouble>>;
}
