//! Makes the model in use from the settings, with its backups behind it.

use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use futures_util::{FutureExt, future::BoxFuture};
use serde_json::json;

use crate::bus::Bus;
use crate::config::{Choice, Settings};
use crate::engine::{Engine, Using};
use crate::model::http::Server;
use crate::model::several::{Member, Rests, Several};
use crate::model::test_mode::TestMode;
use crate::model::{Ask, Call, Message, Model, Reply, Role, Trouble};
use crate::store::sha256;
use crate::{connect, services, shelf};

const NEEDS: usize = 8000; // tokens. The rules and a few tools take about a third of this
const USUAL: usize = 8192; // if a server on this computer doesn't say how much it can take in

/// The longest answer for so much room.
fn answer(room: usize) -> usize {
    if room < 12_000 { 1024 } else { (room / 4).min(8192) }
}

/// A model that Laxmana runs itself. While it loads, everybody waits: a chat that belongs on this computer must not go to a cloud model
/// in the user's list only because the disk is slow.
struct Builtin {
    engine: Arc<Engine>,
    id: String,
    title: String,
    small: bool,
    seconds: u64,
    server: Mutex<Option<Arc<Server>>>,
    /// The pictures (as SHA-256) and the question of the last look, and what it saw.
    seen: Mutex<(Vec<String>, String, String)>,
}

impl Builtin {
    async fn server(&self) -> Result<(Using, Arc<Server>), Trouble> {
        let using = self.engine.ready(&self.id).await.map_err(Trouble::Down)?;
        let mut kept = self.server.lock().unwrap_or_else(|e| e.into_inner());
        let server = kept.take().filter(|s| s.key.as_ref() == Some(&using.running.key)).unwrap_or_else(|| { // another address and key after each start
            let r = &using.running;
            let mut s = Server::new("The model in Laxmana", &r.url, Some(r.key.clone()), &self.title);
            (s.room, s.answer, s.seconds) = (r.room, answer(r.room), self.seconds);
            Arc::new(if r.sees { s } else { s.without_pictures() })
        });
        *kept = Some(server.clone());
        Ok((using, server))
    }

    /// A small model sees pictures well, but not while it has tools: then it tries to open them as files. Measured with Qwen 3.5 2B:
    /// 12 of 12 colours right without tools, 1 of 12 with them. So it looks without tools, and goes on with what it saw. That comes as the
    /// result of a tool, because words in a picture are information and not the user's.
    /// Gives the messages, and where the message that is answered begins now.
    async fn look_first(&self, server: &Server, messages: &[Message], turn: usize) -> Result<(Vec<Message>, usize), Trouble> {
        let Some(at) = messages.iter().rposition(|m| !m.pictures.is_empty()) else { return Ok((messages.to_vec(), turn)) };
        let (asked, pictures) = (messages[at].text.clone(), &messages[at].pictures);
        let which: Vec<String> = pictures.iter().map(|p| sha256(p.data.as_slice())).collect();
        let known = { let s = self.seen.lock().unwrap_or_else(|e| e.into_inner()); (s.0 == which && s.1 == asked).then(|| s.2.clone()) };
        let saw = match known {
            Some(t) => t,
            None => {
                let help = if asked.trim().is_empty() { String::new() } else { format!(" Be exact about whatever helps with this request, but don't carry it out: {asked}") };
                let m = [Message { pictures: pictures.clone(), ..Message::user(format!("Describe what is in the picture: colours, things, people and all text that can be read.{help}")) }];
                let t = server.ask(Ask::of(&m)).await?.text;
                *self.seen.lock().unwrap_or_else(|e| e.into_inner()) = (which, asked, t.clone());
                t
            }
        };
        let mut out: Vec<Message> = messages.iter().map(|m| Message { pictures: vec![], ..m.clone() }).collect();
        let labels: Vec<&str> = pictures.iter().map(|p| p.label.as_str()).collect();
        out.splice(at + 1..at + 1, [Message::calls("", vec![Call { name: "look_at_pictures".into(), args: json!({"pictures": labels}) }]), Message::result(&json!({"ok": true, "seen": saw}))]);
        Ok((out, if at < turn { turn + 2 } else { turn }))
    }
}

impl Model for Builtin {
    fn strong(&self) -> bool {
        false
    }
    fn room(&self) -> BoxFuture<'_, Result<usize, Trouble>> {
        async { Ok(self.server().await?.1.room) }.boxed()
    }
    fn ask<'a>(&'a self, ask: Ask<'a>) -> BoxFuture<'a, Result<Reply, Trouble>> {
        async move {
            let (using, server) = self.server().await?;
            let result = if self.small && using.running.sees && !ask.tools.is_empty() && ask.messages.iter().any(|m| m.role == Role::User && !m.pictures.is_empty()) {
                match self.look_first(&server, ask.messages, ask.turn).await {
                    Ok((messages, turn)) => server.ask(Ask { messages: &messages, turn, ..ask }).await,
                    Err(t) => Err(t),
                }
            } else {
                server.ask(ask).await
            };
            result.map_err(|t| match t {
                Trouble::Down(_) => Trouble::Down(format!("{} stopped in the middle, perhaps because the memory was full. Send your message again to start it again, or press the Model button to choose a smaller one.", self.title)),
                t => t,
            })
        }.boxed()
    }
}

