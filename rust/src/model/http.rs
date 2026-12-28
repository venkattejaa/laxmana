//! Speaks OpenAI's protocol, which nearly every service and every model server knows.

use std::sync::Mutex;
use std::time::{Duration, Instant};

use futures_util::{FutureExt, StreamExt, future::BoxFuture};
use serde_json::{Map, Value, json};

use super::{Ask, Call, Model, Reply, Trouble, context, words};
use crate::gate::start;

const SHOW_EVERY: Duration = Duration::from_millis(80);
const PATIENCE: f64 = 20.0; // seconds that waiting for a service is better than going on without it
const MOST_PICTURES: usize = 32;

/// What this server turned out not to know.
#[derive(Clone, Copy, Debug)]
struct Habits {
    streams: bool,
    schemas: bool,
    pictures: usize,
    /// Thinking was turned off, because it used up all the room.
    no_thoughts: bool,
}

pub struct Server {
    /// For messages to the user: "NVIDIA", "The model on this computer".
    pub name: String,
    pub url: String,
    pub key: Option<String>,
    pub model: String,
    /// Tokens for everything together, and the longest answer.
    pub room: usize,
    pub answer: usize,
    pub seconds: u64,
    pub strong: bool,
    /// OpenAI's newer models refuse the older name for the longest answer, and any temperature but their own.
    pub openai: bool,
    pub client: reqwest::Client,
    habits: Mutex<Habits>,
}

enum End {
    Done(Reply),
    /// The answer was cut. Whether it was thinking until then, and whether it went round in circles.
    Cut { thinking: bool, circles: bool },
}

#[derive(Default)]
struct Answer {
    text: String,
    calls: Vec<(String, String)>,
    /// The number and the id that the server gave each call.
    marks: Vec<(Option<u64>, String)>,
    reason: Option<String>,
    thought: bool,
    circles: bool,
}

impl Server {
    pub fn new(name: &str, url: &str, key: Option<String>, model: &str) -> Server {
        let here = url::Url::parse(url).ok().is_some_and(|u| matches!(u.host_str(), Some("127.0.0.1" | "localhost" | "[::1]")));
        let mut client = reqwest::Client::builder().connect_timeout(Duration::from_secs(15)).redirect(reqwest::redirect::Policy::none());
        if here {
            client = client.no_proxy(); // a chat with a model on this computer must not leave through a proxy
        }
        Server {
            name: name.into(), url: url.trim_end_matches('/').into(), key, model: model.into(), room: 128_000, answer: 8192, seconds: 1200, strong: !here, openai: false,
            client: client.build().expect("a web client"), habits: Mutex::new(Habits { streams: true, schemas: true, pictures: MOST_PICTURES, no_thoughts: false }),
        }
    }

    /// For a model that is known to see nothing.
    pub fn without_pictures(self) -> Server {
        self.learn(|h| h.pictures = 0);
        self
    }

