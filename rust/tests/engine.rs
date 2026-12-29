//! The engine with a stand-in for llama.cpp, and downloads from a stand-in for huggingface.co. No model and no graphics card is used.

use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use laxmana::bus::Bus;
use laxmana::config::Settings;
use laxmana::engine::Engine;
use laxmana::model::{Ask, Message, Picture};
use laxmana::shelf::Shelf;
use laxmana::store::{Store, sha256};
use laxmana::tools::World;
use serde_json::Value;

struct Place {
    dir: tempfile::TempDir,
    world: Arc<World>,
    bus: Arc<Bus>,
    shelf: Arc<Shelf>,
    engine: Arc<Engine>,
}

fn place(from: &str) -> Place {
    let dir = tempfile::tempdir().unwrap();
    let store = Arc::new(Store::open(&dir.path().join("x.db")).unwrap());
    let (world, bus) = (Arc::new(World::new(Settings { data_dir: dir.path().into(), ..Default::default() }, store)), Arc::<Bus>::default());
    let shelf = Shelf::with(world.clone(), bus.clone(), from);
    let files = shelf.clone();
    let engine = Engine::new(env!("CARGO_BIN_EXE_fake-llama").into(), Box::new(move |id| files.files(id)), world.clone(), bus.clone());
    Place { dir, world, bus, shelf, engine }
}

impl Place {
    fn model(&self, name: &str) -> (String, PathBuf) {
        let path = self.dir.path().join(format!("{name}.gguf"));
        std::fs::write(&path, b"GGUF").unwrap();
        (self.shelf.add(&path.to_string_lossy()).unwrap(), path)
    }
}

fn seen(model: &Path) -> Value {
    serde_json::from_str(&std::fs::read_to_string(format!("{}.seen", model.display())).unwrap()).unwrap()
}

fn runs(pid: &Value) -> bool {
    let pid = sysinfo::Pid::from_u32(pid.as_u64().unwrap() as u32);
    let mut s = sysinfo::System::new();
    s.refresh_processes(sysinfo::ProcessesToUpdate::Some(&[pid]), true);
    s.process(pid).is_some_and(|p| p.name().to_string_lossy().contains("fake-llama"))
}