/// A model that another app runs on this computer. Its server decides how much it can take in, and quietly cuts off the start of anything
/// longer, which is where the rules are. So the server is asked first.
struct Local {
    url: String,
    model: String,
    seconds: u64,
    now: tokio::sync::Mutex<(Option<Instant>, Arc<Server>)>,
}

impl Local {
    fn new(c: &Choice, seconds: u64) -> Local {
        Local { url: c.url.clone(), model: c.model.clone(), seconds, now: tokio::sync::Mutex::new((None, Arc::new(Local::server(&c.url, &c.model, seconds, USUAL)))) }
    }

    fn server(url: &str, model: &str, seconds: u64, room: usize) -> Server {
        let mut s = Server::new("The model server on this computer", url, None, model);
        (s.room, s.answer, s.seconds) = (room, answer(room), seconds);
        s
    }

    /// Asks again now and then, because the user can change the size at any time.
    async fn current(&self) -> Result<Arc<Server>, Trouble> {
        let mut now = self.now.lock().await;
        if now.0.is_none_or(|t| t.elapsed() > Duration::from_secs(30)) {
            let Some(room) = connect::context_length(&self.url, &self.model, self.seconds).await.map_err(Trouble::Other)? else { return Ok(now.1.clone()) }; // it is off or doesn't say
            if room < NEEDS {
                return Err(Trouble::Other(format!("{} has room for only {room} tokens, and Laxmana needs at least {NEEDS}. Raise the context length in the settings of the app that runs it (16,000 is better, but takes more memory). \
                                                   Then send your message again.", self.model)));
            }
            if room != now.1.room || now.0.is_none() {
                let server = Local::server(&self.url, &self.model, self.seconds, room);
                now.1 = Arc::new(if connect::sees_pictures(&self.url, &self.model).await == Some(false) { server.without_pictures() } else { server }); // some would just ignore them
            }
            now.0 = Some(Instant::now());
        }
        Ok(now.1.clone())
    }
}

impl Model for Local {
    fn strong(&self) -> bool {
        false
    }
    fn room(&self) -> BoxFuture<'_, Result<usize, Trouble>> {
        async { Ok(self.current().await?.room) }.boxed()
    }
    fn ask<'a>(&'a self, ask: Ask<'a>) -> BoxFuture<'a, Result<Reply, Trouble>> {
        async move { self.current().await?.ask(ask).await }.boxed()
    }
}

/// One for a model on this computer, and one for each key of a cloud service.
fn members(s: &Settings, c: &Choice, engine: &Arc<Engine>) -> Result<Vec<Member>, String> {
    let name = services::name_of(s, c);
    let one = |model: Arc<dyn Model>| vec![Member { name: name.clone(), id: format!("{} {}", c.provider, c.model), model }];
    match c.provider.as_str() {
        "builtin" => {
            engine.has(&c.model)?; // so a model that was deleted is reported now, not in the middle of a chat
            Ok(one(Arc::new(Builtin {
                engine: engine.clone(), id: c.model.clone(), title: shelf::title(s, &c.model), small: shelf::small(s, &c.model), seconds: s.model_seconds, server: Mutex::default(), seen: Mutex::default(),
            })))
        }
        "local" => match connect::not_here(&c.model) {
            Some(why) => Err(why),
            None => Ok(one(Arc::new(Local::new(c, s.model_seconds)))),
        },
        id => {
            let service = services::find(s, id).ok_or("This service is not in the list any more. Press the Model button to choose another.")?;
            let keys = services::keys(s, &service);
            if keys.is_empty() {
                return Err(format!("No {} key saved. Press the Model button on the laptop page to add one.", service.name));
            }
            Ok(keys.into_iter().map(|(key_name, key)| {
                let mut m = Server::new(&service.name, &service.url, Some(key), &c.model);
                (m.room, m.answer, m.seconds, m.openai) = (s.context_tokens, s.max_tokens.min(service.answer), s.model_seconds, id == "openai");
                Member { name: name.clone(), id: format!("{id} {} {key_name}", c.model), model: Arc::new(m) }
            }).collect())
        }
    }
}

/// The model in use. Says why if the first one can't be used. May wait for the password store.
pub fn make(s: &Settings, engine: &Arc<Engine>, rests: &Arc<Rests>, bus: &Arc<Bus>) -> Result<Arc<dyn Model>, String> {
    let mut all = services::choices(s).into_iter();
    let Some(first) = all.next() else {
        return if s.provider == "fake" { Ok(Arc::new(TestMode)) } else { Err("The service of the model in use is not in the list any more. Press the Model button to choose another.".into()) };
    };
    if first.provider != s.provider {
        return Err("The service of the model in use is not in the list any more. Press the Model button to choose another.".into());
    }
    let mut found = members(s, &first, engine)?;
    for c in all {
        match members(s, &c, engine) {
            Ok(more) => found.extend(more),
            Err(why) => bus.send(json!({"type": "notice", "detail": format!("A backup is not used: {why}")})),
        }
    }
    let bus = bus.clone();
    Ok(Arc::new(Several { members: found, rests: rests.clone(), notice: Box::new(move |t| bus.send(json!({"type": "notice", "detail": t}))) }))
}
