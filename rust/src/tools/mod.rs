//! What Laxmana can do. Every tool says which kind of request it is for, whether it asks first and whether it changes something.
//!
//! A tool works in two steps. `plan` finds the exact target without changing anything: the app behind a name, the lines a change would
//! touch, the notes that would be saved. The user sees that and says yes or no. `run` then gets this plan and nothing else.

pub mod apps;
pub mod commands;
pub mod desktop;
pub mod files;
pub mod inside;
pub mod little;
pub mod notes;
pub mod own;
pub mod pages;
pub mod search;
pub mod system;
pub mod web;

use std::collections::{BTreeMap, HashMap, HashSet};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, RwLock};

use futures_util::future::BoxFuture;
use serde_json::{Map, Value, json};

use crate::config::Settings;
use crate::store::Store;

/// What a request is about. The model gets only the tools of one or two kinds.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum Kind {
    Talk,
    Web,
    Files,
    Notes,
    Apps,
    Computer,
    Reminders,
    Memory,
}

impl Kind {
    pub const ALL: [Kind; 8] = [Kind::Talk, Kind::Web, Kind::Files, Kind::Notes, Kind::Apps, Kind::Computer, Kind::Reminders, Kind::Memory];

    pub fn name(self) -> &'static str {
        match self {
            Kind::Talk => "talk",
            Kind::Web => "web",
            Kind::Files => "files",
            Kind::Notes => "notes",
            Kind::Apps => "apps",
            Kind::Computer => "computer",
            Kind::Reminders => "reminders",
            Kind::Memory => "memory",
        }
    }

    pub fn from(name: &str) -> Option<Kind> {
        Kind::ALL.into_iter().find(|k| k.name() == name.trim().to_lowercase())
    }

    /// For the model, when it has to choose one.
    pub fn about(self) -> &'static str {
        match self {
            Kind::Talk => "a greeting, an opinion, general knowledge, writing, explaining or maths; nothing has to be looked up or done",
            Kind::Web => "search the internet, research a topic, news, prices, weather, read a web page, play a video or music",
            Kind::Files => "find, read, write, change or delete the user's files and folders",
            Kind::Notes => "notes in the Notepad app that are open and not saved yet",
            Kind::Apps => "open or close a program, see which windows are open, read, click or type in the window of an app",
            Kind::Computer => "how the computer is doing, why it is slow, settings, volume, clipboard, screenshot, commands, Python scripts",
            Kind::Reminders => "remind the user later, timers, show a notification",
            Kind::Memory => "remember a fact about the user, or what is known about them",
        }
    }
}

pub struct Param {
    pub name: &'static str,
    pub about: &'static str,
    pub most: usize,
    pub needed: bool,
}

pub const fn needs(name: &'static str, about: &'static str, most: usize) -> Param {
    Param { name, about, most, needed: true }
}

pub const fn may(name: &'static str, about: &'static str, most: usize) -> Param {
    Param { name, about, most, needed: false }
}

pub type Args = BTreeMap<String, String>;

/// What is needed by all tools.
pub struct World {
    pub settings: RwLock<Settings>,
    pub store: Arc<Store>,
    /// Exact secrets, such as the token of the page, that never leave in a result.
    pub private: RwLock<Vec<String>>,
    /// Addresses that a search returned in this chat. Reading them needs no further question.
    pub found: Mutex<HashMap<String, HashSet<String>>>,
    /// What the user asked for, so that a long page can be cut to what matters.
    pub goals: Mutex<HashMap<String, String>>,
    pub reminder_added: tokio::sync::Notify,
}

impl World {
    pub fn new(settings: Settings, store: Arc<Store>) -> World {
        World { settings: RwLock::new(settings), store, private: RwLock::default(), found: Mutex::default(), goals: Mutex::default(), reminder_added: tokio::sync::Notify::new() }
    }

