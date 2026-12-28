//! The client against a model server that behaves as real ones did: refused fields, limits, broken streams, endless repetition.

use std::collections::VecDeque;
use std::sync::{Arc, Mutex};

use laxmana::model::http::Server;
use laxmana::model::{Ask, Message, Model, Picture, Trouble};
use serde_json::{Value, json};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

/// One prepared answer: status, extra header lines, body. A stream is marked by its content type.
type Answer = (u16, &'static str, String);

struct Fake {
    url: String,
    asked: Arc<Mutex<Vec<Value>>>,
}

async fn fake(answers: Vec<Answer>) -> Fake {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}/v1", listener.local_addr().unwrap());
    let asked: Arc<Mutex<Vec<Value>>> = Arc::default();
    let (seen, mut answers) = (asked.clone(), VecDeque::from(answers));
    tokio::spawn(async move {
        while let Ok((mut socket, _)) = listener.accept().await {
            let (mut raw, mut part) = (vec![], vec![0u8; 65536]);
            loop {
                let n = socket.read(&mut part).await.unwrap_or(0);
                raw.extend_from_slice(&part[..n]);
                let text = String::from_utf8_lossy(&raw).into_owned();
                if let Some((head, body)) = text.split_once("\r\n\r\n") {
                    let long: usize = head.lines().find_map(|l| l.to_lowercase().strip_prefix("content-length:").map(|v| v.trim().parse().unwrap())).unwrap_or(0);
                    if body.len() >= long {
                        seen.lock().unwrap().push(serde_json::from_str(body).unwrap_or(Value::Null));
                        break;
                    }
                }
                if n == 0 {
                    break;
                }
            }
            let (status, head, body) = answers.pop_front().unwrap_or((500, "", "nothing prepared".into()));
            let _ = socket.write_all(format!("HTTP/1.1 {status} X\r\nConnection: close\r\n{head}Content-Length: {}\r\n\r\n{body}", body.len()).as_bytes()).await;
            let _ = socket.shutdown().await;
        }
    });
    Fake { url, asked }
}

const STREAM: &str = "Content-Type: text/event-stream\r\n";

