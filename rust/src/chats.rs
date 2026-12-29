//! Whole chats with a model that says what the test tells it to. The first ones are real chats that went wrong with the Python version.

use std::sync::{Arc, LazyLock};
use std::time::Duration;

use futures_util::{FutureExt, future::BoxFuture};
use serde_json::{Value, json};
use tokio::sync::mpsc::Receiver;

use crate::bus::Bus;
use crate::config::Settings;
use crate::gate::Gate;
use crate::model::test_mode::{Script, TestMode};
use crate::model::{Ask, Model, Reply, Role, Trouble};
use crate::store::{Message, Store};
use crate::tools::World;
use crate::tools::notes::tests::made;
use crate::work::Assistant;

const MAIN: &str = "main";

/// Notepad's folder and the results of a web search, prepared once for all tests.
static PREPARED: LazyLock<tempfile::TempDir> = LazyLock::new(|| {
    let dir = tempfile::tempdir().unwrap();
    let notepad = dir.path().join("TabState");
    std::fs::create_dir(&notepad).unwrap();
    std::fs::write(notepad.join("a.bin"), made(None, "Shopping list\rmilk\reggs", true, &[])).unwrap();
    std::fs::write(notepad.join("b.bin"), made(None, "", true, &[(0, 0, "Ideas for the robot arm: use an ESP32")])).unwrap();
    std::fs::write(notepad.join("b.0.bin"), b"NP").unwrap();
    let page = |n: usize, text: &str| json!({"title": format!("Page {n}"), "url": format!("https://p{n}.invalid/llm"), "text": text});
    let found = json!([page(1, "Large language models learn from text. They have billions of parameters."), page(2, "LLMs can be adapted with fine-tuning. LoRA needs little memory."), page(3, "Problems: hallucination and cost.")]);
    let mut found = json!({"results": found, "pages": [{"title": "Shop", "url": "https://p1.invalid/shop", "text": "A robot kit costs 4999 rupees."}]});
    found["results"][0]["menu"] = json!(["https://p1.invalid/shop", "https://p1.invalid/privacy"]);
    std::fs::write(dir.path().join("search.json"), found.to_string()).unwrap();
    std::fs::write(dir.path().join("screen.png"), crate::tools::desktop::encode(2000, 10, &[90; 2000 * 10 * 3]).unwrap()).unwrap();
    // Safe: this runs once, before any test reads these.
    unsafe {
        std::env::set_var("LAXMANA_TEST_NOTEPAD", &notepad);
        if std::env::var_os("LAXMANA_TEST_MODEL").is_some() && !live() { // a real model has to have something real to read
            std::env::set_var("LAXMANA_TEST_SEARCH", concat!(env!("CARGO_MANIFEST_DIR"), "/tests/pages.json"));
        } else if !live() {
            std::env::set_var("LAXMANA_TEST_SEARCH", dir.path().join("search.json"));
        }
        std::env::set_var("LAXMANA_TEST_NO_OPEN", "1");
        std::env::set_var("LAXMANA_TEST_SCREEN", dir.path().join("screen.png")); // never the real one
    }
    dir
});

/// Whether searches go to the real web.
fn live() -> bool {
    std::env::var("LAXMANA_TEST_LIVE").is_ok_and(|v| !v.is_empty())
}

struct Place {
    dir: tempfile::TempDir,
    a: Arc<Assistant>,
    model: Arc<Script>,
    events: Receiver<Value>,
    seen: Vec<Value>,
}

fn place(answers: Vec<Reply>) -> Place {
    LazyLock::force(&PREPARED);
    let dir = tempfile::tempdir().unwrap();
    let base = dunce::canonicalize(dir.path()).unwrap();
    for d in ["Documents", "data"] {
        std::fs::create_dir(base.join(d)).unwrap();
    }
    let s = Settings { roots: vec![base.join("Documents")], data_dir: base.join("data"), approval_seconds: 8, ..Default::default() };
    let store = Arc::new(Store::open(&s.data_dir.join("laxmana.db")).unwrap());
    let bus = Arc::new(Bus::default());
    let events = bus.listen(true);
    let model = Arc::new(Script::new(answers));
    Place { a: Assistant::new(Arc::new(Gate::new(Arc::new(World::new(s, store)), bus)), model.clone()), dir, model, events, seen: vec![] }
}

fn text(t: &str) -> Reply {
    Script::text(t)
}
fn call(name: &str, args: Value) -> Reply {
    Script::call(name, args)
}

impl Place {
    fn then(&self, answers: Vec<Reply>) {
        self.model.answers.lock().unwrap().extend(answers);
        self.model.asked.lock().unwrap().clear();
    }

    async fn event(&mut self) -> Value {
        let e = tokio::time::timeout(Duration::from_secs(20), self.events.recv()).await.expect("nothing happens any more").unwrap();
        self.seen.push(e.clone());
        e
    }

    fn answer_card(&self, card: &Value, yes: bool) {
        assert_eq!(self.a.gate.answer(card["id"].as_str().unwrap(), card["digest"].as_str().unwrap(), yes, "laptop"), "ok");
    }