    pub fn settings(&self) -> Settings {
        self.settings.read().unwrap_or_else(|e| e.into_inner()).clone()
    }

    /// Changes these settings, and remembers them in config.json. If they can't be saved, nothing is different.
    pub fn change(&self, names: &[&str], f: impl FnOnce(&mut Settings)) -> anyhow::Result<()> {
        let mut now = self.settings.write().unwrap_or_else(|e| e.into_inner());
        let mut new = now.clone();
        f(&mut new);
        new.save(names)?;
        *now = new;
        Ok(())
    }

    pub fn goal(&self, session: &str) -> String {
        self.goals.lock().unwrap_or_else(|e| e.into_inner()).get(session).cloned().unwrap_or_default()
    }

    pub fn was_found(&self, session: &str, url: &str) -> bool {
        self.found.lock().unwrap_or_else(|e| e.into_inner()).get(session).is_some_and(|f| f.contains(url))
    }

    /// Takes out secrets.
    pub fn hide(&self, text: &str) -> String {
        let mut text = text.to_owned();
        for secret in self.private.read().unwrap_or_else(|e| e.into_inner()).iter().filter(|s| !s.is_empty()) {
            text = text.replace(secret, "[REDACTED]");
        }
        crate::safe::redact(&text)
    }
}

/// Set when the user stops or sends a new message.
#[derive(Clone, Default)]
pub struct Cancel(Arc<AtomicBool>);

impl Cancel {
    pub fn set(&self) {
        self.0.store(true, Ordering::Relaxed);
    }
    pub fn is_set(&self) -> bool {
        self.0.load(Ordering::Relaxed)
    }
}

pub struct Job {
    pub session: String,
    pub args: Args,
    pub world: Arc<World>,
    pub cancel: Cancel,
}

impl Job {
    pub fn arg(&self, name: &str) -> &str {
        self.args.get(name).map_or("", String::as_str)
    }
}

/// What the user sees and approves, and what runs then.
#[derive(Default)]
pub struct Plan {
    /// For the card, in this order.
    pub card: Map<String, Value>,
    /// The only thing that `run` gets. The approval covers it too.
    pub exact: Value,
    pub note: String,
    /// None: as the tool says. Some: this time it is different.
    pub asks: Option<bool>,
}

impl Plan {
    pub fn new(exact: Value) -> Plan {
        Plan { exact, ..Default::default() }
    }
    pub fn show(mut self, name: &str, value: impl Into<String>) -> Plan {
        self.card.insert(name.into(), Value::String(value.into()));
        self
    }
    pub fn note(mut self, text: impl Into<String>) -> Plan {
        self.note = text.into();
        self
    }
    pub fn asks(mut self, yes: bool) -> Plan {
        self.asks = Some(yes);
        self
    }
}

pub struct Done {
    /// For the model.
    pub result: Value,
    /// For the user: what is different now, or what was opened.
    pub did: Option<String>,
    /// A PNG picture for the model to look at.
    pub picture: Option<Vec<u8>>,
}

impl From<Value> for Done {
    fn from(result: Value) -> Done {
        Done { result, did: None, picture: None }
    }
}

pub fn did(result: Value, words: impl Into<String>) -> Result<Done, String> {
    Ok(Done { result, did: Some(words.into()), picture: None })
}

pub type Planned = Result<Plan, String>;
pub type Outcome = Result<Done, String>;

