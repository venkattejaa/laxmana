//! The server as the page and the phone see it. contract.json has the shapes of the answers of the Python version, which both were made for.

use std::sync::{Arc, Mutex};
use std::time::Duration;

use futures_util::StreamExt;
use laxmana::config::Settings;
use laxmana::server::{Laxmana, serve};
use reqwest::{Client, Method, Response};
use serde_json::{Value, json};

const DOT: &[u8] = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR\0\0\0\x01\0\0\0\x01\x08\x02\0\0\0\x90wS\xde";

struct Site {
    _dir: tempfile::TempDir,
    laxmana: Arc<Laxmana>,
    url: String,
    client: Client,
    events: Arc<Mutex<Vec<Value>>>,
    _end: tokio::sync::oneshot::Sender<()>,
}

impl Site {
    async fn open() -> Site {
        let dir = tempfile::tempdir().unwrap();
        let base = dunce::canonicalize(dir.path()).unwrap();
        std::fs::create_dir_all(base.join("Documents")).unwrap();
        std::fs::create_dir_all(base.join("data")).unwrap();
        let laxmana = Laxmana::open(Settings { roots: vec![base.join("Documents")], data_dir: base.join("data"), approval_seconds: 10, ..Default::default() }).unwrap();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let url = format!("http://{}", listener.local_addr().unwrap());
        let (_end, ends) = tokio::sync::oneshot::channel();
        tokio::spawn(serve(laxmana.clone(), listener, async { let _ = ends.await; }));
        let site = Site { _dir: dir, laxmana, url, client: Client::builder().no_proxy().timeout(Duration::from_secs(20)).build().unwrap(), events: Arc::default(), _end };
        site.listen(&site.laxmana.token, site.events.clone()).await;
        site
    }

    /// Returns when the connection is there. The task ends when the server closes it.
    async fn listen(&self, token: &str, to: Arc<Mutex<Vec<Value>>>) -> tokio::task::JoinHandle<()> {
        let r = self.client.get(format!("{}/api/events?drafts=1", self.url)).bearer_auth(token).send().await.unwrap();
        assert_eq!((r.status().as_u16(), r.headers()["content-type"].to_str().unwrap()), (200, "text/event-stream; charset=utf-8"));
        let (mut stream, mut text) = (r.bytes_stream(), String::new());
        let first = stream.next().await.unwrap().unwrap();
        assert_eq!(first, "event: ready\ndata: {}\n\n");
        tokio::spawn(async move {
            while let Some(Ok(part)) = stream.next().await {
                text += std::str::from_utf8(&part).unwrap();
                while let Some(end) = text.find("\n\n") {
                    let block: String = text.drain(..end + 2).collect();
                    if let Some(e) = block.trim().strip_prefix("data: ") {
                        to.lock().unwrap().push(serde_json::from_str(e).unwrap());
                    }
                }
            }
        })
    }