fn whole(text: &str) -> Answer {
    (200, "Content-Type: application/json\r\n", json!({"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}).to_string())
}

fn stream(parts: &[Value], reason: Option<&str>) -> Answer {
    let mut body = String::new();
    for p in parts {
        body += &format!("data: {}\n\n", json!({"choices": [{"delta": p}]}));
    }
    if let Some(r) = reason {
        body += &format!("data: {}\n\ndata: [DONE]\n\n", json!({"choices": [{"delta": {}, "finish_reason": r}]}));
    }
    (200, STREAM, body)
}

fn server(f: &Fake) -> Server {
    Server::new("Test", &f.url, Some("sk-secret-key-123".into()), "m")
}

fn tools() -> Vec<Value> {
    vec![json!({"type": "function", "function": {"name": "read_file", "parameters": {}}})]
}

#[tokio::test]
async fn a_stream_with_text_and_a_call_in_pieces() {
    let f = fake(vec![stream(&[
        json!({"content": "Let me "}), json!({"content": "look."}),
        json!({"tool_calls": [{"index": 0, "id": "x", "function": {"name": "read_file", "arguments": "{\"path\": "}}]}),
        json!({"tool_calls": [{"index": 0, "function": {"arguments": "\"a.txt\"}"}}]}),
    ], Some("tool_calls"))]).await;
    let (m, t) = ([Message::system("s"), Message::user("read a.txt")], tools());
    let r = server(&f).ask(Ask { tools: &t, ..Ask::of(&m) }).await.unwrap();
    assert_eq!((r.text.as_str(), r.calls.len(), &r.calls[0].args), ("Let me look.", 1, &json!({"path": "a.txt"})));
    let asked = f.asked.lock().unwrap();
    assert_eq!((asked[0]["stream"].as_bool(), asked[0]["tool_choice"].as_str(), asked[0]["temperature"].as_f64()), (Some(true), Some("auto"), Some(0.3)));
}

#[tokio::test]
async fn what_a_server_refuses_is_left_out_from_then_on() {
    let f = fake(vec![(400, "", "streaming is not supported with tools".into()), (400, "", "unknown field response_format".into()), whole("{\"a\": 1}"), whole("again")]).await;
    let (s, m, schema) = (server(&f), [Message::user("x")], json!({"type": "object"}));
    assert_eq!(s.ask(Ask { schema: Some(&schema), ..Ask::of(&m) }).await.unwrap().text, "{\"a\": 1}");
    assert_eq!(s.ask(Ask { schema: Some(&schema), ..Ask::of(&m) }).await.unwrap().text, "again");
    let asked = f.asked.lock().unwrap();
    assert!(asked[3]["stream"] == false && asked[3].get("response_format").is_none(), "{}", asked[3]);
}

#[tokio::test]
async fn limits_keys_and_unknown_models_are_told_apart() {
    let m = [Message::user("x")];
    let f = fake(vec![(429, "Retry-After: 0\r\n", "slow down".into()), whole("fine")]).await;
    assert_eq!(server(&f).ask(Ask::of(&m)).await.unwrap().text, "fine");
    let f = fake(vec![(429, "Retry-After: 600\r\n", "limit for sk-secret-key-123".into())]).await;
    match server(&f).ask(Ask::of(&m)).await.unwrap_err() {
        Trouble::Limit(why, wait) => assert!(wait == Some(600.0) && !why.contains("sk-secret"), "{why}"),
        other => panic!("{other:?}"),
    }
    let f = fake(vec![(401, "", "no".into())]).await;
    assert!(matches!(server(&f).ask(Ask::of(&m)).await, Err(Trouble::Key(_))));
    let f = fake(vec![(404, "", "no".into())]).await;
    assert!(matches!(server(&f).ask(Ask::of(&m)).await, Err(Trouble::Gone(_))));
    let nobody = Server::new("Test", "http://127.0.0.1:9/v1", None, "m");
    assert!(matches!(nobody.ask(Ask::of(&m)).await, Err(Trouble::Down(_))));
}

#[tokio::test]
async fn a_broken_stream_is_asked_again() {
    let f = fake(vec![stream(&[json!({"content": "half an ans"})], None), stream(&[json!({"content": "a whole answer"})], Some("stop"))]).await;
    let m = [Message::user("x")];
    assert_eq!(server(&f).ask(Ask::of(&m)).await.unwrap().text, "a whole answer");
}

#[tokio::test]
async fn going_round_in_circles_is_stopped() {
    let round = || stream(&(0..60).map(|_| json!({"content": "I will search for that now. "})).collect::<Vec<_>>(), Some("length"));
    let m = [Message::user("x")];
    let f = fake(vec![round(), stream(&[json!({"content": "Here it is."})], Some("stop"))]).await;
    assert_eq!(server(&f).ask(Ask::of(&m)).await.unwrap().text, "Here it is.");
    assert_eq!(f.asked.lock().unwrap()[1]["temperature"], 0.8);
    let f = fake(vec![round(), round()]).await;
    assert!(server(&f).ask(Ask::of(&m)).await.unwrap_err().to_string().contains("same thing again"));
}

#[tokio::test]
async fn thinking_without_an_end_is_turned_off() {
    let f = fake(vec![stream(&[json!({"reasoning_content": "hmm"})], Some("length")), stream(&[json!({"content": "4"})], Some("stop"))]).await;
    let m = [Message::user("2+2")];
    assert_eq!(server(&f).ask(Ask::of(&m)).await.unwrap().text, "4");
    assert_eq!(f.asked.lock().unwrap()[1]["reasoning_effort"], "none");
}

#[tokio::test]
async fn a_new_picture_needs_a_model_that_sees() {
    let picture = |new| Picture { label: "a.png".into(), mime: "image/png".into(), tokens: 10, data: vec![1].into(), new };
    let f = fake(vec![(400, "", "this model does not support image input".into()), whole("only words")]).await;
    let s = server(&f);
    let old = [Message { pictures: vec![picture(false)], ..Message::user("before") }, Message::assistant("ok"), Message::user("now")];
    assert_eq!(s.ask(Ask::of(&old)).await.unwrap().text, "only words");
    let new = [Message { pictures: vec![picture(true)], ..Message::user("look") }];
    assert!(matches!(s.ask(Ask::of(&new)).await, Err(Trouble::Blind(_))));
}

#[tokio::test]
async fn drafts_come_while_it_writes() {
    let f = fake(vec![stream(&[json!({"content": "One "}), json!({"content": "two"})], Some("stop"))]).await;
    let (m, seen) = ([Message::user("x")], Mutex::new(vec![]));
    let show = |t: &str| seen.lock().unwrap().push(t.to_owned());
    server(&f).ask(Ask { show: &show, ..Ask::of(&m) }).await.unwrap();
    assert!(seen.lock().unwrap().iter().all(|t| "One two".starts_with(t.as_str())), "{seen:?}");
}

#[tokio::test]
async fn servers_number_their_calls_in_odd_ways() {
    let part = |more: Value, name: &str, args: &str| {
        let mut p = json!({"function": {"name": name, "arguments": args}});
        p.as_object_mut().unwrap().extend(more.as_object().unwrap().clone());
        json!({"tool_calls": [p]})
    };
    let (m, t) = ([Message::user("read both")], tools());
    for marks in [[json!({"index": 0, "id": "a"}), json!({"index": 0, "id": "b"})], [json!({}), json!({})], [json!({"index": 0}), json!({"index": 1})]] {
        let f = fake(vec![stream(&[part(marks[0].clone(), "read_file", "{\"path\":"), part(marks[0].clone(), "", "\"a\"}"), part(marks[1].clone(), "read_file", "{\"path\":"), part(marks[1].clone(), "", "\"b\"}")], Some("tool_calls"))]).await;
        let r = server(&f).ask(Ask { tools: &t, ..Ask::of(&m) }).await.unwrap();
        assert_eq!(r.calls.iter().map(|c| c.args["path"].as_str().unwrap()).collect::<Vec<_>>(), ["a", "b"], "{marks:?}");
    }
}

#[tokio::test]
async fn openai_has_its_own_names() {
    let f = fake(vec![whole("hi")]).await;
    let mut s = server(&f);
    s.openai = true;
    s.ask(Ask::of(&[Message::user("x")])).await.unwrap();
    let asked = f.asked.lock().unwrap();
    assert!(asked[0]["max_completion_tokens"] == 8192 && asked[0].get("max_tokens").is_none() && asked[0].get("temperature").is_none(), "{}", asked[0]);
}