pub enum Step<T> {
    /// Works on this computer and may take a moment.
    Here(fn(&Job, &Value) -> T),
    /// Waits for the network or for a program.
    Waits(fn(Arc<Job>, Value) -> BoxFuture<'static, T>),
    /// Made while the program runs, from the user's own tools.
    Made(Box<dyn Fn(Arc<Job>, Value) -> BoxFuture<'static, T> + Send + Sync>),
}

impl<T: Send + 'static> Step<T> {
    pub async fn go(&self, job: Arc<Job>, exact: Value) -> Result<T, String> {
        match self {
            Step::Here(f) => {
                let f = *f;
                tokio::task::spawn_blocking(move || f(&job, &exact)).await.map_err(|_| "this step crashed".to_owned())
            }
            Step::Waits(f) => Ok(f(job, exact).await),
            Step::Made(f) => Ok(f(job, exact).await),
        }
    }
}

pub struct Tool {
    pub name: &'static str,
    pub kind: Kind,
    /// For the model.
    pub about: &'static str,
    pub params: Vec<Param>,
    /// Whether the user is asked first.
    pub asks: bool,
    /// Whether something is saved, sent or changed when it works. Opening and looking do not count.
    pub changes: bool,
    /// Whether its result can hold text that somebody else wrote.
    pub outside: bool,
    /// Always on the card.
    pub note: &'static str,
    pub plan: Step<Planned>,
    pub run: Step<Outcome>,
}

/// The plan of a tool that needs nothing but its arguments.
pub fn as_given(job: &Job, _: &Value) -> Planned {
    let mut plan = Plan::new(json!(job.args));
    for (name, value) in &job.args {
        plan = plan.show(name, value.clone());
    }
    Ok(plan)
}

impl Tool {
    pub fn for_model(&self, autonomous: bool) -> Value {
        let props: Map<String, Value> = self.params.iter().map(|p| (p.name.to_owned(), json!({"type": "string", "description": p.about}))).collect();
        let needed: Vec<&str> = self.params.iter().filter(|p| p.needed).map(|p| p.name).collect();
        let about = if self.asks && !autonomous { format!("{} The user is asked first.", self.about) } else { self.about.to_owned() };
        json!({"type": "function", "function": {"name": self.name, "description": about, "parameters": {"type": "object", "properties": props, "required": needed}}})
    }

    /// Small models use other names for the same thing, and numbers instead of text. If it is clear what they mean, that is fine.
    pub fn arguments(&self, given: &Value) -> Result<Args, String> {
        let empty = Map::new();
        let given = match given {
            Value::Object(o) => o,
            Value::Null => &empty,
            _ => return Err("the arguments must be an object".into()),
        };
        let mut args = Args::new();
        let mut unknown = vec![];
        for (name, value) in given {
            let text = match value {
                Value::String(s) => s.clone(),
                Value::Null => continue,
                Value::Number(n) => n.to_string(),
                Value::Bool(b) => b.to_string(),
                Value::Array(a) if a.iter().all(Value::is_string) => a.iter().filter_map(Value::as_str).collect::<Vec<_>>().join("\n"),
                other => other.to_string(),
            };
            match self.params.iter().find(|p| p.name.eq_ignore_ascii_case(name)) {
                Some(p) => {
                    args.insert(p.name.into(), text);
                }
                None => unknown.push((name.clone(), text)),
            }
        }
        let mut missing: Vec<&Param> = self.params.iter().filter(|p| p.needed && !args.contains_key(p.name)).collect();
        if missing.len() == 1 && unknown.len() == 1 {
            args.insert(missing.remove(0).name.into(), unknown.remove(0).1);
        }
        if let Some(p) = missing.first() {
            let example: Vec<String> = self.params.iter().filter(|p| p.needed).map(|p| format!("{} ({})", p.name, p.about)).collect();
            return Err(format!("{} is missing. {} needs: {}", p.name, self.name, example.join(", ")));
        }
        for p in &self.params {
            if args.get(p.name).is_some_and(|v| v.chars().count() > p.most) {
                return Err(format!("{} is too long: at most {} characters", p.name, p.most));
            }
        }
        Ok(args)
    }
}

/// All tools that Laxmana brings.
pub fn all() -> &'static [Tool] {
    static ALL: std::sync::LazyLock<Vec<Tool>> = std::sync::LazyLock::new(|| {
        let mut all = vec![];
        all.extend(files::tools());
        all.extend(web::tools());
        all.extend(notes::tools());
        all.extend(apps::tools());
        all.extend(inside::tools());
        all.extend(system::tools());
        all.extend(desktop::tools());
        all.extend(commands::tools());
        all.extend(little::tools());
        all
    });
    &ALL
}