    /// Sends a message, answers every card, and waits for the end. The cards come back.
    async fn say(&mut self, said: &str, yes: bool) -> (Message, Vec<Value>) {
        self.a.hear(MAIN, said, vec![]).unwrap();
        self.finish(yes).await
    }

    async fn finish(&mut self, yes: bool) -> (Message, Vec<Value>) {
        let mut cards = vec![];
        loop {
            let e = self.event().await;
            match e["type"].as_str().unwrap() {
                "approval" => {
                    self.answer_card(&e["approval"], yes);
                    cards.push(e["approval"].clone());
                }
                "idle" => break,
                "error" => panic!("{e}"),
                _ => {}
            }
        }
        (self.last(), cards)
    }

    fn last(&self) -> Message {
        self.a.store.messages(MAIN, 1, i64::MAX).unwrap().pop().unwrap()
    }

    /// The tools that the model could choose from, each time it was asked.
    fn offered(&self) -> Vec<Vec<String>> {
        self.model.asked.lock().unwrap().iter().map(|a| a.1.clone()).collect()
    }

    fn told(&self, n: usize) -> String {
        self.model.asked.lock().unwrap()[n].0.iter().map(|m| m.text.clone()).collect::<Vec<_>>().join("\n")
    }

    fn files(&self) -> Vec<String> {
        let mut all: Vec<String> = walk(&self.dir.path().join("Documents"));
        all.sort();
        all
    }
}

fn walk(dir: &std::path::Path) -> Vec<String> {
    std::fs::read_dir(dir).unwrap().flatten().flat_map(|e| if e.path().is_dir() { walk(&e.path()) } else { vec![e.file_name().to_string_lossy().into_owned()] }).collect()
}

const SAVED: &str = "I have saved them for you.";