#[tokio::test]
async fn a_model_is_loaded_once_and_its_memory_given_back() {
    let p = place("");
    let ((slow, path), (other, other_path)) = (p.model("slow"), p.model("other"));
    let (a, b) = tokio::join!(p.engine.ready(&slow), p.engine.ready(&slow));
    let (a, b) = (a.unwrap(), b.unwrap());
    assert_eq!((a.running.key.as_str(), a.running.room, a.running.sees), (b.running.key.as_str(), 16384, false));
    assert_eq!(p.engine.state().1, "ready");
    let first = seen(&path);
    assert!(runs(&first["pid"]));
    let told = first["args"].to_string();
    assert!(told.contains(r#""--host","127.0.0.1""#) && !told.contains(&a.running.key), "the key is not on the command line");
    let names = first["names"].to_string();
    assert!(!names.contains("CARGO_REGISTRY_TOKEN") && !names.contains("LAXMANA_TEST_NO_KEYS"), "nothing with KEY in its name");
    assert_eq!(p.world.hide(&format!("x {}", a.running.key)), "x [REDACTED]");

    let c = p.engine.ready(&other).await.unwrap(); // the first one ends before this one starts
    assert!(!runs(&first["pid"]) && runs(&seen(&other_path)["pid"]) && c.running.key != a.running.key);
    drop((a, b, c));
    p.engine.stop().await;
    assert!(!runs(&seen(&other_path)["pid"]) && p.engine.state().1 == "off");
    assert!(p.engine.ready(&other).await.is_ok(), "the next question loads it again");
    p.engine.stop().await;
}

#[tokio::test]
async fn choosing_another_one_does_not_wait_for_the_first() {
    let p = place("");
    let ((slow, _), (other, _)) = (p.model("slow"), p.model("other"));
    let (engine, id) = (p.engine.clone(), slow.clone());
    let waits = tokio::spawn(async move { engine.ready(&id).await.map(drop) });
    tokio::time::sleep(Duration::from_millis(300)).await;
    assert!(p.engine.ready(&other).await.is_ok());
    assert_eq!(waits.await.unwrap().unwrap_err(), "Another model was chosen meanwhile.");
    p.engine.stop().await;
}

#[tokio::test]
async fn what_goes_wrong_is_said_in_plain_words() {
    let p = place("");
    for (name, words) in [("memory", "not enough free memory"), ("toonew", "needs a newer llama.cpp"), ("stranger", "Another program answered")] {
        let (id, path) = p.model(name);
        let why = p.engine.ready(&id).await.map(drop).unwrap_err();
        assert!(why.contains(words), "{why}");
        assert_eq!(p.engine.state(), (id, "off", why));
        p.engine.stop().await;
        assert!(!runs(&seen(&path)["pid"]));
    }
    assert!(p.engine.ready("none").await.map(drop).unwrap_err().contains("not on this computer"));
    assert_eq!(p.engine.graphics().await, 8151);
}

#[tokio::test]
async fn a_server_that_was_left_behind_is_ended() {
    let p = place("");
    let ((left, path), (other, _)) = (p.model("left"), p.model("other"));
    let u = p.engine.ready(&left).await.unwrap();
    let record = std::fs::read_to_string(p.dir.path().join("llama.json")).unwrap();
    // As after a crash: a new Laxmana finds the record, and the process still runs.
    let files = p.shelf.clone();
    let next = Engine::new(env!("CARGO_BIN_EXE_fake-llama").into(), Box::new(move |id| files.files(id)), p.world.clone(), p.bus.clone());
    std::fs::write(p.dir.path().join("llama.json"), &record).unwrap();
    assert!(runs(&seen(&path)["pid"]));
    next.ready(&other).await.unwrap();
    assert!(!runs(&seen(&path)["pid"]));
    drop(u);
    next.stop().await;
    // A record that names some other program does nothing.
    let me = std::process::id();
    std::fs::write(p.dir.path().join("llama.json"), format!(r#"{{"pid": {me}, "since": 1}}"#)).unwrap();
    let files = p.shelf.clone();
    let third = Engine::new(env!("CARGO_BIN_EXE_fake-llama").into(), Box::new(move |id| files.files(id)), p.world.clone(), p.bus.clone());
    third.ready(&other).await.unwrap();
    third.stop().await;
}

#[tokio::test]
async fn chats_go_through_the_engine_and_a_crash_is_explained() {
    let p = place("");
    let ((good, _), (crash, _)) = (p.model("good"), p.model("crash"));
    let brain = |id: &str| {
        let mut s = p.world.settings();
        (s.provider, s.builtin_model) = ("builtin".into(), id.into());
        laxmana::brain::make(&s, &p.engine, &Arc::default(), &p.bus).unwrap()
    };
    let m = [Message::user("hello")];
    let b = brain(&good);
    assert_eq!((b.room().await.unwrap(), b.strong(), b.ask(Ask::of(&m)).await.unwrap().text.as_str()), (16384, false, "I heard 7 letters."));
    let why = brain(&crash).ask(Ask::of(&m)).await.unwrap_err().to_string();
    assert!(why.contains("crash stopped in the middle"), "{why}");
    assert!(laxmana::brain::make(&Settings { provider: "builtin".into(), builtin_model: "gone".into(), ..p.world.settings() }, &p.engine, &Arc::default(), &p.bus).is_err());
    p.engine.stop().await;
}

/// The whole way on the computers of GitHub: Laxmana downloads its smallest model (2 GB), starts it with the real llama.cpp at LAXMANA_LLAMA, and asks it.
#[tokio::test]
#[ignore = "needs llama.cpp, and downloads 2 GB"]
async fn real_engine() {
    let p = place("https://huggingface.co");
    let id = "qwen3.5-2b".to_owned();
    let start = std::time::Instant::now();
    assert!(p.shelf.get(&id).unwrap().await.unwrap(), "{:?}", p.shelf.progress());
    println!("downloaded and checked after {:.0} s", start.elapsed().as_secs_f64());
    let files = p.shelf.clone();
    let engine = Engine::new(laxmana::engine::usual_program(), Box::new(move |id| files.files(id)), p.world.clone(), p.bus.clone());
    println!("graphics: {} MB", engine.graphics().await);
    let start = std::time::Instant::now();
    let u = engine.ready(&id).await.unwrap();
    println!("ready after {:.1} s, room for {} tokens, pictures: {}", start.elapsed().as_secs_f64(), u.running.room, u.running.sees);
    assert!(u.running.room == 16384 && u.running.sees);
    let client = reqwest::Client::new();
    let ask = async |key: &str| client.get(format!("{}/models", u.running.url)).bearer_auth(key).send().await.unwrap().status().as_u16();
    assert_eq!((ask(&u.running.key).await, ask("wrong").await), (200, 401), "only with the key");
    drop(u);

    let mut s = p.world.settings();
    (s.provider, s.builtin_model) = ("builtin".into(), id.clone());
    let model = laxmana::brain::make(&s, &engine, &Arc::default(), &p.bus).unwrap();
    let said = model.ask(Ask::of(&[Message::user("What is the capital of France? One word.")])).await.unwrap().text;
    println!("{said}");
    assert!(said.contains("Paris"));

    // A picture with tools: a small model has to look at it first.
    let red = Picture { label: "Picture 1".into(), mime: "image/png".into(), tokens: 100, data: Arc::new(include_bytes!("red.png").to_vec()), new: true };
    let tools = [laxmana::tools::find("read_file").unwrap().for_model(false)];
    let m = [Message { pictures: vec![red], ..Message::user("Which colour is this picture?") }];
    let r = model.ask(Ask { tools: &tools, ..Ask::of(&m) }).await.unwrap();
    println!("{} {:?}", r.text, r.calls);
    assert!(r.text.to_lowercase().contains("red") && r.calls.is_empty());
    engine.stop().await;
    assert_eq!(engine.state().1, "off");
}

/// A small model looks at each picture once, without tools, and never takes one for another.
#[tokio::test]
async fn pictures_are_looked_at_first() {
    let p = place("");
    let (id, path) = p.model("eyes");
    std::fs::write(p.dir.path().join("mmproj-eyes.gguf"), b"GGUF").unwrap();
    let mut s = p.world.settings();
    (s.provider, s.builtin_model) = ("builtin".into(), id);
    let model = laxmana::brain::make(&s, &p.engine, &Arc::default(), &p.bus).unwrap();
    let tools = [laxmana::tools::find("read_file").unwrap().for_model(false)];
    let with = |byte: u8| Message { pictures: vec![Picture { label: "Picture 1".into(), mime: "image/png".into(), tokens: 100, data: Arc::new(vec![byte; 90]), new: true }], ..Message::user("") };
    for byte in [1, 1, 2] { // the memory of the one before is free again, and is often used for the next
        let m = [Message::system("rules"), with(byte)];
        model.ask(Ask { tools: &tools, turn: 1, ..Ask::of(&m) }).await.unwrap();
    }
    let asked: Vec<Value> = std::fs::read_to_string(format!("{}.asked", path.display())).unwrap().lines().map(|l| serde_json::from_str(l).unwrap()).collect();
    let looks: Vec<bool> = asked.iter().map(|a| a.to_string().contains("data:image")).collect();
    assert_eq!(looks, [true, false, false, true, false], "one look for two questions about the same picture, and a new one for another");
    assert!(asked[0].get("tools").is_none() && asked[1].get("tools").is_some() && asked[1].to_string().contains("look_at_pictures"));
    p.engine.stop().await;
}

/// Sends the file, but breaks off after `most` bytes each time.
fn files(data: &'static [u8], most: usize, knows_ranges: bool) -> (String, Arc<Mutex<Vec<String>>>) {
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let (url, asked) = (format!("http://{}/file", listener.local_addr().unwrap()), Arc::new(Mutex::new(vec![])));
    let heard = asked.clone();
    std::thread::spawn(move || {
        for stream in listener.incoming() {
            let mut stream = stream.unwrap();
            let mut from = BufReader::new(stream.try_clone().unwrap());
            let mut head = String::new();
            while from.read_line(&mut head).unwrap_or(0) > 2 {}
            let start: usize = head.lines().find_map(|l| l.to_lowercase().strip_prefix("range: bytes=").map(|r| r.trim_end_matches('-').parse().unwrap())).unwrap_or(0);
            heard.lock().unwrap().push(format!("{start}"));
            let (start, status) = if knows_ranges && start > 0 { (start, "206 Partial Content") } else { (0, "200 OK") };
            let part = &data[start..];
            let _ = write!(stream, "HTTP/1.1 {status}\r\nContent-Length: {}\r\n\r\n", part.len());
            let _ = stream.write_all(&part[..part.len().min(most)]);
        }
    });
    (url, asked)
}

#[tokio::test]
async fn a_broken_download_goes_on_where_it_stopped() {
    static DATA: &[u8] = &[7; 10_000];
    let (p, sum) = (place(""), sha256(DATA));
    let to = p.dir.path().join("a.bin");
    let steps = Mutex::new(vec![]);
    let more = |have: u64, step: &'static str| steps.lock().unwrap().push((have, step));
    let (url, asked) = files(DATA, 4000, true);
    p.shelf.fetch(&url, &to, 10_000, &sum, &more).await.unwrap();
    assert_eq!((std::fs::read(&to).unwrap(), asked.lock().unwrap().clone()), (DATA.to_vec(), vec!["0".to_owned(), "4000".into(), "8000".into()]));
    assert_eq!(steps.lock().unwrap().last(), Some(&(10_000, "checking")));

    // A server that always starts from the beginning.
    std::fs::write(p.dir.path().join("b.bin.part"), [9; 50]).unwrap();
    p.shelf.fetch(&files(DATA, 20_000, false).0, &p.dir.path().join("b.bin"), 10_000, &sum, &more).await.unwrap();
    assert_eq!(std::fs::read(p.dir.path().join("b.bin")).unwrap(), DATA);
}

#[tokio::test]
async fn a_wrong_file_is_never_used() {
    static DATA: &[u8] = &[7; 5000];
    let p = place("");
    let (url, _) = files(DATA, 9000, true);
    let to = p.dir.path().join("a.bin");
    let get = async |size: u64, sum: &str, url: &str| p.shelf.fetch(url, &to, size, sum, &|_, _| {}).await.unwrap_err();
    assert!(get(5000, &sha256("other"), &url).await.contains("not the one it should be"));
    assert!(!p.dir.path().join("a.bin.part").exists());
    assert!(get(4000, &sha256(DATA), &url).await.contains("bigger than it should be"));
    assert!(!to.exists());
    std::fs::write(p.dir.path().join("a.bin.part"), [7; 10]).unwrap();
    assert!(get(5000, "x", "nowhere:").await.contains("does not hold"));
    assert_eq!(std::fs::read(p.dir.path().join("a.bin.part")).unwrap().len(), 10, "what is here stays");
}