    async fn event(&self, kind: &str) -> Value {
        for _ in 0..500 {
            if let Some(e) = self.events.lock().unwrap().iter().find(|e| e["type"] == kind) {
                return e.clone();
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        panic!("no {kind}: {:?}", self.events.lock().unwrap());
    }

    async fn raw(&self, token: &str, method: &str, path: &str, body: impl Into<reqwest::Body>) -> Response {
        let r = self.client.request(Method::from_bytes(method.as_bytes()).unwrap(), format!("{}{path}", self.url)).body(body);
        if token.is_empty() { r } else { r.bearer_auth(token) }.send().await.unwrap()
    }

    /// As the owner, with JSON.
    async fn ask(&self, method: &str, path: &str, body: Value) -> (u16, Value) {
        let r = self.raw(&self.laxmana.token, method, path, if body.is_null() { String::new() } else { body.to_string() }).await;
        (r.status().as_u16(), r.json().await.unwrap_or_default())
    }
}

/// Everything the Python version answers has to be there, as the same kind of value. More is fine.
fn same_shape(at: &str, want: &Value, got: &Value) {
    let fits = match want.as_str() {
        Some("str") => got.is_string(),
        Some("num") => got.is_number(),
        Some("bool") => got.is_boolean(),
        Some(_) => true, // null: anything can be here
        None => match (want, got) {
            (Value::Object(w), Value::Object(g)) => {
                if at.ends_with(".args") { // what stands on the card of a question depends on the tool
                    assert!(!g.is_empty() && g.values().all(Value::is_string), "{at}: {got}");
                    return;
                }
                w.iter().for_each(|(k, v)| same_shape(&format!("{at}.{k}"), v, g.get(k).unwrap_or_else(|| panic!("{at}.{k} is missing in {got}"))));
                true
            }
            (Value::Array(w), Value::Array(g)) => {
                if let (Some(w), Some(g)) = (w.first(), g.first()) {
                    same_shape(&format!("{at}[0]"), w, g);
                }
                true
            }
            _ => false,
        },
    };
    assert!(fits, "{at}: should be {want}, is {got}");
}

#[tokio::test]
async fn the_page_gets_the_answers_it_was_made_for() {
    let contract: Value = serde_json::from_str(include_str!("contract.json")).unwrap();
    let site = Site::open().await;
    let owner = site.laxmana.token.clone();
    let mut left: Vec<String> = contract["answers"].as_object().unwrap().keys().cloned().collect();
    macro_rules! same {
        ($name:expr, $token:expr, $method:expr, $path:expr, $body:expr) => {{
            let name: String = $name.into();
            let r = site.raw($token, $method, $path, $body).await;
            let want = &contract["answers"][&name];
            assert!(want.is_object(), "{name} is not in the contract");
            assert_eq!(json!(r.status().as_u16()), want["status"], "{name}");
            let kind = r.headers().get("content-type").map_or(String::new(), |k| k.to_str().unwrap().to_owned());
            let data = r.bytes().await.unwrap();
            let got: Value = serde_json::from_slice(&data).unwrap_or(Value::Null);
            if r#"{"detail""# == String::from_utf8_lossy(&data).chars().take(9).collect::<String>() {
                assert!(got["detail"].is_string(), "{name}: the page can only show a text");
            } else if let Some(k) = want["shape"].as_str() {
                assert_eq!(kind, k, "{name}");
            } else {
                same_shape(&name, &want["shape"], &got);
            }
            left.retain(|n| *n != name);
            got
        }};
    }
    for path in ["/", "/app.js", "/theme.js", "/app.css", "/figtree.ttf"] {
        same!(format!("GET {path}"), "", "GET", path, "");
    }
    let page = site.raw("", "GET", "/", "").await;
    for (name, value) in contract["headers"].as_object().unwrap() {
        assert_eq!(page.headers()[name.as_str()], value.as_str().unwrap());
    }
    same!("no token", "", "GET", "/api/status", "");
    same!("wrong token", "x", "GET", "/api/status", "");
    let r = site.client.get(format!("{}/api/status", site.url)).bearer_auth(&owner).header("Host", "evil.example").send().await.unwrap();
    assert_eq!(json!(r.status().as_u16()), contract["answers"]["wrong host"]["status"]);
    same!("unknown address", &owner, "GET", "/api/none", "");
    same!("wrong method", &owner, "GET", "/api/chat", "");
    same!("not json", &owner, "POST", "/api/chat", "{");
    same!("nothing written", &owner, "POST", "/api/chat", r#"{"session_id": "main", "text": ""}"#);
    same!("bad chat name", &owner, "POST", "/api/chat", r#"{"session_id": "../x", "text": "hi"}"#);
    same!("too much", &owner, "POST", "/api/chat", "x".repeat(1_100_000));

    same!("POST /api/chat", &owner, "POST", "/api/chat", r#"{"session_id": "main", "text": "write notes.txt: hello"}"#);
    let card = site.event("approval").await["approval"].clone();
    same!("GET /api/approvals", &owner, "GET", "/api/approvals", "");
    let (id, yes) = (format!("/api/approvals/{}", card["id"].as_str().unwrap()), json!({"digest": card["digest"], "approve": true}).to_string());
    same!("wrong digest", &owner, "POST", &id, r#"{"digest": "x", "approve": true}"#);
    same!("POST /api/approvals", &owner, "POST", &id, yes.clone());
    site.event("idle").await;
    same!("answered already", &owner, "POST", &id, yes);
    let seen: Vec<Value> = site.events.lock().unwrap().iter().filter(|e| e["type"] != "draft").cloned().collect();
    let want: Vec<&Value> = contract["events"].as_array().unwrap().iter().skip(1).collect(); // the first is about the model inside
    assert_eq!(seen.iter().map(|e| e["type"].as_str().unwrap()).collect::<Vec<_>>(), ["message", "approval", "approval_closed", "tool", "tool", "message", "idle"]);
    for (w, g) in want.iter().zip(&seen) {
        same_shape(g["type"].as_str().unwrap(), w, g);
    }

    for path in ["status", "sessions", "memory", "reminders", "audit", "files", "devices", "instructions", "now", "phone", "builtin", "services", "voice", "sessions/main/messages"] {
        let got = same!(format!("GET /api/{path}"), &owner, "GET", &format!("/api/{path}"), "");
        assert!(!matches!(path, "sessions" | "audit" | "services" | "sessions/main/messages") || got.as_array().is_some_and(|a| !a.is_empty()), "{path}");
    }
    same!("POST /api/sessions/main/stop", &owner, "POST", "/api/sessions/main/stop", "");
    let id = same!("POST /api/media", &owner, "POST", "/api/media?session_id=main&label=Dot", DOT)["id"].as_str().unwrap().to_owned();
    same!("GET /api/media", &owner, "GET", &format!("/api/media/{id}"), "");
    same!("no picture", &owner, "POST", "/api/media?session_id=main&label=Dot", "hello");
    same!("unknown picture", &owner, "GET", "/api/media/none", "");
    same!("POST /api/chat with a picture", &owner, "POST", "/api/chat", json!({"session_id": "pic", "text": "", "media": [id]}).to_string());
    assert_eq!(same!("POST /api/instructions", &owner, "POST", "/api/instructions", r#"{"text": " short "}"#)["text"], "short");
    same!("DELETE /api/memory", &owner, "DELETE", "/api/memory/1", "");
    same!("DELETE /api/reminders", &owner, "DELETE", "/api/reminders/1", "");
    same!("bad number", &owner, "DELETE", "/api/reminders/x", "");
    same!("DELETE /api/sessions/main", &owner, "DELETE", "/api/sessions/main", "");
    same!("wrong code", "", "POST", "/api/pair", r#"{"code": "x", "name": "Phone"}"#);
    same!("pairing while off", &owner, "POST", "/api/pair/start", "");
    same!("model without a name", &owner, "POST", "/api/model", r#"{"provider": "nvidia"}"#);
    same!("POST /api/model", &owner, "POST", "/api/model", r#"{"provider": "fake"}"#);
    left.retain(|n| !matches!(n.as_str(), "wrong host" | "GET /api/update")); // the first was checked above, the second is not built yet
    assert!(left.is_empty(), "not compared: {left:?}");
}

#[tokio::test]
async fn a_phone_can_chat_but_not_change_settings() {
    let site = Site::open().await;
    let phone = site.laxmana.assistant.store.add_device("Phone").unwrap();
    for (method, path) in [("DELETE", "/api/sessions/main"), ("GET", "/api/now"), ("GET", "/api/files"), ("POST", "/api/files/restore"), ("GET", "/api/instructions"), ("POST", "/api/instructions"),
                           ("POST", "/api/model"), ("GET", "/api/services"), ("GET", "/api/builtin"), ("GET", "/api/voice"), ("GET", "/api/update"), ("GET", "/api/phone"), ("GET", "/api/devices"),
                           ("DELETE", "/api/devices/1"), ("POST", "/api/pair/start")] {
        let r = site.raw(&phone, method, path, "{}").await;
        assert_eq!(r.status().as_u16(), 403, "{method} {path}");
        assert!(site.raw("", method, path, "{}").await.status().as_u16() == 401, "{method} {path} without a token");
    }
    for path in ["status", "sessions", "sessions/main/messages", "approvals", "memory", "reminders", "audit"] {
        assert_eq!(site.raw(&phone, "GET", &format!("/api/{path}"), "").await.status().as_u16(), 200, "{path}");
    }

    // It may answer a question, and the record says who did.
    site.raw(&phone, "POST", "/api/chat", r#"{"session_id": "main", "text": "write a.txt: hi"}"#).await;
    let card = site.event("approval").await["approval"].clone();
    let r = site.raw(&phone, "POST", &format!("/api/approvals/{}", card["id"].as_str().unwrap()), json!({"digest": card["digest"], "approve": false}).to_string()).await;
    assert_eq!(r.status().as_u16(), 200);
    site.event("idle").await;
    assert_eq!(site.ask("GET", "/api/audit", Value::Null).await.1[0]["who"], "phone: Phone");

    // When it is removed, it loses the connection that is open too.
    let live = site.listen(&phone, Arc::default()).await;
    assert_eq!(site.ask("DELETE", "/api/devices/1", Value::Null).await.0, 200);
    site.ask("POST", "/api/chat", json!({"session_id": "main", "text": "hello"})).await;
    tokio::time::timeout(Duration::from_secs(5), live).await.expect("the connection is still open").unwrap();
    assert_eq!(site.raw(&phone, "GET", "/api/status", "").await.status().as_u16(), 401);
}

#[tokio::test]
async fn a_restored_file_is_asked_about_first() {
    let site = Site::open().await;
    let file = site.laxmana.assistant.gate.world.settings().roots[0].join("a.txt");
    std::fs::write(&file, "old").unwrap();
    let yes = async |site: &Site| {
        let card = site.event("approval").await["approval"].clone();
        site.events.lock().unwrap().clear();
        assert_eq!(site.ask("POST", &format!("/api/approvals/{}", card["id"].as_str().unwrap()), json!({"digest": card["digest"], "approve": true})).await.0, 200);
    };
    site.ask("POST", "/api/chat", json!({"session_id": "main", "text": "write a.txt: new"})).await;
    yes(&site).await;
    site.event("idle").await;
    assert_eq!(std::fs::read_to_string(&file).unwrap(), "new");
    let (_, files) = site.ask("GET", "/api/files", Value::Null).await;
    assert!(files[0]["path"].as_str().unwrap().ends_with("a.txt") && files[0]["why"].is_string() && files[0]["at"].is_string());
    let (status, _) = site.ask("POST", "/api/files/restore", json!({"session_id": "main", "path": files[0]["path"]})).await;
    assert_eq!(status, 202);
    yes(&site).await;
    assert_eq!(site.event("notice").await["detail"], "File restored.");
    assert_eq!(std::fs::read_to_string(&file).unwrap(), "old");
}

#[tokio::test]
async fn a_message_during_an_answer_is_added_to_it() {
    let site = Site::open().await;
    let (_, first) = site.ask("POST", "/api/chat", json!({"session_id": "main", "text": "write a.txt: hi"})).await;
    site.event("approval").await;
    assert_eq!(site.ask("DELETE", "/api/sessions/main", Value::Null).await.0, 409, "it is being answered");
    let (_, second) = site.ask("POST", "/api/chat", json!({"session_id": "main", "text": "no, wait"})).await;
    assert_eq!((first, second), (json!({"started": true}), json!({"started": false, "added": true})));
    site.event("idle").await;
    assert!(!site.laxmana.assistant.gate.world.settings().roots[0].join("a.txt").exists());
}

#[tokio::test]
async fn it_stops_while_a_page_is_open() {
    let mut site = Site::open().await;
    let live = site.listen(&site.laxmana.token, Arc::default()).await;
    let (other, _) = tokio::sync::oneshot::channel();
    drop(std::mem::replace(&mut site._end, other));
    tokio::time::timeout(Duration::from_secs(2), live).await.expect("the connection is still open").unwrap();
    tokio::time::sleep(Duration::from_millis(100)).await;
    assert!(site.client.get(&site.url).send().await.is_err());
}
