//! Several models and keys that take over from each other. One that has reached its limit rests, and the next one answers.

use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use futures_util::{FutureExt, future::BoxFuture};

use super::{Ask, Model, Reply, Trouble};

pub struct Member {
    /// For the user: "NVIDIA: nemotron", and the same for all keys of one model.
    pub name: String,
    /// What rests: this model with this key.
    pub id: String,
    pub model: Arc<dyn Model>,
}

/// Kept when the list of models changes, so a new list does not start with one that is over its limit.
#[derive(Default)]
pub struct Rests(Mutex<HashMap<String, (Instant, String)>>);

impl Rests {
    fn until(&self, id: &str) -> Option<(Duration, String)> {
        let all = self.0.lock().unwrap_or_else(|e| e.into_inner());
        all.get(id).and_then(|(t, why)| Some((t.checked_duration_since(Instant::now())?, why.clone())))
    }
    fn set(&self, id: &str, seconds: f64, why: String) {
        self.0.lock().unwrap_or_else(|e| e.into_inner()).insert(id.into(), (Instant::now() + Duration::from_secs_f64(seconds.clamp(1.0, 6.0 * 3600.0)), why));
    }
    /// After a new key, or when the user chose this model again.
    pub fn forget(&self, part: &str) {
        self.0.lock().unwrap_or_else(|e| e.into_inner()).retain(|id, _| !id.contains(part));
    }
}

pub struct Several {
    pub members: Vec<Member>,
    pub rests: Arc<Rests>,
    /// Tells the user when another model takes over.
    pub notice: Box<dyn Fn(String) + Send + Sync>,
}

fn pause(t: &Trouble) -> Option<f64> {
    match t {
        Trouble::Limit(_, wait) => Some(wait.unwrap_or(60.0)),
        Trouble::Key(_) => Some(3600.0),
        Trouble::Gone(_) => Some(3600.0),
        Trouble::Down(_) => Some(30.0),
        Trouble::Blind(_) => Some(0.0), // it still answers questions without pictures
        Trouble::Other(_) => None,
    }
}

impl Several {
    async fn answer(&self, ask: Ask<'_>) -> Result<Reply, Trouble> {
        let mut last: Option<Trouble> = None;
        let mut first_name: Option<&str> = None;
        for m in &self.members {
            if let Some((left, why)) = self.rests.until(&m.id) {
                last.get_or_insert(Trouble::Limit(why, Some(left.as_secs_f64())));
                first_name.get_or_insert(&m.name);
                continue;
            }
            if first_name.is_some_and(|n| n != m.name) {
                (self.notice)(format!("{} answers this time. {}", m.name, last.as_ref().map(ToString::to_string).unwrap_or_default()));
            }
            let again = Ask { messages: ask.messages, turn: ask.turn, tools: ask.tools, schema: ask.schema, most: ask.most, show: ask.show };
            match m.model.ask(again).await {
                Ok(reply) => return Ok(reply),
                Err(t) => {
                    let Some(seconds) = pause(&t) else { return Err(t) };
                    if seconds > 0.0 {
                        self.rests.set(&m.id, seconds, t.to_string());
                    }
                    (ask.show)("");
                    first_name.get_or_insert(&m.name);
                    last = Some(t);
                }
            }
        }
        Err(last.unwrap_or(Trouble::Other("No model is set up. Press the Model button.".into())))
    }
}

impl Model for Several {
    fn strong(&self) -> bool {
        self.members.iter().find(|m| self.rests.until(&m.id).is_none()).or(self.members.first()).is_some_and(|m| m.model.strong())
    }
    fn room(&self) -> BoxFuture<'_, Result<usize, Trouble>> {
        async {
            let mut last = None;
            for m in &self.members {
                if self.rests.until(&m.id).is_some() {
                    continue;
                }
                match m.model.room().await {
                    Ok(n) => return Ok(n),
                    Err(t) => { // a model on this computer that does not start. The next one may work
                        let Some(seconds) = pause(&t) else { return Err(t) };
                        self.rests.set(&m.id, seconds, t.to_string());
                        last.get_or_insert(t);
                    }
                }
            }
            match (last, self.members.first()) {
                (Some(t), _) => Err(t),
                (None, Some(m)) => m.model.room().await,
                (None, None) => Err(Trouble::Other("No model is set up. Press the Model button.".into())),
            }
        }.boxed()
    }
    fn ask<'a>(&'a self, ask: Ask<'a>) -> BoxFuture<'a, Result<Reply, Trouble>> {
        self.answer(ask).boxed()
    }
}

#[cfg(test)]
mod tests {
    use super::super::Message;
    use super::*;

    struct Fixed(Result<&'static str, Trouble>, Mutex<usize>);
    impl Model for Fixed {
        fn strong(&self) -> bool {
            true
        }
        fn room(&self) -> BoxFuture<'_, Result<usize, Trouble>> {
            async { Ok(1000) }.boxed()
        }
        fn ask<'a>(&'a self, _: Ask<'a>) -> BoxFuture<'a, Result<Reply, Trouble>> {
            *self.1.lock().unwrap() += 1;
            let r = self.0.clone().map(|t| Reply { text: t.into(), calls: vec![] });
            async move { r }.boxed()
        }
    }

    #[tokio::test]
    async fn the_next_one_answers_while_the_first_rests() {
        let full = Arc::new(Fixed(Err(Trouble::Limit("full".into(), Some(500.0))), Mutex::new(0)));
        let good = Arc::new(Fixed(Ok("hello"), Mutex::new(0)));
        let member = |name: &str, id: &str, model: &Arc<Fixed>| Member { name: name.into(), id: id.into(), model: model.clone() };
        let said = Arc::new(Mutex::new(vec![]));
        let heard = said.clone();
        let s = Several { members: vec![member("A", "a:1", &full), member("A", "a:2", &full), member("B", "b", &good)], rests: Arc::default(), notice: Box::new(move |t| heard.lock().unwrap().push(t)) };
        let m = [Message::user("hi")];
        for _ in 0..3 {
            assert_eq!(s.ask(Ask::of(&m)).await.unwrap().text, "hello");
        }
        assert_eq!((*full.1.lock().unwrap(), *good.1.lock().unwrap()), (2, 3), "each full key is asked once");
        assert_eq!(said.lock().unwrap()[0], "B answers this time. full");
        s.rests.forget("a:");
        s.ask(Ask::of(&m)).await.unwrap();
        assert_eq!(*full.1.lock().unwrap(), 4);
        let bad = Arc::new(Fixed(Err(Trouble::Other("odd".into())), Mutex::new(0)));
        let s = Several { members: vec![member("A", "x", &bad), member("B", "b", &good)], rests: Arc::default(), notice: Box::new(|_| {}) };
        assert_eq!(s.ask(Ask::of(&m)).await.unwrap_err().to_string(), "odd", "a mistake in the request is not hidden by asking others");
    }
}
