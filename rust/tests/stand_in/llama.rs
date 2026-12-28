//! Stands in for llama.cpp's server. The name of the model says what goes wrong.

use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpListener;
use std::time::{Duration, Instant};

use serde_json::{Value, json};

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args == ["--list-devices"] {
        println!("Available devices:\n  Vulkan0: NVIDIA GeForce RTX 5050 Laptop GPU (8151 MiB, 7000 MiB free)\n  Vulkan1: Intel(R) UHD Graphics (15000 MiB, 1 MiB free)");
        return;
    }
    let after = |name: &str| args.iter().position(|a| a == name).and_then(|i| args.get(i + 1)).cloned().unwrap_or_default();
    let (model, port, key) = (after("--model"), after("--port"), std::env::var("LLAMA_API_KEY").unwrap_or_default());
    let names: Vec<String> = std::env::vars().map(|v| v.0).collect();
    std::fs::write(format!("{model}.seen"), json!({"args": args, "names": names, "pid": std::process::id()}).to_string()).unwrap();
    if model.contains("memory") {
        println!("ggml_vulkan: Device memory allocation of size 5 failed.\nerror: failed to allocate buffer");
        std::process::exit(1);
    }
    if model.contains("toonew") {
        println!("error loading model: unknown model architecture: 'x'");
        std::process::exit(1);
    }
    let (started, listener) = (Instant::now(), TcpListener::bind(format!("127.0.0.1:{port}")).unwrap());
    if !model.contains("stranger") {
        println!("0.01 I srv  server_on_li: listening on http://127.0.0.1:{port}");
    }
    for stream in listener.incoming() {
        let mut stream = stream.unwrap();
        let mut from = BufReader::new(stream.try_clone().unwrap());
        let (mut head, mut size) = (String::new(), 0);
        while from.read_line(&mut head).unwrap_or(0) > 2 {
            let last = head.lines().last().unwrap_or_default().to_lowercase();
            if let Some(n) = last.strip_prefix("content-length:") {
                size = n.trim().parse().unwrap();
            }
        }
        let mut body = vec![0; size];
        from.read_exact(&mut body).unwrap();
        let path = head.split(' ').nth(1).unwrap_or_default();
        let signed = head.contains(&format!("Bearer {key}")) && !key.is_empty();
        let ready = !model.contains("slow") || started.elapsed() > Duration::from_millis(1200);
        let (status, answer) = match path {
            "/health" => (if ready { 200 } else { 503 }, json!({})),
            _ if !signed => (401, json!({"error": "no key"})),
            "/props" => (200, json!({"default_generation_settings": {"n_ctx": 16384}, "modalities": {"vision": args.iter().any(|a| a == "--mmproj")}})),
            "/v1/chat/completions" => {
                if model.contains("crash") {
                    std::process::exit(3);
                }
                let _ = std::fs::OpenOptions::new().create(true).append(true).open(format!("{model}.asked")).unwrap().write_all(&[&body[..], b"\n"].concat());
                let v: Value = serde_json::from_slice(&body).unwrap();
                let last = v["messages"].as_array().unwrap().last().unwrap()["content"].to_string();
                let text = if v.get("response_format").is_some() { r#"{"kind": "none", "second": "none", "continues": false}"#.to_owned() } else { format!("I heard {} letters.", last.len()) };
                (200, json!({"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}))
            }
            _ => (404, json!({})),
        };
        let answer = answer.to_string();
        let _ = write!(stream, "HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{answer}", answer.len());
    }
}