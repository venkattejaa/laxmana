//! What a message is about. Clear words decide at once. If there are none, the model answers one small question with a fixed set of answers.
//!
//! "go ahead", "search naa" and "that's not what I meant" belong to the request before them, so they get its goal and its tools.

use std::sync::LazyLock;

use regex::Regex;
use serde_json::{Value, json};

use crate::gate::{end, start};
use crate::model::Message;
use crate::store::Before;
use crate::tools::Kind;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Depth {
    Quick,
    Deep,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Route {
    /// One or two.
    pub kinds: Vec<Kind>,
    /// The whole request, also when this message only says "go ahead".
    pub goal: String,
    /// The program searches the web by itself, instead of waiting until the model does.
    pub search: Option<Depth>,
}

fn re(p: &str) -> Regex {
    Regex::new(p).expect("a fixed pattern")
}

macro_rules! patterns {
    ($($name:ident = $p:expr;)*) => { $(static $name: LazyLock<Regex> = LazyLock::new(|| re($p));)* };
}

patterns! {
    REMINDERS = r"\b(remind(er|ers)?|timer|alarm|wake me|(show|send) (me )?(a |an )?(test )?notification)\b|\b(do not|don't|dont) let me forget\b|\b(tell|ping|call|alert|nudge|notify) me (again )?((in|after) .{1,12}\b(sec(ond)?|min(ute)?|hour|hr|day)s?|at \d)\b";
    MEMORY = r"\b(remember (that|this|my|i|me)|(know|remember|saved) about me|forget (that|my|what)|keep (that|this|it) in mind)\b";
    NOTES = r"\bunsaved\b|\bnotes?\b.{0,40}\b(in|from|on|of) (the |my )?(windows )?notepad\b|\bnotepad\b.{0,30}\b(notes?|tabs?|text|says?|written|save)\b|\b(read|check|save|see)\b.{0,30}\bnotepad\b|\b(what|whats|which|show|find|is there)\b.{0,60}\b(in|on|from) (the |my )?notepad\b";
    OPEN = r"\b(?:open|launch|close|quit|exit)\s+(?:up\s+)?(?:(?:the|my|a|an|this|that)\s+)?(.{1,80})";
    INSIDE = r"\bclick (?:on )?(?:the|that|this)\b|^\W*(?:(?:please|pls|hey|bro|can you|could you|now|then|laxmana)\W+)*(?:click (?:on )?\w+ .{0,60}\b(?:in|on)\b|type .{1,200}\b(?:in|into) (?:the |my )?\w+)|\band type\b|\bpress (?:enter|esc(?:ape)?|tab|ctrl|alt|shift|f\d{1,2})\b|\bpress the .{1,40}\b(?:button|key)\b|\b(?:which|what) (?:\w+ )?windows (?:are|do i have) (?:\w+ )?open\b|\b(?:list|show)(?: me)?(?: all)?(?: the| my)? open windows\b|\blist (?:all )?(?:the |my )?windows\W*$|\bread (?:the |my )?[\w.-]+ window\b|\b(?:what is|what's) in (?:the |my )?(?:[\w.-]+ ){1,3}window\b|\bfill (?:in |out )?(?:the|this|that) (?:\w+ )?form\b";
    LINK = r"https?://|\bwww\.|\b[\w-]+\.(?:com|org|net|in|io|dev|ai|edu|gov|co|app|info)\b";
    SITE = r"\b(websites?|web ?(page|site)s?|youtube|gmail|browser tab)\b";
    WEB = r"\b(research|google|internet|online|(on|in|from) the web|web search|news|weather|forecast|temperature (in|outside)|(price|cost) of|how much (is|does|are)|stock price|exchange rate|latest|release date|who won|score|search (for|about|on|up)|should i (buy|get)|best .{1,40} (under|below)|(under|below) \d[\d,]* ?(k|rs|rupees|dollars|lakhs?|inr)|rain(ing)? .{0,40}(today|tomorrow|tonight)|look(ing)? (it |this |that )?up|play (me )?(a |an |the |some )?(song|video|music|track)|song|trailer)\b";
    FILES = r"\b(files?|folders?|director(y|ies)|documents|downloads|on my desktop|project folder)\b";
    FILE_NAME = r"\b([\w-]+)\.(txt|md|pdf|docx?|xlsx?|pptx?|csv|json|py|js|jsx|ts|tsx|html|css|rs|java|cpp|kt|log|png|jpe?g|zip|ini|ya?ml|toml|bat|ps1|sh)\b";
    COMPUTER = r"\b(battery|lag(s|gy|ging)?|ram|cpu|processor|disk( space)?|storage|(lock|unlock) (the |my )?(screen|laptop|computer|pc)|(laptop|computer|pc|system)\b.{0,30}\b(slow|hot|heat\w*|freez\w*|hang\w*|status|doing|specs?)|slow.{0,30}\b(laptop|computer|pc|system)|(run|execute) .{0,30}\b(commands?|scripts?|python)|terminal|powershell|volume|brightness|screenshot|clipboard|shut ?down|restart|install|uninstall|(un)?mute|louder|quieter|fans? .{0,25}(loud|noisy|noise|spinning))\b";
    HELLO = r"^(hi+|hey+|hello+|yo|namaste|thanks?( you)?( so much| a lot)?|thx|good (morning|evening|night|afternoon)|bye|how are you( doing)?|cool|nice|great|awesome|lol)( (bro|man|dude|there|laxmana|buddy|again|today|and|hi|hello|how are you))*[\s!.?,]*$";
    CORRECTION = r"\b(not what i (meant|mean|asked|said|want(ed)?)|i (meant|mean|said|asked|wanted)|i was (asking|talking)|(that's|thats|that is|you are|you're) (wrong|not)|wrong (one|app|file|thing)|like see|you (didn't|did not|don't|did say|misunderst\w+)|not (this|that|it))\b";
    OFFER = r"(?i)\b(would you like me to|do you want me to|shall i|should i|want me to|may i|can i go ahead)\b";
    TALK = r"^(?:(?:please|pls|hey|bro|can you|could you|laxmana)\W+)*(?:translate|explain|define|(?:write|compose|tell|give|make up)(?: me)?(?: an?| some| the| \w+)? ?.{0,30}\b(?:poem|story|joke|song|essay|sentences?|paragraph|names?|ideas?|examples?|riddle|captions?|quotes?)|what do you think|\d+ ?[-+*/x] ?\d+)\b";
    NO_TALK = r"\b(save|saved|files?|folders?|send|notepad|open|desktop|my)\b";
    ITSELF = r"\b(?:are|r) (?:you|u) (?:str\w+gl\w+|stuck|broken|ok|okay|dumb|having (?:trouble|problems?)|(?:un)?able to use (?:your|the) tools?)\b|^(?:(?:hey|bro|but|and|so|then|laxmana)\W+)*why (?:did|didn't|are|aren't|can't|couldn't) (?:you|u)\b|\b(?:do|does|did|are|is|can't|don't) .{0,20}\byour tools?\b.{0,20}\b(?:work\w*|broken|use|failing|fail)\b|\bwhat tools do you have\b|^\W*(?:(?:hey|bro|so|laxmana)\W+)*(?:what (?:else )?can you do|who are you|what are you)\W*$";
    DEEP = r"\b(research|in[- ]depth|detailed|deep dive|deeply|everything about|all (the )?info|gather\w*|compare|comparison|report|survey|overview|pros and cons)\b";
    LET_IT = r"^\W*(?:(?:please|can you|could you|hey|bro|laxmana)\W+)*(?:open|play|watch|listen|put on)\b";
    POLITE = r"^(?:(?:hey|hi|hello|ok|okay|yes|bro|please|pls|laxmana|so|and|now|then|just|can|could|would|will|you|u|i|want|need|to|do|a|some|me|help|with|give|tell|find|out|search|look|up|google|research|gather|check|for|on|about|regarding|the|web|internet|online|info|information|into|in)\b[\s,.!:]*)+";
}

const GO: &[&str] = &["yes", "yeah", "yep", "yup", "sure", "go", "ahead", "continue", "proceed", "do", "again", "retry", "start", "haan", "avunu", "cheyyi", "chey", "karo"];
const NOD: &[&str] = &["ok", "okay", "k", "fine", "right", "alright", "good", "hmm"];
const VERBS: &[&str] = &["search", "google", "research", "look", "up", "check", "find", "save", "read", "open", "close", "play", "show", "run", "try", "send", "delete"];
const FILLER: &[&str] = &["bro", "naa", "na", "ra", "man", "dude", "please", "pls", "plz", "just", "now", "then", "hey", "so", "and", "for", "me", "the", "it", "that", "this", "them", "on", "come", "can", "you", "u",
                          "could", "well", "all", "a", "with", "first", "about", "to", "i", "said", "still", "once", "more", "yourself", "one", "kindly"];

/// A long message is often a pasted text. What the user wants is at its start or its end.
fn edges(text: &str) -> String {
    let short = if text.chars().count() > 700 { format!("{} {}", start(text, 300), end(text, 300)) } else { text.to_owned() };
    short.to_lowercase().replace('\u{2019}', "'")
}

fn before_kinds(b: &Before) -> Vec<Kind> {
    b.kinds.iter().filter_map(|k| Kind::from(k)).collect()
}

/// The kinds that the words name, in no special order.
fn kinds_in(low: &str) -> Vec<Kind> {
    let mut out = vec![];
    let mut add = |k: Kind, yes: bool| if yes && !out.contains(&k) { out.push(k) };
    let file = FILES.is_match(low) || FILE_NAME.captures(low).is_some_and(|m| !(m[2] == *"js" && ["node", "next", "vue", "react", "three", "express", "d3", "nuxt"].contains(&&m[1])));
    let notes = NOTES.is_match(low);
    add(Kind::Notes, notes);
    add(Kind::Reminders, REMINDERS.is_match(low));
    add(Kind::Memory, MEMORY.is_match(low));
    let link = LINK.is_match(low) || SITE.is_match(low);
    add(Kind::Web, link || WEB.is_match(low));
    add(Kind::Files, file);
    add(Kind::Computer, COMPUTER.is_match(low));
    if let Some(m) = OPEN.captures(low) {
        add(Kind::Apps, !notes && !file && !LINK.is_match(&m[1]) && !SITE.is_match(&m[1]));
    }
    add(Kind::Apps, INSIDE.is_match(low));
    out
}

fn depth(text: &str, goal: &str, kinds: &[Kind]) -> Option<Depth> {
    let (low, whole) = (edges(text), edges(goal));
    if !kinds.contains(&Kind::Web) || LINK.is_match(&whole) || LET_IT.is_match(&low) || LET_IT.is_match(&whole) {
        return None; // a page that is named, or something to open: the model does that with a tool
    }
    Some(if DEEP.is_match(&whole) || DEEP.is_match(&low) { Depth::Deep } else { Depth::Quick })
}

fn made(text: &str, goal: String, mut kinds: Vec<Kind>) -> Route {
    kinds.truncate(2);
    let goal = if goal.chars().count() > 1500 { format!("{}\n[...]\n{}", start(&goal, 700), end(&goal, 700)) } else { goal };
    Route { search: depth(text, &goal, &kinds), kinds, goal }
}

/// A question at the end of the last answer that a yes would answer.
fn offer(answer: &str) -> Option<&str> {
    let last = answer.trim().rsplit(['\n']).next()?;
    let from = last.trim_end_matches(['?', ' ']).rfind(['.', '!', '?']).map_or(0, |i| i + 1);
    let last = last[from..].trim();
    (last.ends_with('?') && OFFER.is_match(last)).then_some(last)
}

/// Whether the user asks about Laxmana itself: how it is doing, why it did something, what it can do.
pub fn about_itself(text: &str) -> bool {
    text.chars().count() < 160 && ITSELF.is_match(&edges(text))
}

/// What the words say, or None if they do not say it clearly. answer: the last one in this chat.
pub fn clear(text: &str, before: &Before, answer: &str) -> Option<Route> {
    let low = edges(text);
    let words: Vec<&str> = low.split(|c: char| !c.is_alphanumeric() && c != '\'').filter(|w| !w.is_empty()).collect();
    if HELLO.is_match(low.trim()) || words.is_empty() {
        return Some(made(text, text.to_owned(), vec![Kind::Talk]));
    }
    let known = before_kinds(before);
    let has = |list: &[&str]| words.iter().any(|w| list.contains(w));
    if words.len() <= 10 && words.iter().all(|w| GO.contains(w) || NOD.contains(w) || VERBS.contains(w) || FILLER.contains(w)) && (has(GO) || has(NOD) || has(VERBS)) {
        let offered = offer(answer);
        if !has(GO) && !has(VERBS) && offered.is_none() {
            return Some(made(text, text.to_owned(), vec![Kind::Talk])); // "ok" to something that is finished
        }
        if let Some(o) = offered {
            let kinds = kinds_in(&edges(o));
            let kinds = if !kinds.is_empty() { kinds } else if known.is_empty() { return None } else { known };
            return Some(made(text, format!("{}\n{o}", before.goal).trim().to_owned(), kinds));
        }
        if before.goal.is_empty() {
            return None;
        }
        let web = has(&["search", "google", "research"]) && !known.iter().any(|k| matches!(k, Kind::Web | Kind::Files | Kind::Notes));
        return Some(made(text, before.goal.clone(), if web || known.is_empty() { vec![Kind::Web] } else { known }));
    }
    let mut kinds = kinds_in(&low);
    if CORRECTION.is_match(&low) && !before.goal.is_empty() {
        if low.contains("notepad") && known.contains(&Kind::Notes) {
            kinds = vec![Kind::Notes];
        }
        if kinds.is_empty() {
            kinds = known;
        }
        return Some(made(text, format!("{}\n{text}", before.goal), kinds));
    }
    match kinds.len() {
        1 | 2 => Some(made(text, text.to_owned(), kinds)),
        0 if about_itself(text) || (TALK.is_match(low.trim()) && !NO_TALK.is_match(&low)) => Some(made(text, text.to_owned(), vec![Kind::Talk])),
        _ => None,
    }
}

/// When nothing else is known: go on with what it was about, or the tools that are needed most.
pub fn general(text: &str, before: &Before) -> Route {
    let known = before_kinds(before);
    let goal = if before.goal.is_empty() { text.to_owned() } else { format!("{}\n{text}", before.goal) };
    Route { kinds: if known.is_empty() { vec![Kind::Files, Kind::Web] } else { known }, goal, search: None }
}

/// The small question for the model.
pub fn question(text: &str, before: &Before, answer: &str) -> Vec<Message> {
    let list: Vec<String> = Kind::ALL.iter().map(|k| format!("{}: {}", k.name(), k.about())).collect();
    let one = |s: &str, n: usize| start(&s.split_whitespace().collect::<Vec<_>>().join(" "), n).to_owned();
    let earlier = if before.goal.is_empty() && answer.is_empty() { String::new() } else { format!("The request before: {}\nThe answer to it: {}\n\n", one(&before.goal, 300), one(answer, 300)) };
    let text = if text.chars().count() > 900 { format!("{} [...] {}", start(text, 450), end(text, 450)) } else { text.to_owned() };
    vec![
        Message::system(format!("You sort the messages that a personal assistant gets. You do not answer them. The kinds are:\n{}\n\nA fact that stays the same for years is talk, and one that can be different this month is web. Examples: \"how do birds fly\" is talk. \"how high is Mount Everest\" is talk. \"correct this sentence\" is talk. \"which laptop is good for students\" is web. \"did our team win\" is web. \"where is my old report\" is files. \
             \"bring up paint\" is apps. \"it gets warm\" is computer. \"let me know in an hour\" is reminders. \"I am allergic to nuts, note that\" is memory.", list.join("\n"))),
        Message::user(format!("{earlier}The new message:\n\"\"\"\n{text}\n\"\"\"\n\nWhich kind is the new message? Answer with JSON: \"kind\"; \"second\", if it needs one more kind, or else \"none\"; and \"continues\": true if the new message goes on with the request before or corrects it.")),
    ]
}

pub fn schema() -> Value {
    let kinds: Vec<&str> = Kind::ALL.iter().map(|k| k.name()).collect();
    let second: Vec<&str> = kinds.iter().copied().chain(["none"]).collect();
    json!({"type": "object", "properties": {"kind": {"type": "string", "enum": kinds}, "second": {"type": "string", "enum": second}, "continues": {"type": "boolean"}},
           "required": ["kind", "second", "continues"], "additionalProperties": false})
}

/// The answer to that question. None if it can't be read.
pub fn read(reply: &str, text: &str, before: &Before) -> Option<Route> {
    let json = &reply[reply.find('{')?..=reply.rfind('}')?];
    let v: Value = serde_json::from_str(json).ok()?;
    let first = Kind::from(v["kind"].as_str()?)?;
    let mut kinds = vec![first];
    if let Some(second) = v["second"].as_str().and_then(Kind::from).filter(|k| *k != first && *k != Kind::Talk && first != Kind::Talk) {
        kinds.push(second);
    }
    let goes_on = v["continues"] == true && !before.goal.is_empty() && first != Kind::Talk;
    Some(made(text, if goes_on { format!("{}\n{text}", before.goal) } else { text.to_owned() }, kinds))
}

/// The subject without "hey can you research on", for a search when the model gives no better words.
pub fn subject(goal: &str) -> String {
    let first = goal.lines().next().unwrap_or("").trim().to_lowercase();
    let rest = POLITE.replace(&first, "").trim().trim_end_matches(['?', '.', '!']).trim().to_owned();
    start(if rest.len() < 2 { &first } else { &rest }, 150).to_owned()
}

#[cfg(test)]
mod tests {
    use super::Kind::*;
    use super::*;

    fn none() -> Before {
        Before::default()
    }
    fn was(goal: &str, kinds: &[Kind]) -> Before {
        Before { goal: goal.into(), kinds: kinds.iter().map(|k| k.name().into()).collect() }
    }
    fn first(text: &str) -> Vec<Kind> {
        clear(text, &none(), "").map(|r| r.kinds).unwrap_or_default()
    }

    #[test]
    fn the_notepad_chat() {
        let r = clear("can you check my unsaved notes and save them?", &none(), "").unwrap();
        assert_eq!(r.kinds, [Notes]);
        let b = was(&r.goal, &r.kinds);
        let r = clear("bro that's not what I meant in notepad application", &b, "I have saved them for you.").unwrap();
        assert!(r.kinds == [Notes] && r.goal.starts_with("can you check my unsaved notes") && r.goal.contains("notepad application"));
        let r = clear("bro like see notepad is a windows application", &was(&r.goal, &r.kinds), "I don't have permission").unwrap();
        assert_eq!(r.kinds, [Notes]);
    }

    #[test]
    fn the_research_chat() {
        let r = clear("hey can you research on llms", &none(), "").unwrap();
        assert_eq!((r.kinds.as_slice(), r.search), (&[Web][..], Some(Depth::Deep)));
        let b = was(&r.goal, &r.kinds);
        let r = clear("you did say what llm is but i meant research means gathering all info and making it useful to develop something new", &b, "LLMs are ...").unwrap();
        assert!(r.kinds == [Web] && r.search == Some(Depth::Deep) && r.goal.starts_with("hey can you research on llms"));
        for said in ["go ahead", "search naa", "yes", "do it bro", "ok go ahead", "try again", "yes please search it"] {
            let r = clear(said, &b, "I'll search for the latest on LLMs.").unwrap();
            assert_eq!((r.kinds.as_slice(), r.goal.as_str(), r.search), (&[Web][..], "hey can you research on llms", Some(Depth::Deep)), "{said}");
        }
        assert_eq!(subject("hey can you research on llms"), "llms");
        assert_eq!(clear("are you strugling to use your tools?", &b, "x").unwrap().kinds, [Talk], "the record of the tools answers that");
    }

    #[test]
    fn clear_requests() {
        for (said, kinds) in [
            ("open notepad", vec![Apps]), ("which windows are open?", vec![Apps]), ("click the Save button in the Paint window", vec![Apps]), ("type hello into notepad", vec![Apps]), ("press ctrl+s in word", vec![Apps]), ("what's in the settings window", vec![Apps]), ("list my open windows", vec![Apps]), ("open notepad and type hello", vec![Apps]), ("run this python script", vec![Computer]), ("show a notification", vec![Reminders]), ("can you close chrome?", vec![Apps]), ("open youtube.com", vec![Web]), ("open my downloads folder", vec![Files]), ("open the file notes.txt", vec![Files]),
            ("what's the weather in Hyderabad", vec![Web]), ("latest news about ISRO", vec![Web]), ("play a song by Anirudh", vec![Web]), ("read https://example.org/a", vec![Web]),
            ("remind me to call mom at 6", vec![Reminders]), ("set a timer for 10 minutes", vec![Reminders]), ("why is my laptop so slow", vec![Computer]), ("how much battery is left", vec![Computer]),
            ("remember that I like tea", vec![Memory]), ("delete old.txt", vec![Files]), ("find the folder with my photos", vec![Files]), ("hi", vec![Talk]), ("thanks bro!", vec![Talk]), ("hey laxmana how are you", vec![Talk]),
            ("save my notes from notepad", vec![Notes]), ("what does notepad say", vec![Notes]), ("what is on my shopping list in notepad?", vec![Notes]),
            ("translate good morning to Telugu", vec![Talk]), ("give me names for a cat", vec![Talk]), ("write a poem about rain", vec![Talk]), ("why didn't you do it", vec![Talk]), ("what can you do", vec![Talk]),
            ("write a poem and save it as rain.txt", vec![Files]), ("explain the latest news", vec![Web]), ("tell me in ten minutes to take the rice off", vec![Reminders]), ("which phone should I buy under 20000 rupees", vec![Web]),
            ("my fan is so loud today", vec![Computer]), ("make it louder", vec![Computer]),
        ] {
            assert_eq!(first(said), kinds, "{said}");
        }
        for unclear in ["What is the capital of France?", "what is node.js", "tell me about yourself", "make it shorter", "use your tools and find my resume", "why don't you just save them", "are you able to find my resume", "what can you do with eggs", "tell me in short what happened", "write a poem and save it",
            "what version of windows do i have", "which windows is better", "how big is the context window", "what type of fuel goes into a jet engine", "what is click bait", "read about the context window", "how do I clean windows"] {
            assert!(clear(unclear, &none(), "").is_none(), "{unclear}");
        }
    }

    #[test]
    fn what_the_program_searches_itself() {
        let search = |t: &str| clear(t, &none(), "").unwrap().search;
        assert_eq!(search("weather in Vizag"), Some(Depth::Quick));
        assert_eq!(search("compare the latest phones under 20000, search for prices"), Some(Depth::Deep));
        for with_a_tool in ["open youtube.com", "play a song", "read https://a.example/x", "open notepad"] {
            assert_eq!(search(with_a_tool), None, "{with_a_tool}");
        }
    }

    #[test]
    fn yes_and_ok_depend_on_what_was_said() {
        let b = was("save my notes from notepad", &[Notes]);
        assert_eq!(clear("ok", &b, "Saved 2 notes.").unwrap().kinds, [Talk], "it is finished, so not again");
        let r = clear("yes", &b, "Saved 2 notes. Would you like me to search for a better notes app?").unwrap();
        assert!(r.kinds == [Web] && r.goal.contains("Would you like me to search"));
        assert_eq!(clear("ok", &b, "Do you want me to save them again?").unwrap().kinds, [Notes]);
        assert!(clear("yes", &none(), "").is_none());
        assert_eq!(clear("search naa", &was("find my resume", &[Files]), "").unwrap().kinds, [Files]);
        assert_eq!(clear("search it", &was("open vlc", &[Apps]), "").unwrap().kinds, [Web]);
    }

    #[test]
    fn a_long_pasted_text_does_not_decide() {
        let text = format!("make this shorter: {} thank you", "the file in the folder was open on the internet. ".repeat(60).replace("the file in the folder was open on the internet. the file", "words words words"));
        assert!(clear(&format!("{} {} {}", "x ".repeat(200), text, "y ".repeat(200)), &none(), "").is_none());
    }

    #[test]
    fn the_answer_of_the_model() {
        let b = was("find my resume", &[Files]);
        let r = read(r#"{"kind": "files", "second": "none", "continues": true}"#, "the newer one", &b).unwrap();
        assert_eq!((r.kinds.as_slice(), r.goal.as_str()), (&[Files][..], "find my resume\nthe newer one"));
        let r = read("```json\n{\"kind\": \"web\", \"second\": \"files\", \"continues\": false}\n```", "x", &b).unwrap();
        assert_eq!((r.kinds, r.goal), (vec![Web, Files], "x".into()));
        assert_eq!(read(r#"{"kind": "talk", "second": "web", "continues": true}"#, "x", &b).unwrap().kinds, [Talk]);
        for bad in ["", "talk", "{\"kind\": \"cooking\"}", "}{"] {
            assert!(read(bad, "x", &b).is_none(), "{bad}");
        }
    }
}
