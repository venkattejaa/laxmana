//! Speech, with a stand-in for the services: only the chosen one hears or reads, and only from the user's own words.

use std::collections::BTreeMap;
use std::sync::{Arc, Mutex};

use axum::Router;
use axum::body::Bytes;
use axum::extract::Request;
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use laxmana::config::Settings;
use laxmana::server::{Laxmana, serve};
use laxmana::voice::{Speech, silence};
use serde_json::{Value, json};

const KEYS: [&str; 2] = ["gsk_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "gsk_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"];

/// Path, key and body of each question, and other answers that are to be given first.
#[derive(Default)]
struct Heard {
    asked: Vec<(String, String, Vec<u8>)>,
    answers: Vec<(u16, String)>,
}

/// Answers like Groq or Speaches would.
async fn stand_in(heard: Arc<Mutex<Heard>>, request: Request) -> Response {
    let (path, key) = (request.uri().path().to_owned(), request.headers().get("authorization").map(|k| k.to_str().unwrap().to_owned()).unwrap_or_default());
    let body = axum::body::to_bytes(request.into_body(), 20_000_000).await.unwrap().to_vec();
    let mut h = heard.lock().unwrap();
    h.asked.push((path.clone(), key, body));
    if !h.answers.is_empty() {
        let (code, text) = h.answers.remove(0);
        return (StatusCode::from_u16(code).unwrap(), text).into_response();
    }
    match path.as_str() {
        "/v1/audio/transcriptions" => json!({"text": " What is  on my list? "}).to_string().into_response(),
        "/v1/audio/speech" => ([("content-type", "text/html")], Bytes::from(silence())).into_response(),
        _ => json!({"data": [{"id": "whisper-small"}, {"id": "kokoro"}]}).to_string().into_response(),
    }
}

struct Place {
    dir: tempfile::TempDir,
    laxmana: Arc<Laxmana>,
    page: String,
    /// The address of the stand-in, without http://.
    app: String,
    heard: Arc<Mutex<Heard>>,
    client: reqwest::Client,
}

async fn open() -> Place {
    unsafe { // both tests that need them set the same values
        std::env::set_var("OWN_A_KEY", KEYS[0]);
        std::env::set_var("OWN_A_KEY_2", KEYS[1]);
    }
    let heard: Arc<Mutex<Heard>> = Arc::default();
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let app = listener.local_addr().unwrap().to_string();
    let h = heard.clone();
    tokio::spawn(async move { axum::serve(listener, Router::new().fallback(move |r: Request| stand_in(h.clone(), r))).await });
    let dir = tempfile::tempdir().unwrap();
    let mut settings = Settings::load(&dir.path().join("data")).unwrap();
    settings.services = BTreeMap::from([("own-a".into(), format!("http://{app}/v1"))]);
    settings.keys = BTreeMap::from([("own-a".into(), vec!["OWN_A_KEY_2".into()])]);
    let laxmana = Laxmana::with(settings, env!("CARGO_BIN_EXE_fake-llama").into()).unwrap();
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let page = format!("http://{}", listener.local_addr().unwrap());
    tokio::spawn(serve(laxmana.clone(), listener, std::future::pending()));
    Place { dir, laxmana, page, app, heard, client: reqwest::Client::builder().no_proxy().build().unwrap() }
}

impl Place {
    async fn raw(&self, token: &str, method: &str, path: &str, body: impl Into<reqwest::Body>) -> reqwest::Response {
        self.client.request(method.parse().unwrap(), format!("{}{path}", self.page)).bearer_auth(token).body(body).send().await.unwrap()
    }

    async fn ask(&self, method: &str, path: &str, body: Value) -> (u16, Value) {
        let r = self.raw(&self.laxmana.token, method, path, if body.is_null() { String::new() } else { body.to_string() }).await;
        (r.status().as_u16(), r.json().await.unwrap())
    }

    async fn listen(&self) -> (u16, Value) {
        let r = self.raw(&self.laxmana.token, "POST", "/api/listen", silence()).await;
        (r.status().as_u16(), r.json().await.unwrap())
    }

    fn asked(&self) -> Vec<(String, String, Vec<u8>)> {
        std::mem::take(&mut self.heard.lock().unwrap().asked)
    }

    fn local(&self) -> Value {
        json!({"provider": "local", "model": "whisper-small", "url": self.app})
    }
}

fn has(body: &[u8], what: &[u8]) -> bool {
    body.windows(what.len()).any(|w| w == what)
}

#[tokio::test]
async fn nothing_is_chosen_at_first() {
    let p = open().await;
    assert_eq!(p.ask("GET", "/api/status", Value::Null).await.1["voice"], json!({"listen": "", "speak": "", "piece": 500}));
    let (code, why) = p.listen().await;
    assert!(code == 409 && why["detail"].as_str().unwrap().contains("Choose first"));
    assert_eq!(p.ask("POST", "/api/speak", json!({"text": "hi"})).await.0, 409);
    assert!(p.asked().is_empty());
}

#[tokio::test]
async fn an_app_on_this_computer() {
    let p = open().await;
    assert_eq!(p.ask("GET", &format!("/api/voice/models?address={}", p.app), Value::Null).await.1, json!(["kokoro", "whisper-small"]));
    assert_eq!(p.ask("GET", "/api/voice/models?address=evil.example.com", Value::Null).await.1, json!([]));
    let mut choice = p.local();
    choice["language"] = json!("te");
    assert_eq!(p.ask("POST", "/api/voice/listen", choice).await, (200, json!({"listen": "This computer", "speak": "", "piece": 500})));
    p.asked();
    assert_eq!(p.listen().await, (200, json!({"text": "What is on my list?"})));
    let (path, key, body) = p.asked().remove(0);
    assert_eq!((path.as_str(), key.as_str()), ("/v1/audio/transcriptions", ""));
    assert!(has(&body, b"whisper-small") && has(&body, b"name=\"language\"\r\n\r\nte") && has(&body, &silence()));

    assert_eq!(p.ask("POST", "/api/voice/speak", json!({"provider": "local", "model": "kokoro", "voice": "af_heart", "url": p.app})).await.1["speak"], "This computer");
    let r = p.raw(&p.laxmana.token, "POST", "/api/speak", json!({"text": "Good morning"}).to_string()).await;
    assert_eq!(r.headers()["content-type"], "audio/wav", "the type comes from the sound itself");
    assert_eq!(r.bytes().await.unwrap(), silence());
    assert!(has(&p.asked().pop().unwrap().2, b"Good morning"));
    let saved = Settings::load(&p.dir.path().join("data")).unwrap();
    assert_eq!((saved.listen.language.as_str(), saved.listen.url, saved.speak.voice.as_str()), ("te", format!("http://{}/v1", p.app), "af_heart"));
}

#[tokio::test]
async fn a_service_with_two_keys() {
    let p = open().await;
    let choice = json!({"provider": "own-a", "model": "whisper-large"});
    assert_eq!(p.ask("POST", "/api/voice/listen", choice).await.1["listen"], "127.0.0.1");
    p.asked();
    p.heard.lock().unwrap().answers = vec![(429, "limit".into())];
    assert_eq!(p.listen().await.0, 200);
    assert_eq!(p.asked().iter().map(|a| a.1.clone()).collect::<Vec<_>>(), KEYS.map(|k| format!("Bearer {k}")));
    let shown = p.ask("GET", "/api/voice", Value::Null).await.1;
    assert!(KEYS.iter().all(|k| !shown.to_string().contains(k)));
    assert_eq!(shown["listen"], json!({"provider": "own-a", "model": "whisper-large"}));
    let list: Vec<(&str, bool)> = shown["services"].as_array().unwrap().iter().map(|s| (s["id"].as_str().unwrap(), s["key_saved"].as_bool().unwrap())).collect();
    assert_eq!(list, [("groq", false), ("openai", false), ("own-a", true)]);
}

#[tokio::test]
async fn a_choice_that_does_not_work_is_not_kept() {
    let p = open().await;
    for (code, said, words) in [(429, "slow down", "reached its limit"), (401, KEYS[0], "did not accept the key"), (404, "no model", "no such model"), (500, "oops", "answered 500"), (200, "<html>", "not a text")] {
        p.heard.lock().unwrap().answers = vec![(code, said.into()), (code, said.into())];
        let (status, why) = p.ask("POST", "/api/voice/listen", json!({"provider": "own-a", "model": "m"})).await;
        assert!(status == 409 && why["detail"].as_str().unwrap().contains(words) && !why.to_string().contains(KEYS[0]), "{why}");
        p.heard.lock().unwrap().answers.clear();
    }
    p.heard.lock().unwrap().answers = vec![(200, "<script>".into())];
    let (status, why) = p.ask("POST", "/api/voice/speak", json!({"provider": "own-a", "model": "m", "voice": "v"})).await;
    assert!(status == 409 && why["detail"].as_str().unwrap().contains("not a sound"), "{why}");
    let nobody = std::net::TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap().to_string();
    let (status, why) = p.ask("POST", "/api/voice/listen", json!({"provider": "local", "model": "m", "url": nobody})).await;
    assert!(status == 409 && why["detail"].as_str().unwrap().contains("Start the speech app first"), "{why}");
    let s = p.laxmana.assistant.gate.world.settings();
    assert_eq!((s.listen, s.speak), (Speech::default(), Speech::default()));
}

#[tokio::test]
async fn bad_choices_and_recordings() {
    let p = open().await;
    let mut language = p.local();
    language["language"] = json!("en; x");
    for body in [json!({"provider": "nowhere", "model": "m"}), json!({"provider": "own-a", "model": " "}), json!({"provider": "local", "model": "m", "url": "192.168.1.5:8000"}), language, json!({"provider": "own-a", "model": "a<b"})] {
        assert_eq!(p.ask("POST", "/api/voice/listen", body.clone()).await.0, 422, "{body}");
    }
    let (code, why) = p.ask("POST", "/api/voice/listen", json!({"provider": "openai", "model": "whisper-1"})).await;
    assert!(code == 409 && why["detail"].as_str().unwrap().contains("No OpenAI key"), "{why}");
    assert_eq!(p.raw(&p.laxmana.token, "POST", "/api/listen", "hello").await.status(), 422);
    assert_eq!(p.raw(&p.laxmana.token, "POST", "/api/listen", vec![b'R'; 10_000_001]).await.status(), 413);
    assert_eq!(p.ask("POST", "/api/speak", json!({"text": "a".repeat(1001)})).await.0, 422);
    assert!(p.asked().is_empty());
}

#[tokio::test]
async fn off_again_and_a_phone_that_can_talk_but_not_choose() {
    let p = open().await;
    assert_eq!(p.ask("POST", "/api/voice/listen", p.local()).await.0, 200);
    let phone = p.laxmana.assistant.store.add_device("Pixel").unwrap();
    assert_eq!(p.raw(&phone, "POST", "/api/listen", silence()).await.status(), 200);
    for (method, path) in [("GET", "/api/voice"), ("GET", "/api/voice/models"), ("POST", "/api/voice/listen"), ("POST", "/api/voice/speak")] {
        assert_eq!(p.raw(&phone, method, path, p.local().to_string()).await.status(), 403, "{path}");
    }
    assert_eq!(p.ask("POST", "/api/voice/listen", json!({"provider": ""})).await.1["listen"], "");
    p.laxmana.assistant.gate.world.settings.write().unwrap().speak = Speech { provider: "own-gone".into(), model: "m".into(), ..Default::default() };
    assert_eq!(p.ask("GET", "/api/status", Value::Null).await.1["voice"]["speak"], "", "its service was removed");
}