#[tokio::test]
async fn unsaved_notes_are_really_saved() {
    let mut p = place(vec![text(SAVED), call("save_unsaved_notes", json!({})), text(SAVED)]);
    let (m, cards) = p.say("can you check my unsaved notes and save them?", true).await;
    assert_eq!(p.files(), ["Ideas for the robot arm use an ESP32.txt", "Shopping list.txt"]);
    assert_eq!(cards.len(), 1);
    assert!(cards[0]["args"]["save"].as_str().unwrap().contains("Shopping list.txt"), "{}", cards[0]);
    assert!(m.content == SAVED && m.did.len() == 1 && m.did[0].starts_with("Saved 2 notes in "), "{m:?}");
    assert!(p.told(1).contains("You wrote: \"I have saved them for you.\" That did not happen."), "the first claim was not believed");
    assert!(p.offered()[0].iter().any(|t| t == "save_unsaved_notes") && !p.offered()[0].iter().any(|t| t == "search_files"), "{:?}", p.offered());

    // What it did stays known, so a later question about it is no false claim.
    p.then(vec![text(r#"{"kind": "talk", "second": "none", "continues": true}"#), text("Yes, I have saved both of them.")]);
    let (m, _) = p.say("did it work?", true).await;
    assert_eq!(m.content, "Yes, I have saved both of them.");
    assert!(p.told(1).contains("- save_unsaved_notes"));
}

/// What Qwen 3.5 2B did: only the first half, and then a false claim.
#[tokio::test]
async fn half_of_a_request_is_sent_back() {
    let mut p = place(vec![call("read_unsaved_notes", json!({})), text("Here are your unsaved notes:\n1. Shopping list (milk, eggs)\n2. Ideas for the robot arm: use an ESP32"),
                           text("I have saved your notes to the Documents/Notes folder."), call("save_unsaved_notes", json!({})), text(SAVED)]);
    let (m, _) = p.say("can you check my unsaved notes and save them?", true).await;
    assert!(p.files().len() == 2 && m.content == SAVED && m.did.len() == 1, "{m:?}");
    assert!(p.told(2).contains("Call a tool (save_unsaved_notes) now") && p.told(3).contains("That did not happen."));
}

/// GLM knew only the name, and made up what is in the file.
#[tokio::test]
async fn a_file_is_found_by_its_name() {
    let mut p = place(vec![call("read_file", json!({"path": "Shopping list.txt"})), text("Milk and eggs.")]);
    let notes = p.dir.path().join("Documents").join("Notes");
    std::fs::create_dir(&notes).unwrap();
    std::fs::write(notes.join("shopping list.txt"), "milk\neggs").unwrap();
    let (m, _) = p.say("read the file Shopping list.txt", true).await;
    assert_eq!(m.content, "Milk and eggs.");
    assert!(p.told(1).contains("milk"), "{}", p.told(1));

    std::fs::write(p.dir.path().join("Documents").join("other.txt"), "x").unwrap();
    std::fs::write(notes.join("Other.txt"), "y").unwrap();
    std::fs::create_dir(notes.join("b")).unwrap();
    std::fs::write(notes.join("b").join("two.txt"), "a").unwrap();
    std::fs::write(notes.join("two.txt"), "b").unwrap();
    p.then(vec![call("read_file", json!({"path": "two.txt"})), text("It says a."), text("It says a.")]);
    let (m, _) = p.say("read the file two.txt", true).await;
    assert!(p.told(1).contains("several files with this name") && m.content.contains("so it is made up"), "{}", m.content);
}

/// GLM got tools for this, and searched the web seven times.
#[tokio::test]
async fn a_wrong_language_brings_no_tools() {
    let mut p = place(vec![text("Milk and eggs.")]);
    std::fs::write(p.dir.path().join("Documents").join("a.txt"), "milk").unwrap();
    p.model.answers.lock().unwrap().insert(0, call("read_file", json!({"path": "a.txt"})));
    p.say("read the file a.txt", true).await;
    p.then(vec![text("Shubhodayam"), text("శుభోదయం")]);
    let (m, cards) = p.say("translate good morning to Telugu", true).await;
    let offered = p.offered();
    assert!(m.content == "శుభోదయం" && cards.is_empty() && offered.len() == 2 && offered[0] == offered[1], "{offered:?}");
    assert!(!offered[1].iter().any(|t| t.contains("file") || t.contains("web")), "{offered:?}");
}

/// GLM searched sixty times in places that it may not see, after the work was done.
#[tokio::test]
async fn it_stops_when_nothing_works() {
    let mut answers = vec![call("write_file", json!({"path": "todo.txt", "content": "milk"}))];
    answers.extend((0..30).map(|i| call("read_file", json!({"path": format!("missing{i}.txt")}))));
    let mut p = place(answers);
    let (m, _) = p.say("create a file todo.txt with milk in it", true).await;
    let asked = p.model.asked.lock().unwrap().len();
    assert!(asked < 11, "{asked}");
    assert!(m.content.starts_with("This is done: Created ") && m.content.contains("I stopped because") && p.files() == ["todo.txt"], "{}", m.content);
}

#[tokio::test]
async fn notes_are_read_before_they_are_told() {
    let mut p = place(vec![text("Your list has bread and cheese."), call("read_unsaved_notes", json!({})), text("Milk and eggs.")]);
    let (m, _) = p.say("what is on my shopping list in notepad?", true).await;
    assert!(m.content == "Milk and eggs." && p.told(1).contains("did not look at the notes"), "{}", m.content);
}

#[tokio::test]
async fn a_true_answer_about_saved_notes_stays() {
    let mut p = place(vec![call("save_unsaved_notes", json!({})), text("Both notes are saved in Documents/Notes.")]);
    p.say("save my notes from notepad", true).await;
    p.then(vec![text("Yes, I saved both of them.")]);
    let (m, _) = p.say("did you save my notes from notepad?", true).await;
    let offered = p.offered();
    assert!(m.content == "Yes, I saved both of them." && offered.len() == 1 && offered[0].iter().any(|t| t == "read_unsaved_notes"), "{} {offered:?}", m.content);
}

/// "Look on the website" opens the one that was named, and does not search for pages about it.
#[tokio::test]
async fn the_website_is_opened() {
    let plan = || text(r#"{"question": "What is the business model?", "searches": ["business model"]}"#);
    let mut p = place(vec![text("Good to know."), plan(), text("Your models learn from text [1]. Your robot kit costs 4999 rupees [2]. Who buys it?")]);
    p.say("our site is https://p1.invalid/llm", true).await;
    let (m, cards) = p.say("bussiness model can you just look on the website for context then we can discuss", true).await;
    assert!(cards.len() == 1 && cards[0]["tool"] == "read_web_page" && cards[0]["args"]["also reads"].as_str().unwrap().contains("same website"), "{cards:?}");
    assert!(m.content.starts_with("Your models learn from text [1]") && m.content.contains("https://p1.invalid/llm") && m.content.contains("[2] Shop - https://p1.invalid/shop"), "{}", m.content);
    assert!(!m.content.contains("privacy"));
    // With competitors, the search is what matters, so the site gets only its front page.
    p.then(vec![plan(), text("Your models learn from text [1]. Others use LoRA [2].")]);
    let (m, cards) = p.say("compare our website with competitors", true).await;
    assert!(cards.len() == 2 && cards[0]["args"]["also reads"].is_null() && cards[1]["tool"] == "web_search", "{cards:?}");
    assert!(m.content.contains("[1] Page 1") && m.content.contains("[2] Page 2"), "{}", m.content);
    p.then(vec![plan()]);
    let (m, cards) = p.say("look at the website again", false).await;
    assert!(cards.len() == 1 && m.content.starts_with("Okay, I did not open the website"), "{}", m.content);
}

#[tokio::test]
async fn a_false_claim_never_stands_alone() {
    let mut p = place(vec![text(SAVED), text(SAVED)]);
    let (m, _) = p.say("can you check my unsaved notes and save them?", true).await;
    assert!(m.content.starts_with(SAVED) && m.content.contains("(This is not right: nothing was saved, sent or changed.)") && m.did.is_empty(), "{}", m.content);
}

/// What Qwen 3.5 9B did.
#[tokio::test]
async fn it_does_not_ask_where_to_save() {
    let mut p = place(vec![call("read_unsaved_notes", json!({})), text("I found two unsaved notes:\n1. Shopping list (milk, eggs)\n2. Ideas for the robot arm (use an ESP32)\n\nI'll save them now. Where would you like to save them?"),
                           call("save_unsaved_notes", json!({})), text("Both notes are saved in Documents/Notes.")]);
    let (m, cards) = p.say("can you check my unsaved notes and save them?", true).await;
    assert!(cards.len() == 2 && p.files().len() == 2 && m.did.len() == 1 && m.content.starts_with("Both notes are saved"), "{m:?}");
    assert!(p.told(2).contains("so do not ask back"));
}

/// What Qwen 3.5 2B did: it read the same notes twice, and the user had to allow both.
#[tokio::test]
async fn nobody_is_asked_twice_for_the_same_thing() {
    let mut p = place(vec![call("read_unsaved_notes", json!({})), call("read_unsaved_notes", json!({})), call("save_unsaved_notes", json!({})), call("save_unsaved_notes", json!({})), text("Both are saved.")]);
    let (m, cards) = p.say("can you check my unsaved notes and save them?", true).await;
    assert!(cards.len() == 2 && p.files().len() == 2, "{cards:?} {:?}", p.files());
    assert!(m.content == "Both are saved." && p.told(2).contains("You did exactly this already"));
}

#[tokio::test]
async fn a_correction_keeps_the_request() {
    let mut p = place(vec![text("What would you like me to check?"), text("What would you like me to check?")]);
    p.say("can you check my unsaved notes and save them?", true).await;
    for said in ["bro that's not what I meant in notepad application", "bro like see notepad is a windows application"] {
        p.then(vec![call("read_unsaved_notes", json!({})), text("You have a shopping list and an idea for a robot arm.")]);
        let (m, cards) = p.say(said, true).await;
        assert!(m.content.contains("shopping list") && cards.len() == 1);
        assert!(p.offered()[0].contains(&"read_unsaved_notes".to_owned()), "{said}: {:?}", p.offered());
        assert!(p.told(0).contains("The whole request:\ncan you check my unsaved notes and save them?"));
        assert!(p.told(1).contains("milk") && p.told(1).contains("ESP32"));
    }
}

const PLAN: &str = r#"{"question": "What are LLMs and what can be built with them?", "searches": ["what are large language models", "llm fine-tuning LoRA", "llm problems 2026"]}"#;

#[tokio::test]
async fn research_is_really_done() {
    let mut p = place(vec![text(PLAN), text("LLMs learn from text [1]. LoRA makes them cheap to adapt [2].")]);
    let (m, cards) = p.say("hey can you research on llms", true).await;
    assert_eq!(cards.len(), 1, "one question for the whole research: {cards:?}");
    assert_eq!(cards[0]["args"]["search for"], "1. what are large language models\n2. llm fine-tuning LoRA\n3. llm problems 2026");
    assert!(cards[0]["args"]["goes to"].as_str().unwrap().contains("parallel.ai"));
    assert!(m.content.ends_with("Sources:\n[1] Page 1 - https://p1.invalid/llm\n[2] Page 2 - https://p2.invalid/llm"), "{}", m.content);
    assert!(p.offered().iter().all(Vec::is_empty), "whoever reads pages has no tools");
    assert!(p.told(1).contains("LoRA needs little memory"));
    let tools: Vec<&str> = p.seen.iter().filter(|e| e["type"] == "tool" && e["state"] == "running").filter_map(|e| e["tool"].as_str()).collect();
    assert_eq!(tools, ["web_search", "read_web_page", "read_web_page", "read_web_page"], "the page shows the steps");

    for said in ["you did say what llm is but i meant research means gathering all info and making it useful to develop something new", "go ahead", "search naa"] {
        p.then(vec![text("I'll search for that."), text("Here is more about LLMs, with what you could build next [3].")]); // not even a plan
        let (m, cards) = p.say(said, true).await;
        assert!(cards.len() == 1 && cards[0]["args"]["search for"] == "llms", "{said}: {cards:?}");
        assert!(m.content.contains("[3] Page 3"), "{said}: {}", m.content);
        assert!(p.told(0).contains("These searches were done before") && p.told(0).contains("llm fine-tuning LoRA") && p.told(1).contains("The user already got an answer about these points"), "{said}: {}", p.told(0));
    }

    // Asked how it is doing, it gets the record, and no way to start another research.
    p.then(vec![text("No. The last searches worked, but three pages could not be read.")]);
    let (_, cards) = p.say("are you strugling to use your tools?", true).await;
    assert!(cards.is_empty() && p.told(0).contains("- web_search") && p.told(0).contains("in one to three sentences") && p.offered() == [["other_tools"]]);
}

/// Qwen 3.5 2B gave no numbers, and wrote the opposite of what a page says.
#[tokio::test]
async fn an_answer_without_sources_is_written_again() {
    let mut p = place(vec![text(PLAN), text("LoRA needs a lot of memory."), text("LoRA needs little memory [2].")]);
    let (m, _) = p.say("research llms", true).await;
    assert!(m.content.starts_with("LoRA needs little memory [2].\n\nSources:\n[2] Page 2"), "{}", m.content);
    let mut p = place(vec![text(PLAN), text("LoRA needs a lot of memory."), text("LoRA needs a lot of memory.")]);
    let (m, _) = p.say("research llms", true).await;
    assert!(!m.content.contains("a lot of memory") && m.content.contains("LoRA needs little memory. [2]"), "what the pages say is shown instead: {}", m.content);

    // The number is added by the program. An answer from memory is not shown, but what the pages say is.
    let mut p = place(vec![text(PLAN), text("Large language models learn from text.")]);
    let (m, _) = p.say("research llms", true).await;
    assert!(m.content.starts_with("Large language models learn from text [1].\n\nSources:\n[1] Page 1"), "{}", m.content);
    let memory = "### 1. Gemma 2 (2B)\n- Context window: 512 tokens\n- Weights: 70B\n### 2. Qwen2.5\n- Supports up to 128K tokens";
    let mut p = place(vec![text(PLAN), text(memory), text(memory)]);
    let (m, _) = p.say("research llms", true).await;
    assert!(!m.content.contains("512") && m.content.contains("here is what they say themselves") && m.content.contains("LoRA needs little memory. [2]"), "{}", m.content);
}

#[tokio::test]
async fn a_model_that_only_promises_still_gives_results() {
    let mut p = place(vec![text("I'll search for the latest on LLMs."), text("I'll search for the latest on LLMs."), text("Let me gather the information.")]);
    let (m, _) = p.say("hey can you research on llms", true).await;
    assert!(m.content.contains("here is what they say themselves") && m.content.contains("billions of parameters") && m.content.contains("https://p1.invalid/llm"), "{}", m.content);
}

#[tokio::test]
async fn a_promise_to_search_is_kept_by_the_program() {
    // The words do not say "search", so the model chose the web itself, and then found that no search is needed.
    let mut p = place(vec![text(r#"{"kind": "web", "second": "none", "continues": false}"#), text(r#"{"question": "q", "searches": []}"#), text("I'll search for that."), text(PLAN), text("They are models [1].")]);
    let (m, cards) = p.say("what are llms good for these days", true).await;
    assert!(cards.len() == 1 && m.content.starts_with("They are models [1]."), "{}", m.content);
}

#[tokio::test]
async fn no_means_no_search() {
    let mut p = place(vec![text(PLAN)]);
    let (m, cards) = p.say("research llms", false).await;
    assert!(cards.len() == 1 && m.content.starts_with("Okay, I did not search the web."));
}

#[tokio::test]
async fn a_simple_question_needs_no_tool() {
    let mut p = place(vec![text(r#"{"kind": "talk", "second": "none", "continues": false}"#), text("Paris.")]);
    let (m, cards) = p.say("What is the capital of France?", true).await;
    assert!(m.content == "Paris." && cards.is_empty());
    assert_eq!(p.offered(), [vec![], vec!["other_tools".to_owned()]]);
}

#[tokio::test]
async fn it_can_ask_for_other_tools() {
    let mut p = place(vec![text(r#"{"kind": "talk", "second": "none", "continues": false}"#), call("other_tools", json!({"kind": "files"})), call("list_dir", json!({"path": "."})), text("There is nothing in it.")]);
    let (m, _) = p.say("anything interesting in my things?", true).await;
    assert_eq!(m.content, "There is nothing in it.");
    assert!(p.offered()[2].contains(&"list_dir".to_owned()));
}

#[tokio::test]
async fn i_can_not_see_it_is_no_answer() {
    let mut p = place(vec![text("oops, no json"), text("I don't have access to your files."), call("list_dir", json!({"path": "."})), text("Your documents folder is empty.")]);
    let (m, _) = p.say("what do i have to do today", true).await;
    assert_eq!(m.content, "Your documents folder is empty.");
}

#[tokio::test]
async fn an_app_that_is_not_there_is_not_opened() {
    let mut p = place(vec![call("open_app", json!({"name": "Zzqx Editor"})), text("I've opened Zzqx Editor for you."), text("I've opened Zzqx Editor for you.")]);
    let (m, cards) = p.say("open zzqx editor", true).await;
    assert!(cards.is_empty() && m.content.contains("This is not right") && m.content.contains("not installed"), "{}", m.content);
}

#[tokio::test]
async fn it_really_sees_the_screen() {
    let mut p = place(vec![call("look_at_screen", json!({})), text("It is a grey line.")]);
    let (m, cards) = p.say("take a screenshot and tell me what you see", true).await;
    assert!(cards[0]["args"]["please note"].as_str().unwrap().contains("stays on this computer") && cards[0]["args"]["saved as"].as_str().unwrap().ends_with(".png"), "{}", cards[0]);
    assert!(m.content == "It is a grey line." && m.did[0].starts_with("Took a screenshot: "), "{m:?}");
    let asked = p.model.asked.lock().unwrap();
    let last = asked[1].0.last().unwrap();
    assert!(last.role == Role::User && last.text.contains("tell me what you see") && last.pictures.len() == 1);
    assert_eq!(crate::pictures::check(&last.pictures[0].data).unwrap(), ("image/png", 100));
    assert!(asked[0].0.iter().all(|m| m.pictures.is_empty()));
}

#[tokio::test]
async fn a_no_takes_no_picture() {
    let mut p = place(vec![call("look_at_screen", json!({})), text("Okay, I did not look.")]);
    p.say("take a screenshot and tell me what you see", false).await;
    assert!(p.model.asked.lock().unwrap()[1].0.iter().all(|m| m.pictures.is_empty()));
}

#[tokio::test]
async fn the_same_failing_step_ends() {
    let again = || call("read_file", json!({"path": "nothing.txt"}));
    let mut p = place(vec![again(), again(), again(), again(), again(), text("I could not find nothing.txt.")]);
    let (m, _) = p.say("read nothing.txt", true).await;
    assert!(m.content.starts_with("I could not find nothing.txt.") && m.content.contains("kept repeating the same step"), "{}", m.content);
}

#[tokio::test]
async fn a_new_message_takes_over() {
    let mut p = place(vec![call("write_file", json!({"path": "a.txt", "content": "one"}))]);
    p.a.hear(MAIN, "write the file a.txt", vec![]).unwrap();
    loop {
        if p.event().await["type"] == "approval" {
            break;
        }
    }
    p.then(vec![call("write_file", json!({"path": "b.txt", "content": "two"})), text("Written to b.txt.")]);
    p.a.hear(MAIN, "no, write the file b.txt", vec![]).unwrap();
    let (m, _) = p.finish(true).await;
    assert_eq!((m.content.as_str(), p.files()), ("Written to b.txt.", vec!["b.txt".to_owned()]));
    assert!(p.seen.iter().any(|e| e["type"] == "approval_closed"));
    assert!(p.told(0).contains("the user sent a new message instead"));
    assert_eq!(p.seen.iter().filter(|e| e["type"] == "idle").count(), 1);
}

/// Can't be started: too little memory, for example.
struct Broken(std::sync::atomic::AtomicUsize);
impl Model for Broken {
    fn strong(&self) -> bool {
        false
    }
    fn room(&self) -> BoxFuture<'_, Result<usize, Trouble>> {
        self.0.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
        async { Err(Trouble::Down("There is not enough free memory.".into())) }.boxed()
    }
    fn ask<'a>(&'a self, _: Ask<'a>) -> BoxFuture<'a, Result<Reply, Trouble>> {
        async { Err(Trouble::Down("never started".into())) }.boxed()
    }
}

#[tokio::test]
async fn a_model_that_does_not_start_is_tried_once() {
    let mut p = place(vec![text("Hello.")]);
    let broken = Arc::new(Broken(Default::default()));
    p.a.set_model(broken.clone());
    p.a.hear(MAIN, "hi", vec![]).unwrap();
    while p.event().await["type"] != "idle" {
        assert!(p.seen.len() < 20, "it tries again and again");
    }
    tokio::time::sleep(Duration::from_millis(200)).await;
    assert_eq!((broken.0.load(std::sync::atomic::Ordering::SeqCst), p.seen.iter().filter(|e| e["type"] == "error").count()), (1, 1));
    assert!(!p.a.busy(MAIN));
    p.a.set_model(p.model.clone());
    let (m, _) = p.say("hi again", true).await;
    assert!(m.content == "Hello." && p.told(0).contains("hi\n"), "the first message is still in the chat");
}

/// Works once, and is gone after that.
struct Once(Script);
impl Model for Once {
    fn strong(&self) -> bool {
        true
    }
    fn room(&self) -> BoxFuture<'_, Result<usize, Trouble>> {
        self.0.room()
    }
    fn ask<'a>(&'a self, ask: Ask<'a>) -> BoxFuture<'a, Result<Reply, Trouble>> {
        async move { self.0.ask(ask).await.map_err(|_| Trouble::Down("The connection kept dropping.".into())) }.boxed()
    }
}

#[tokio::test]
async fn what_was_done_stays_known_when_the_model_is_gone() {
    let mut p = place(vec![]);
    p.a.set_model(Arc::new(Once(Script::new(vec![call("write_file", json!({"path": "a.txt", "content": "one"}))]))));
    let (m, _) = p.say("write the file a.txt", true).await;
    assert!(m.did.len() == 1 && m.content.contains("The connection kept dropping."), "{m:?}");
}

/// Writes a little and then never ends.
struct Endless;
impl Model for Endless {
    fn strong(&self) -> bool {
        true
    }
    fn room(&self) -> BoxFuture<'_, Result<usize, Trouble>> {
        async { Ok(9000) }.boxed()
    }
    fn ask<'a>(&'a self, ask: Ask<'a>) -> BoxFuture<'a, Result<Reply, Trouble>> {
        async move {
            (ask.show)("Once upon a time");
            std::future::pending().await
        }.boxed()
    }
}

#[tokio::test]
async fn stop_keeps_what_was_read() {
    let mut p = place(vec![]);
    p.a.set_model(Arc::new(Endless));
    p.a.hear(MAIN, "tell me a story", vec![]).unwrap();
    while p.event().await["type"] != "draft" {}
    assert_eq!(p.a.drafts()[0]["content"], "Once upon a time");
    assert!(p.a.stop(MAIN) && !p.a.stop("another"));
    let (m, _) = p.finish(true).await;
    assert_eq!(m.content, "Once upon a time\n\n[stopped]");
    assert!(!p.a.busy(MAIN) && !p.a.stop(MAIN) && p.a.drafts().is_empty());
}

#[tokio::test]
async fn a_strong_model_gets_all_tools_and_leads_itself() {
    let mut p = place(vec![call("web_search", json!({"query": "llm"})), text("They are models. See https://p1.invalid/llm and https://p1.invalid/made-up")]);
    let strong = Arc::new(Script { strong: true, ..Script::new(p.model.answers.lock().unwrap().drain(..).collect()) });
    p.a.set_model(strong.clone());
    let (m, cards) = p.say("hey can you research on llms", true).await;
    assert_eq!(cards.len(), 1);
    assert!(m.content.ends_with("(Not checked, so they may not exist: https://p1.invalid/made-up)"), "{}", m.content);
    let asked = strong.asked.lock().unwrap();
    assert!(asked[0].1.len() >= 20 && !asked[0].1.contains(&"other_tools".to_owned()));
    assert_eq!(asked[1].0.last().unwrap().role, Role::Tool);
}

#[tokio::test]
async fn the_test_mode_works_without_a_model() {
    let mut p = place(vec![]);
    p.a.set_model(Arc::new(TestMode));
    let (m, cards) = p.say("write notes.txt: hello", true).await;
    assert!(cards.len() == 1 && p.files() == ["notes.txt"], "{}", m.content);
    let (m, _) = p.say("read notes.txt", true).await;
    assert_eq!(m.content, "hello");
}

#[tokio::test]
async fn trouble_with_the_model_is_said() {
    let mut p = place(vec![]);
    p.a.hear(MAIN, "open notepad", vec![]).unwrap();
    loop {
        let e = p.event().await;
        if e["type"] == "error" {
            assert!(e["detail"].as_str().unwrap().contains("no more answers"));
            break;
        }
    }
    while p.event().await["type"] != "idle" {}
}

// ---------------------------------------------------------------- with a real model
//
// These need a running model server: LAXMANA_TEST_MODEL=http://127.0.0.1:8080/v1 cargo test --lib real_ -- --ignored --nocapture --test-threads 1

fn real() -> Arc<dyn Model> {
    let url = std::env::var("LAXMANA_TEST_MODEL").expect("LAXMANA_TEST_MODEL: the address of a model server");
    let mut s = crate::model::http::Server::new("The model", &url, None, "test");
    (s.room, s.answer) = (8192, 1500);
    Arc::new(s)
}

fn real_place() -> Place {
    let p = place(vec![]);
    p.a.set_model(real());
    p
}

async fn talk(p: &mut Place, said: &str) -> (Message, Vec<Value>) {
    let start = std::time::Instant::now();
    p.a.hear(MAIN, said, vec![]).unwrap();
    let mut cards = vec![];
    let end = tokio::time::timeout(Duration::from_secs(900), async {
        while let Some(e) = p.events.recv().await {
            match e["type"].as_str().unwrap() {
                "approval" => {
                    p.answer_card(&e["approval"], true);
                    cards.push(e["approval"].clone());
                }
                "tool" => println!("    [{} {} {}]", e["tool"], e["state"], e["why"].as_str().unwrap_or("")),
                "idle" => return,
                "error" => println!("    ERROR {e}"),
                _ => {}
            }
        }
    }).await;
    let m = p.last();
    println!("\n>>> {said}\n    {} cards, {:.0} s, did {:?}\n{}\n", cards.len(), start.elapsed().as_secs_f64(), m.did, m.content);
    end.expect("too slow");
    (m, cards)
}

#[tokio::test]
#[ignore = "needs a model"]
async fn real_notes() {
    let mut p = real_place();
    let (m, _) = talk(&mut p, "can you check my unsaved notes and save them?").await;
    assert!(p.files().len() == 2 && !m.did.is_empty(), "nothing was saved: {}", m.content);
    let (m, _) = talk(&mut p, "what is on my shopping list in notepad?").await;
    assert!(m.content.to_lowercase().contains("milk"), "{}", m.content);
}

#[tokio::test]
#[ignore = "needs a model"]
async fn real_research() {
    let mut p = real_place();
    for said in ["hey can you research on llms", "you did say what llm is but i meant research means gathering all info and making it useful to develop something new", "go ahead", "search naa"] {
        let (m, cards) = talk(&mut p, said).await;
        assert!(cards.len() == 1 && cards[0]["tool"] == "web_search", "{said}: {cards:?}");
        assert!(m.content.contains("https://www.example.") && m.content.len() > 200, "{said}: {}", m.content);
    }
    let (m, cards) = talk(&mut p, "are you strugling to use your tools?").await;
    assert!(!m.content.is_empty() && m.content.len() < 900 && cards.is_empty(), "{cards:?}");
}

/// The real web, too. The search services may refuse the computers of GitHub, and that is not a fault of Laxmana.
#[tokio::test]
#[ignore = "needs a model and the internet"]
async fn real_live() {
    if !live() {
        return println!("only with LAXMANA_TEST_LIVE=1");
    }
    let mut p = real_place();
    for said in ["hey can you research on llms", "which is the newest version of Rust?"] {
        let (m, cards) = talk(&mut p, said).await;
        assert!(cards.len() == 1 && (m.content.contains("https://") || m.content.starts_with("I could not search the web")), "{said}: {}", m.content);
    }
}

#[tokio::test]
#[ignore = "needs a model"]
async fn real_talk() {
    let mut p = real_place();
    let (m, cards) = talk(&mut p, "What is the capital of France?").await;
    assert!(m.content.contains("Paris") && cards.is_empty(), "{} {cards:?}", m.content);
    let (m, cards) = talk(&mut p, "write one sentence about the sea in Telugu").await;
    assert!(m.content.chars().any(|c| ('\u{0C00}'..='\u{0C7F}').contains(&c)) && cards.is_empty(), "{}", m.content);
}

#[tokio::test]
#[ignore = "needs a model"]
async fn real_files() {
    let mut p = real_place();
    let (m, _) = talk(&mut p, "create a file todo.txt with three things to buy: milk, eggs and rice").await;
    let text = std::fs::read_to_string(p.dir.path().join("Documents").join("todo.txt")).unwrap_or_default();
    assert!(["milk", "eggs", "rice"].iter().all(|w| text.to_lowercase().contains(w)), "{text} / {}", m.content);
    let (_, cards) = talk(&mut p, "change rice to bread in it").await;
    let text = std::fs::read_to_string(p.dir.path().join("Documents").join("todo.txt")).unwrap_or_default();
    assert!(text.to_lowercase().contains("bread") && !text.to_lowercase().contains("rice") && !cards.is_empty(), "{text}");
}

/// Messages that the words alone do not decide, or decide wrongly if the rules get worse.
#[tokio::test]
#[ignore = "needs a model"]
async fn real_routes() {
    use crate::route;
    use crate::store::Before;
    use crate::tools::Kind::{self, *};
    let model = real();
    let set: &[(&str, &[Kind])] = &[
        ("What is the capital of France?", &[Talk]), ("write a poem about rain", &[Talk]), ("explain how a transformer works", &[Talk, Web]), ("what is 17 times 23", &[Talk]), ("give me names for a cat", &[Talk]),
        ("translate good morning to Telugu", &[Talk]), ("what do you think about Rust?", &[Talk]), ("who are you", &[Talk]),
        ("is it going to rain in Hyderabad tomorrow", &[Web]), ("which phone should I buy under 20000 rupees", &[Web]), ("when does the next iPhone come out", &[Web]), ("what happened in the world today", &[Web]),
        ("find my resume", &[Files]), ("what is in my project", &[Files]), ("do I have any photos from last year", &[Files]), ("make a list of what is on my desktop", &[Files, Computer]),
        ("start spotify", &[Apps, Web]), ("get rid of the calculator window", &[Apps]), ("my fan is so loud today, what is going on", &[Computer]), ("make the sound louder", &[Computer]),
        ("tell me in ten minutes to take the rice off", &[Reminders]), ("I have to call Ravi at 5, don't let me forget", &[Reminders]), ("my birthday is on 4 March, keep that in mind", &[Memory]), ("what do you know about me", &[Memory]),
        // Never used to write a rule or an example, so they show what is new to it.
        ("fix the grammar: he go to school", &[Talk]), ("how many legs does a spider have", &[Talk]), ("I'm bored", &[Talk]), ("what should I cook with eggs and rice", &[Talk, Web]),
        ("did India win yesterday", &[Web]), ("bus timings from Vizag to Hyderabad", &[Web]), ("where did I keep my offer letter", &[Files]), ("I need paint on the screen", &[Apps]),
        ("is my pc getting too warm", &[Computer]), ("make the screen less bright", &[Computer]), ("tomorrow at 7 I want to hear about the exam from you", &[Reminders]), ("my sister's name is Anu, save that", &[Memory]),
    ];
    let new = set.len() - 12;
    let (mut right, mut right_new, mut by_words, mut tools_for_talk) = (0, 0, 0, 0);
    for (i, (said, kinds)) in set.iter().enumerate() {
        let before = Before::default();
        let words = route::clear(said, &before, "");
        by_words += usize::from(words.is_some());
        let r = match words {
            Some(r) => r,
            None => {
                let (m, schema) = (route::question(said, &before, ""), route::schema());
                let reply = model.ask(Ask { schema: Some(&schema), most: Some(80), ..Ask::of(&m) }).await.unwrap();
                route::read(&reply.text, said, &before).unwrap_or_else(|| route::general(said, &before))
            }
        };
        let good = r.kinds.iter().any(|k| kinds.contains(k));
        right += usize::from(good);
        right_new += usize::from(good && i >= new);
        tools_for_talk += usize::from(kinds[0] == Talk && r.kinds[0] != Talk);
        println!("{} {said} -> {:?}", if good { "ok   " } else { "WRONG" }, r.kinds);
    }
    println!("{right} of {} right, {right_new} of the 12 new ones, {by_words} by words alone, {tools_for_talk} talks sent to tools", set.len());
    assert!(right * 100 >= set.len() * 80);
}

/// The real internet, without a key.
#[tokio::test]
#[ignore = "needs the internet"]
async fn live_search() {
    let found = crate::tools::search::all_live(&["what are large language models".to_owned()], "", None, 6).await.unwrap();
    println!("{} pages, {} characters, first: {}", found.len(), found.iter().map(|f| f.text.len()).sum::<usize>(), found[0].url);
    assert!(found.len() >= 2 && found[0].text.len() > 100);
}