fn built_in(name: &str) -> Option<&'static Tool> {
    all().iter().find(|t| t.name == name)
}

/// With the user's own.
pub fn everything() -> impl Iterator<Item = &'static Tool> {
    all().iter().chain(own::all())
}

pub fn find(name: &str) -> Option<&'static Tool> {
    everything().find(|t| t.name == name)
}

/// Words that are close to a name, for an error that helps: the longest common part first.
pub fn nearest<'a>(wanted: &str, names: impl Iterator<Item = &'a str>, most: usize) -> Vec<&'a str> {
    let split = |s: &str| -> Vec<String> { s.to_lowercase().split(|c: char| !c.is_alphanumeric()).filter(|w| w.len() > 1).map(str::to_owned).collect() };
    let words = split(wanted);
    let mut scored: Vec<(usize, &str)> = names
        .filter_map(|n| {
            let theirs = split(n);
            let score: usize = words.iter().map(|w| theirs.iter().map(|t| if t == w { 2 * w.len() } else if t.contains(w.as_str()) || w.contains(t.as_str()) { w.len().min(t.len()) } else { 0 }).max().unwrap_or(0)).sum();
            (score > 2).then_some((score, n))
        })
        .collect();
    scored.sort_by(|a, b| b.0.cmp(&a.0).then(a.1.len().cmp(&b.1.len())));
    scored.into_iter().take(most).map(|(_, n)| n).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_tool_is_well_formed() {
        let mut seen = HashSet::new();
        for t in all() {
            assert!(seen.insert(t.name), "{} twice", t.name);
            assert!(t.kind != Kind::Talk, "{}: a talk needs no tools", t.name);
            assert!(t.about.len() < 330, "{}: too long for a small model ({})", t.name, t.about.len());
            assert!(t.params.len() <= 3, "{}: too many parameters for a small model", t.name);
        }
        for k in &Kind::ALL[1..] {
            let n = all().iter().filter(|t| t.kind == *k).count();
            assert!((1..=10).contains(&n), "{}: {n} tools", k.name());
        }
    }

    #[test]
    fn nothing_changes_without_a_question() {
        // The complete list of what runs without asking. A new tool that is not here has to ask.
        let free: Vec<&str> = all().iter().filter(|t| !t.asks).map(|t| t.name).collect();
        assert_eq!(free, ["list_dir", "search_files", "search_text", "read_file", "system_info", "list_reminders", "remember", "recall"]);
    }

    #[test]
    fn loose_arguments_are_understood_when_they_are_clear() {
        let t = find("web_search").unwrap();
        assert_eq!(t.arguments(&json!({"q": "llm"})).unwrap()["query"], "llm");
        assert_eq!(t.arguments(&json!({"Query": 5})).unwrap()["query"], "5");
        assert_eq!(t.arguments(&json!({"query": ["a", "b"]})).unwrap()["query"], "a\nb");
        assert!(t.arguments(&json!({})).unwrap_err().contains("query is missing"));
        assert!(t.arguments(&json!({"a": "1", "b": "2"})).is_err());
        assert!(t.arguments(&json!("llm")).is_err());
        assert!(t.arguments(&json!({"query": "x".repeat(5000)})).unwrap_err().contains("too long"));
    }

    #[test]
    fn near_names() {
        let names = ["Notepad", "Paint", "Google Chrome", "Visual Studio Code"];
        assert_eq!(nearest("Notepad++", names.into_iter(), 3), ["Notepad"]);
        assert_eq!(nearest("chrome browser", names.into_iter(), 3), ["Google Chrome"]);
        assert!(nearest("Blender", names.into_iter(), 3).is_empty());
    }
}