    fn habits(&self) -> Habits {
        *self.habits.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn learn(&self, f: impl FnOnce(&mut Habits)) {
        f(&mut self.habits.lock().unwrap_or_else(|e| e.into_inner()));
    }

    fn hide(&self, text: &str) -> String {
        let text = self.key.as_ref().map_or(text.to_owned(), |k| text.replace(k, "[REDACTED]"));
        crate::safe::redact(start(&text, 300))
    }

    fn body(&self, ask: &Ask, more: &Map<String, Value>) -> Value {
        let h = self.habits();
        let answer = ask.most.unwrap_or(self.answer).min(self.answer);
        let tools: usize = ask.tools.iter().map(|t| context::tokens(&t.to_string())).sum();
        let fitting = context::fit(ask.messages, ask.turn, self.room.saturating_sub(answer + tools + 64));
        let mut body = json!({"model": self.model, "messages": context::wire(&fitting, h.pictures), "temperature": 0.3, "max_tokens": answer, "stream": h.streams});
        if !ask.tools.is_empty() {
            body["tools"] = json!(ask.tools);
            body["tool_choice"] = json!("auto");
        }
        if let Some(schema) = ask.schema.filter(|_| h.schemas) {
            body["response_format"] = json!({"type": "json_schema", "json_schema": {"name": "answer", "strict": true, "schema": schema}});
        }
        if h.no_thoughts {
            body["reasoning_effort"] = json!("none");
            body["chat_template_kwargs"] = json!({"enable_thinking": false});
        }
        for (k, v) in more {
            body[k] = v.clone();
        }
        if self.openai && let Some(b) = body.as_object_mut() {
            b.remove("temperature");
            if let Some(most) = b.remove("max_tokens") {
                b.insert("max_completion_tokens".into(), most);
            }
        }
        body
    }

    async fn answer(&self, ask: &Ask<'_>) -> Result<Reply, Trouble> {
        if self.habits().pictures == 0 && ask.messages.iter().any(|m| m.pictures.iter().any(|p| p.new)) {
            return Err(self.blind());
        }
        let (mut more, mut tries, mut circles) = (Map::new(), 0, false);
        loop {
            tries += 1;
            let known: Vec<&str> = ask.tools.iter().filter_map(|t| t["function"]["name"].as_str()).collect();
            match self.send(ask, &self.body(ask, &more), &known).await? {
                End::Done(reply) => return Ok(reply),
                End::Cut { circles: true, .. } if !circles => {
                    circles = true;
                    more = json!({"temperature": 0.8, "frequency_penalty": 0.4, "repeat_penalty": 1.15}).as_object().cloned().unwrap_or_default();
                }
                End::Cut { circles: true, .. } => return Err(Trouble::Other(format!("{} got stuck and said the same thing again and again, twice. Ask in other words, or press the Model button to choose another model.", self.model))),
                // A small question, such as what a message is about, needs no thoughts. That says nothing about the big ones.
                End::Cut { thinking: true, .. } if ask.most.is_some() && tries == 1 => more = json!({"reasoning_effort": "none", "chat_template_kwargs": {"enable_thinking": false}}).as_object().cloned().unwrap_or_default(),
                End::Cut { thinking: true, .. } if ask.most.is_none() && tries < 3 && !self.habits().no_thoughts => self.learn(|h| h.no_thoughts = true),
                End::Cut { thinking, .. } => return Err(Trouble::Other(format!(
                    "{} used all its room for one answer{} and did not finish. Ask for a smaller part, or press the Model button to choose another model.", self.model, if thinking { ", by thinking," } else { "" }))),
            }
            (ask.show)("");
        }
    }

    fn blind(&self) -> Trouble {
        Trouble::Blind(format!("{} can't look at pictures. Press the Model button to choose or add a model that can.", self.model))
    }

    async fn send(&self, ask: &Ask<'_>, body: &Value, known: &[&str]) -> Result<End, Trouble> {
        let mut body = body.clone();
        let mut wait = 1.0;
        for attempt in 1..=3 {
            let last = attempt == 3;
            let mut request = self.client.post(format!("{}/chat/completions", self.url)).timeout(Duration::from_secs(self.seconds)).json(&body);
            if let Some(key) = &self.key {
                request = request.bearer_auth(key);
            }
            let r = match request.send().await {
                Ok(r) => r,
                Err(e) if e.is_connect() => return Err(Trouble::Down(format!("{} can't be reached. Start it, or press the Model button to choose another.", self.name))),
                Err(e) if e.is_timeout() => return Err(Trouble::Down(format!("{} did not answer within {} seconds.", self.name, self.seconds))),
                Err(_) if !last => {
                    tokio::time::sleep(Duration::from_secs_f64(wait)).await;
                    wait *= 2.0;
                    continue;
                }
                Err(_) => return Err(Trouble::Down(format!("The connection to {} kept dropping.", self.name))),
            };
            let status = r.status().as_u16();
            let retry_after = r.headers().get("retry-after").and_then(|v| v.to_str().ok()).and_then(|v| v.trim().parse::<f64>().ok());
            if status == 200 {
                let streams = r.headers().get("content-type").is_some_and(|c| c.to_str().unwrap_or("").contains("event-stream"));
                match if streams { self.stream(r, ask).await } else { self.whole(r).await } {
                    Ok(answer) => return self.finish(answer, known),
                    Err(Trouble::Down(_)) if !last => { // broken off in the middle
                        (ask.show)("");
                        continue;
                    }
                    Err(e) => return Err(e),
                }
            }
            let text = r.text().await.unwrap_or_default();
            let low = text.to_lowercase();
            if matches!(status, 400 | 422 | 500 | 501) {
                // Servers refuse what they don't know. Then it is left out from now on.
                if body["stream"] == true && low.contains("stream") {
                    self.learn(|h| h.streams = false);
                    body["stream"] = json!(false);
                    continue;
                }
                if body.get("response_format").is_some() && ["response_format", "json_schema", "schema", "grammar"].iter().any(|w| low.contains(w)) {
                    self.learn(|h| h.schemas = false);
                    body.as_object_mut().map(|b| b.remove("response_format"));
                    continue;
                }
                if body.get("reasoning_effort").is_some() && (low.contains("reasoning") || low.contains("chat_template")) {
                    for k in ["reasoning_effort", "chat_template_kwargs"] {
                        body.as_object_mut().map(|b| b.remove(k));
                    }
                    continue;
                }
                if self.habits().pictures > 0 && ask.messages.iter().any(|m| !m.pictures.is_empty()) && ["image", "multimodal", "vision", "content must be a string", "mmproj"].iter().any(|w| low.contains(w)) {
                    self.learn(|h| h.pictures = 0);
                    if ask.messages.iter().any(|m| m.pictures.iter().any(|p| p.new)) {
                        return Err(self.blind());
                    }
                    body = self.body(ask, &Map::new());
                    continue;
                }
            }
            if matches!(status, 429 | 502 | 503 | 529) && !last && retry_after.unwrap_or(0.0) <= PATIENCE && !(status == 429 && self.key.is_some() && retry_after.is_none() && attempt > 1) {
                tokio::time::sleep(Duration::from_secs_f64(retry_after.unwrap_or(wait).max(0.2))).await;
                wait *= 2.0;
                continue;
            }
            return Err(self.trouble(status, &text, &low, retry_after));
        }
        Err(Trouble::Down(format!("{} did not answer.", self.name)))
    }

    fn trouble(&self, status: u16, text: &str, low: &str, retry_after: Option<f64>) -> Trouble {
        let (name, model, why) = (&self.name, &self.model, self.hide(text));
        match status {
            429 => Trouble::Limit(format!("{name} has reached its limit for now. Wait a little, or press the Model button to add another key or model. ({why})"), retry_after),
            413 if low.contains("rate_limit") => Trouble::Limit(format!("{name} has reached its limit for now. ({why})"), retry_after), // what Groq says
            401 | 403 => Trouble::Key(format!("{name} did not accept the key ({status}). Press the Model button to replace it.")),
            402 => Trouble::Key(format!("{name} says there is no credit left. Press the Model button to choose another model.")),
            404 | 410 => Trouble::Gone(format!("{name} does not have {model}. Choose another model.")),
            400 if low.contains("does not support tools") => Trouble::Other(format!("{model} can't use tools, so it can't run Laxmana. Choose another model.")),
            400 | 413 if ["context", "too long", "too many tokens", "maximum"].iter().any(|w| low.contains(w)) =>
                Trouble::Other(format!("Your message is too long for the room that {model} has. Send a shorter one, or the name of a file instead of its text.")),
            500..=599 => Trouble::Down(format!("{name} answered {status}: {why}")),
            _ => Trouble::Other(format!("{name} answered {status}: {why}")),
        }
    }

    async fn whole(&self, r: reqwest::Response) -> Result<Answer, Trouble> {
        let text = r.text().await.map_err(|_| Trouble::Down(format!("The connection to {} kept dropping.", self.name)))?;
        let v: Value = serde_json::from_str(&text).map_err(|_| self.unreadable(&text))?;
        let c = &v["choices"][0];
        let m = c.get("message").ok_or_else(|| self.unreadable(&text))?;
        let mut a = Answer { text: m["content"].as_str().unwrap_or_default().into(), reason: c["finish_reason"].as_str().map(str::to_owned), ..Default::default() };
        a.thought = ["reasoning_content", "reasoning"].iter().any(|k| m[*k].as_str().is_some_and(|t| !t.is_empty()));
        for part in m["tool_calls"].as_array().into_iter().flatten() {
            a.add(part);
        }
        Ok(a)
    }

    fn unreadable(&self, text: &str) -> Trouble {
        Trouble::Other(format!("{} sent an answer that can't be read: {}", self.name, self.hide(text)))
    }

    async fn stream(&self, r: reqwest::Response, ask: &Ask<'_>) -> Result<Answer, Trouble> {
        let (mut a, mut stream, mut waiting, mut done, mut shown) = (Answer::default(), r.bytes_stream(), vec![], false, Instant::now() - SHOW_EVERY);
        let broken = || Trouble::Down(format!("The connection to {} kept dropping.", self.name));
        while !done {
            let Some(part) = stream.next().await else { break };
            waiting.extend_from_slice(&part.map_err(|_| broken())?);
            while let Some(end) = waiting.iter().position(|b| *b == b'\n') {
                let line: Vec<u8> = waiting.drain(..=end).collect();
                let line = String::from_utf8_lossy(&line);
                let Some((kind, data)) = line.trim().split_once(':') else { continue };
                let data = data.trim();
                if data == "[DONE]" {
                    done = true;
                    break;
                }
                if data.is_empty() || !matches!(kind, "data" | "error") {
                    continue;
                }
                let v: Value = serde_json::from_str(data).map_err(|_| self.unreadable(data))?;
                if kind == "error" || !v["error"].is_null() {
                    return Err(Trouble::Other(format!("{} answered: {}", self.name, self.hide(&v.to_string()))));
                }
                let c = &v["choices"][0];
                a.text += c["delta"]["content"].as_str().unwrap_or_default();
                a.thought |= ["reasoning_content", "reasoning"].iter().any(|k| c["delta"][*k].as_str().is_some_and(|t| !t.is_empty()));
                for part in c["delta"]["tool_calls"].as_array().into_iter().flatten() {
                    a.add(part);
                }
                if let Some(r) = c["finish_reason"].as_str() {
                    a.reason = Some(r.into());
                }
            }
            if words::repeats(&a.text) || a.calls.last().is_some_and(|c| words::repeats(&c.1)) || a.calls.len() > 30 {
                a.circles = true;
                return Ok(a);
            }
            if shown.elapsed() >= SHOW_EVERY && ask.schema.is_none() {
                let seen = words::so_far(&a.text);
                if !seen.is_empty() {
                    (ask.show)(&seen);
                    shown = Instant::now();
                }
            }
        }
        if done || a.reason.is_some() { Ok(a) } else { Err(broken()) } // without its end, a call in it may be only half there
    }

    fn finish(&self, a: Answer, known: &[&str]) -> Result<End, Trouble> {
        let cut = a.reason.as_deref() == Some("length");
        let mut reply = words::calls_in(&a.text, known);
        let named: Vec<Call> = a.calls.iter().filter(|c| !c.0.is_empty()).map(|(n, args)| Call { name: n.clone(), args: words::arguments(json!(args)) }).collect();
        if !named.is_empty() {
            reply.calls = named;
        }
        if cut || a.circles {
            reply.calls.pop(); // the last one is not whole. Those before it are good, and after them it can go on
        }
        let mut seen: Vec<Call> = vec![];
        reply.calls.retain(|c| !seen.contains(c) && { seen.push(c.clone()); true });
        if !reply.calls.is_empty() {
            return Ok(End::Done(reply));
        }
        if a.circles {
            return Ok(End::Cut { thinking: false, circles: true });
        }
        if cut {
            if reply.text.is_empty() || !a.calls.is_empty() {
                return Ok(End::Cut { thinking: a.thought || a.text.contains("<think"), circles: false });
            }
            reply.text += "\n\n[cut short: the model reached its length limit]";
        }
        Ok(End::Done(reply))
    }
}

impl Answer {
    /// Puts the parts of a streamed call together. The name comes first, then the arguments bit by bit. Servers differ in the rest: some
    /// leave out the number, give every call the same one, or put a new id on every part.
    fn add(&mut self, part: &Value) {
        let f = &part["function"];
        let (number, id, name) = (part["index"].as_u64(), part["id"].as_str().unwrap_or_default(), f["name"].as_str().unwrap_or_default());
        let old = self.marks.iter().rposition(|m| number.is_none() || m.0 == number);
        let i = match old.filter(|i| name.is_empty() || self.calls[*i].0.is_empty() || (!id.is_empty() && id == self.marks[*i].1)) {
            Some(i) => i,
            None => {
                self.calls.push(Default::default());
                self.marks.push((number, id.to_owned()));
                self.calls.len() - 1
            }
        };
        if let Some(name) = f["name"].as_str().filter(|_| self.calls[i].0.is_empty()) {
            self.calls[i].0 = name.into();
        }
        match &f["arguments"] {
            Value::String(s) => self.calls[i].1 += s,
            Value::Null => {}
            whole => self.calls[i].1 = whole.to_string(),
        }
    }
}

impl Model for Server {
    fn strong(&self) -> bool {
        self.strong
    }
    fn room(&self) -> BoxFuture<'_, Result<usize, Trouble>> {
        async { Ok(self.room.saturating_sub(self.answer)) }.boxed()
    }
    fn ask<'a>(&'a self, ask: Ask<'a>) -> BoxFuture<'a, Result<Reply, Trouble>> {
        async move { self.answer(&ask).await }.boxed()
    }
}
