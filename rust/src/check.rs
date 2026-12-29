//! Compares an answer with what really happened. A model gets one chance to put it right. After that the program says the truth itself.

use std::collections::HashSet;
use std::sync::LazyLock;

use regex::Regex;

use crate::ledger::{End, Ledger};

#[derive(Clone, Debug, PartialEq)]
pub enum Fault {
    /// "I'll search for that", and nothing ran.
    Promise,
    /// "I have saved them", and nothing was saved. The words that say it.
    Claim(String),
    /// The same as the last answer, and nothing ran.
    Again,
    /// "I can't see your files", without having looked.
    Blind,
    /// "Where would you like to save them?", when the user said to save them and a tool has a usual place for that.
    Asks,
    /// "Check my notes and save them": it looked, and says nothing about the saving.
    Half,
    /// Chinese or Italian, to a question in English.
    Tongue,
    /// Asked for Telugu, and wrote something in English letters. The language, and its name in its own letters.
    Letters(&'static str, &'static str),
    /// No file could be read, and the answer does not say so.
    Unread,
    /// Tells what is in the notes, without having looked.
    Unlooked,
}

fn re(p: &str) -> Regex {
    Regex::new(p).expect("a fixed pattern")
}

static PROMISE: LazyLock<Regex> = LazyLock::new(|| re(concat!(
    r"(?i)\b(?:let me|i['\u{2019}]?ll|i will|i['\u{2019}]?m going to|i am going to|i need to|allow me to|i['\u{2019}]?m now|i am now)\s+(?:(?:now|first|just|quickly|also|start by|begin by|have to|go ahead and|try to|do that and)\s+)*",
    r"(?:(?:check|look|search|find|read|open|list|inspect|scan|investigat|explor|examin|brows|locat|gather|research|collect|fetch|pull|retriev|sav|creat|delet|remov|set|start|proceed|launch|play|remind|remember)(?:n?ing|e|ting)?\b",
    r"|(?:use|call|run|using|calling|running)\b.{0,30}(?:\btool\b|\b[a-z]+_[a-z]+))")));
static CONDITION: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)\b(?:if|once|when|after|as soon as|unless|whenever|until)\b"));
static BLOCK: LazyLock<Regex> = LazyLock::new(|| re(r"(?m)^[ \t]*(?:```(?:json|text|plaintext|output|console)?[ \t]*|\{[ \t]*)$"));
static CHANGED: LazyLock<Regex> = LazyLock::new(|| re(concat!(
    r"(?i)\b(?:i(?:['\u{2019}]ve| have|['\u{2019}]m done)?|we(?:['\u{2019}]ve| have)?)\s+(?:(?:now|just|also|already|successfully|gone ahead and|safely)\s+)*(?:saved|deleted|moved|renamed|sent|installed|uninstalled|scheduled|(?:un)?muted|copied\b.{0,40}\bclipboard|set (?:a|an|the|your|up a) (?:reminder|timer|alarm|volume|brightness)|turned (?:up |down |off |on )?(?:the|your) (?:volume|sound|brightness|screen))\b",
    r"|\b(?:has|have|is|are|was|were)\s+(?:(?:now|been|just|already|successfully|all)\s+)*(?:saved|deleted|moved to|renamed|sent|installed|uninstalled|scheduled)\b(?: (?:to|in|as|from|for|at|successfully|safely)\b|[.!]|$)",
    r"|\b(?:reminder|timer|alarm) (?:is |has been |was )?set\b"))
);
static OPENED: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)\b(?:i(?:['\u{2019}]ve| have)?|is|has been)\s+(?:(?:now|just|also|successfully)\s+)*(?:opened|launched|started|closed|locked|played|playing|paused|resumed|skipped|run|ran|executed|open now)\b"));
static NOT: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)\b(?:not|n['\u{2019}]t|never|no|nothing|cannot|unable|failed|would|could|should|will|if|once|when|to be|before|ask(?:ed)? to|want)\b"));
static CAN_NOT: LazyLock<Regex> = LazyLock::new(|| re(concat!(
    r"(?i)\b(?:(?:do not|don['\u{2019}]?t) (?:currently |actually )?have (?:direct |any |the )?(?:access|information|a way|ability|permission)",
    r"|(?:can(?:no|['\u{2019}])?t|unable to|not able to|no way to|no) (?:directly |currently )?(?:access|see|look at|view|read|check|open|browse|search))\b[^.!?\n]{0,60}",
    r"\b(?:your|this (?:computer|laptop)|(?:local|the) files?|the (?:internet|web)|real[- ]time)\b")));
static TO_DO: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)\b(?:save|create|make|write|put|add|move|rename|copy|change|replace|open|launch|close|play|set|remind|run|lock|mute|turn)\b"));
/// An order that changes something, at the start or after "and". "The file I saved" is none.
static ORDER: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)(?:^\W*(?:(?:please|pls|bro|hey|can you|could you|laxmana|just)\W+)*|\b(?:and|then|also)\s+(?:then\s+|also\s+|please\s+)?)(?:save|delete|remove|rename|move|copy)\s+(?:them|it|this|that|these|those|all|everything|my|the|both)\b"));
/// "How do I make dosa?" wants an answer, not an action.
static QUESTION: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)^\W*(?:(?:hey|hi|bro|ok|please|so|and|but|laxmana|can you tell me|tell me)\W+)*(?:how|what|why|which|when|who|where|is|are|does|did|should|explain)\b"));
static ASKS: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)\b(?:would you like|do you want|want me to|shall i|should i|may i|can i|where (?:would|should|do|shall)|which folder|ready to|confirm|go ahead|proceed)\b"));
static LINK: LazyLock<Regex> = LazyLock::new(|| re(r#"https?://[^\s<>"'\])}|]+"#));
static SENTENCES: LazyLock<Regex> = LazyLock::new(|| re(r"[^.!?\u{2026}\n]+[.!?\u{2026}]*"));

/// Whether a text ends with what the model is about to do. A question or a condition is for the user, so that is a real answer.
pub fn only_promises(text: &str) -> bool {
    let end = text.trim();
    let last = SENTENCES.find_iter(crate::gate::end(end, 600)).map(|m| m.as_str().trim()).filter(|s| s.chars().any(char::is_alphabetic)).last().unwrap_or("");
    PROMISE.is_match(last) && !last.contains('?') && !CONDITION.is_match(last)
}

fn claims(text: &str, what: &Regex) -> Option<String> {
    SENTENCES.find_iter(text).map(|m| m.as_str().trim()).find(|s| !s.ends_with('?') && what.is_match(s) && !NOT.is_match(s)).map(str::to_owned)
}

fn words(text: &str) -> Vec<String> {
    text.to_lowercase().split(|c: char| !c.is_alphabetic()).filter(|w| !w.is_empty()).map(str::to_owned).collect()
}

const ENGLISH: &[&str] = &["the", "is", "are", "was", "what", "which", "who", "how", "why", "when", "where", "you", "your", "my", "it", "this", "that", "and", "of", "to", "in", "on", "for", "with", "can", "do", "does", "did", "have", "has", "i", "not",
                           "from", "about", "please", "be", "tell", "write", "create", "change", "open", "find", "show", "give", "make", "by", "at", "as", "or", "will"];
const OTHERS: &[&str] = &["la", "le", "les", "el", "los", "las", "il", "di", "della", "che", "de", "del", "des", "du", "der", "die", "das", "und", "ist", "est", "une", "un", "una", "ein", "eine", "que", "es", "en", "het", "een", "o", "os", "da", "do", "é", "è", "et", "y", "e"];

/// Written in English, and no other language is wanted or shown in it.
pub fn english(text: &str) -> bool {
    static NAMES: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)\b(?:translat\w*|languages?|telugu|hindi|tamil|kannada|malayalam|marathi|bengali|urdu|gujarati|punjabi|sanskrit|chinese|mandarin|japanese|korean|arabic|russian|spanish|french|german|italian|portuguese|dutch|turkish|latin|greek|thai|vietnamese)\b"));
    text.chars().filter(|c| c.is_alphabetic()).all(|c| c.is_ascii()) && !NAMES.is_match(text) && words(text).iter().filter(|w| ENGLISH.contains(&w.as_str())).count() >= 2
}

/// Certainly not English. A name or a list of things is not enough.
fn not_english(text: &str) -> bool {
    let letters = text.chars().filter(|c| c.is_alphabetic()).count();
    let far = text.chars().filter(|c| c.is_alphabetic() && *c as u32 >= 0x370).count(); // Greek and everything after it
    let words = words(text);
    let ours = words.iter().filter(|w| ENGLISH.contains(&w.as_str())).count();
    let theirs = text.split(|c: char| !c.is_alphabetic()).filter(|w| OTHERS.contains(w)).count(); // small letters only: Los Angeles and Las Vegas are names
    far * 3 > letters || words.len() >= 4 && theirs >= 2 && theirs > 2 * ours
}

/// The language that the user wants something written in, if it has its own letters: its name, the name in those letters, and where they are in Unicode.
fn wanted_letters(asked: &str) -> Option<(&'static str, &'static str, u32, u32)> {
    const LETTERS: &[(&str, &str, u32, u32)] = &[("Telugu", "తెలుగు", 0xC00, 0xC7F), ("Hindi", "हिन्दी", 0x900, 0x97F), ("Marathi", "मराठी", 0x900, 0x97F), ("Sanskrit", "संस्कृतम्", 0x900, 0x97F), ("Tamil", "தமிழ்", 0xB80, 0xBFF),
        ("Kannada", "ಕನ್ನಡ", 0xC80, 0xCFF), ("Malayalam", "മലയാളം", 0xD00, 0xD7F), ("Bengali", "বাংলা", 0x980, 0x9FF), ("Gujarati", "ગુજરાતી", 0xA80, 0xAFF), ("Punjabi", "ਪੰਜਾਬੀ", 0xA00, 0xA7F), ("Urdu", "اردو", 0x600, 0x6FF)];
    static WANTED: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)\b(?:write|translate|say|answer|reply|tell|give|explain|sentence|poem|story)\b.*\b(?:in|into|to) (telugu|hindi|marathi|sanskrit|tamil|kannada|malayalam|bengali|gujarati|punjabi|urdu)\b"));
    static OUR_LETTERS: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)\b(?:english|roman|latin|transliterat\w*|pronounc\w*|pronunciation|romani[sz]ed|learn\w*|how to)\b"));
    // "Good movies in Telugu" are movies, and the answer can be in English.
    static WORKS: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)\b(?:movies?|films?|cinema|songs?|music|albums?|books?|novels?|series|serials?|shows?|channels?|newspapers?|actors?|singers?|podcasts?|videos?)\b"));
    let name = &WANTED.captures(asked).filter(|_| !OUR_LETTERS.is_match(asked) && !WORKS.is_match(asked))?[1];
    LETTERS.iter().find(|l| l.0.eq_ignore_ascii_case(name)).copied()
}

/// Whether the user wants to hear what is in something. "Did you save them?" and "where are they?" are about what was done.
fn wants_to_know(asked: &str) -> bool {
    static CONTENTS: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)\b(?:what|whats|which|read|show|list|check|see|look|tell me|find|is there|are there|summari[sz]e)\b"));
    static WAS_DONE: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)\b(?:did|have|had) you\b|\byou (?:saved|did|deleted|checked|wrote)\b|^\W*(?:where|why|when|who|how (?:do|did|can|to|would|should))\b"));
    CONTENTS.is_match(asked) && !WAS_DONE.is_match(asked)
}

/// Nothing but one short question: it tells nothing that could be made up.
fn only_asks(answer: &str) -> bool {
    let answer = answer.trim();
    answer.len() < 200 && answer.ends_with('?') && !answer.contains(['\n', ':']) && SENTENCES.find_iter(answer).filter(|m| m.as_str().chars().any(char::is_alphabetic)).count() == 1
}

/// How much two texts have in common, from 0 to 1.
fn alike(a: &str, b: &str) -> f64 {
    let parts = |t: &str| -> HashSet<String> {
        let words: Vec<String> = t.to_lowercase().split(|c: char| !c.is_alphanumeric()).filter(|w| !w.is_empty()).map(str::to_owned).collect();
        words.windows(2).map(|w| w.join(" ")).collect()
    };
    let (a, b) = (parts(a), parts(b));
    if a.is_empty() || b.is_empty() { 0.0 } else { a.intersection(&b).count() as f64 / a.union(&b).count() as f64 }
}

pub struct Case<'a> {
    /// The message that is answered.
    pub asked: &'a str,
    /// The whole request, also when the message only says "go ahead".
    pub goal: &'a str,
    /// It is a small model, and it had tools for this kind of request.
    pub tools: bool,
    /// The answer before this one.
    pub before: &'a str,
    pub ledger: &'a Ledger,
    /// Something was changed earlier in this chat, so "I saved it" can be about that.
    pub changed_before: bool,
    /// It is only about notes in Notepad, and those have to be looked at.
    pub about_notes: bool,
}

pub fn look(answer: &str, case: &Case) -> Option<Fault> {
    let l = case.ledger;
    let nothing_ran = l.is_empty();
    if !l.refused_by_user() && (only_promises(answer) || (nothing_ran && BLOCK.find(answer).is_some_and(|b| only_promises(&answer[..b.start()])))) {
        return Some(Fault::Promise);
    }
    if !l.changed() && !(case.changed_before && nothing_ran) && let Some(words) = claims(answer, &CHANGED) {
        return Some(Fault::Claim(words));
    }
    let opening = ["open_app", "close_app", "open_url", "play_media", "media_control", "lock_screen", "run_command", "run_admin"];
    let opened = l.entries.iter().any(|e| opening.contains(&e.tool.as_str()) && e.end == End::Ok);
    let not_opened = l.entries.iter().any(|e| opening.contains(&e.tool.as_str()) && e.end != End::Ok);
    if not_opened && !opened && let Some(words) = claims(answer, &OPENED) {
        return Some(Fault::Claim(words));
    }
    if nothing_ran && CAN_NOT.is_match(answer) {
        return Some(Fault::Blind);
    }
    if nothing_ran && case.about_notes && wants_to_know(case.asked) && !only_asks(answer) {
        return Some(Fault::Unlooked);
    }
    let end = crate::gate::end(answer.trim(), 200);
    if case.tools && end.ends_with('?') && answer.len() < 1500 && ASKS.is_match(end) && TO_DO.is_match(case.goal) && !QUESTION.is_match(case.goal) && l.did().is_empty() && l.trouble().is_none() {
        return Some(Fault::Asks);
    }
    if case.tools && !nothing_ran && !l.changed() && !l.refused_by_user() && l.trouble().is_none() && ORDER.is_match(case.asked) && !QUESTION.is_match(case.asked) && !NOT.is_match(answer) && !answer.trim().ends_with('?') {
        return Some(Fault::Half);
    }
    const READS: &[&str] = &["read_file", "read_unsaved_notes", "read_web_page", "read_window"];
    let reads = || l.entries.iter().filter(|e| READS.contains(&e.tool.as_str()));
    let other = |e: &crate::ledger::Entry| e.end == End::Ok && (e.changes || matches!(e.tool.as_str(), "search_text" | "web_search" | "run_command" | "run_python"));
    if reads().next().is_some() && reads().all(|e| matches!(e.end, End::Failed(_))) && !l.entries.iter().any(other) && !NOT.is_match(answer) && !answer.trim().ends_with('?') {
        return Some(Fault::Unread);
    }
    if english(case.asked) && not_english(answer) {
        return Some(Fault::Tongue);
    }
    if nothing_ran && let Some((name, own, from, to)) = wanted_letters(case.asked) && !answer.trim().ends_with('?') && !answer.chars().any(|c| (from..=to).contains(&(c as u32))) {
        return Some(Fault::Letters(name, own));
    }
    let wants_it_again = ["again", "repeat"].iter().any(|w| case.asked.to_lowercase().contains(w));
    if nothing_ran && !wants_it_again && answer.len() > 60 && alike(answer, case.before) > 0.6 {
        return Some(Fault::Again);
    }
    None
}

impl Fault {
    /// For the model, as a message of the program.
    /// can: the tools at hand that change something.
    pub fn hint(&self, ledger: &Ledger, can: &[&str]) -> String {
        let tool = if can.is_empty() || can.len() > 6 { "a tool".to_owned() } else { format!("a tool ({})", can.join(", ")) };
        let text = match self {
            Fault::Promise => "You said what you will do, but you did not call a tool, so nothing happened, and a result that you write yourself is made up. Call the tool now. If you need no tool, give the whole answer.".to_owned(),
            Fault::Claim(words) => {
                let why = ledger.trouble().map_or("No tool did that.".to_owned(), |(tool, why)| format!("{tool} did not work: {}", crate::gate::start(why, 300)));
                format!("You wrote: \"{}\" That did not happen. {why} Do it now with {tool}, or say plainly that it is not done and why.", crate::gate::start(words, 200))
            }
            Fault::Again => "This is what you said before, and the user was not content with it. Do something else: use a tool, or answer what the new message asks.".to_owned(),
            Fault::Blind => "You have not looked yet. You can look with your tools, and other_tools gives you more of them. Look now, then answer. If it really can't be found with them, say so.".to_owned(),
            Fault::Asks => "The user already said what to do, so do not ask back. Call the tool now, and leave out what is optional: there is a usual place for everything, and the program shows the user what will happen before it happens. Only if something is missing without which no tool can work, ask for exactly that.".to_owned(),
            Fault::Half => format!("That is only a part of what the user asked for. Nothing was saved or changed yet, and the user asked for that too. Do not write that it is done. Call {tool} now. If it is not possible, say so and why."),
            Fault::Unlooked => "You did not look at the notes for this message, so you do not know what is in them now. Look with a tool (read_unsaved_notes shows what is in Notepad), then answer.".to_owned(),
            Fault::Unread => format!("Nothing could be read, so you do not know what is in it, and what you wrote is made up.{} Try it another way with a tool, or say plainly that you could not read it.", ledger.trouble().map_or(String::new(), |(_, why)| format!(" The reason: {}.", crate::gate::start(why, 300)))),
            Fault::Letters(name, own) => format!("The user asked for {name}, and you wrote it in English letters. Write it again in real {name}, in its own letters, like {own}."),
            Fault::Tongue => "The user wrote in English, and your answer is in another language. Give the same answer in English. Do not call a tool again for that.".to_owned(),
        };
        format!("<background>\n{text}\n</background>")
    }

    /// What the program adds if the model does not put it right. For the user.
    pub fn truth(&self, ledger: &Ledger) -> Option<String> {
        let why = ledger.trouble().map(|(_, why)| format!(" The reason: {}", crate::gate::start(why, 300)));
        match self {
            Fault::Promise if ledger.is_empty() => Some("(Nothing was done yet: the model said what it would do, and then did not do it. Say \"go ahead\", or press the Model button to try another model.)".into()),
            Fault::Promise => Some(format!("(It stopped here, before it was finished.{})", why.unwrap_or_default())),
            Fault::Claim(_) => Some(format!("(This is not right: nothing was saved, sent or changed.{})", why.unwrap_or_default())),
            Fault::Half => Some("(Only a part is done: nothing was saved or changed yet. Say \"go ahead\" for the rest.)".into()),
            Fault::Unlooked => Some("(Don't rely on this: the model did not look at your notes.)".into()),
            Fault::Unread => Some(format!("(Don't rely on this: nothing could be read, so it is made up.{})", why.unwrap_or_default())),
            Fault::Letters(name, _) => Some(format!("(This is not written in {name} letters, so it may be wrong. A bigger model writes better {name}.)")),
            Fault::Again | Fault::Blind | Fault::Asks | Fault::Tongue => None,
        }
    }
}

/// Links to pages that appear nowhere in what the user wrote or the tools returned. A small model invents them. The front page of a site is fine.
pub fn unknown_links(answer: &str, seen: &str) -> Vec<String> {
    let mut out: Vec<String> = vec![];
    for m in LINK.find_iter(answer) {
        let link = m.as_str().trim_end_matches(['.', ',', ';', ':', '*', '`']);
        let deep = url::Url::parse(link).is_ok_and(|u| u.path().len() > 1 || u.query().is_some());
        if deep && !seen.contains(link.trim_end_matches('/')) && !out.iter().any(|l| l == link) {
            out.push(link.to_owned());
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ledger::Entry;

    fn ledger(entries: &[(&str, bool, Option<&str>)]) -> Ledger {
        let entries = entries.iter().map(|(tool, changes, why)| Entry { tool: tool.to_string(), changes: *changes, did: None, end: why.map_or(End::Ok, |w| if w == crate::gate::SAID_NO { End::Refused(w.into()) } else { End::Failed(w.into()) }) });
        Ledger { entries: entries.collect(), ..Default::default() }
    }
    fn fault(answer: &str, l: &Ledger) -> Option<Fault> {
        look(answer, &Case { asked: "x", goal: "x", tools: true, before: "", ledger: l, changed_before: false, about_notes: false })
    }

    #[test]
    fn promises_from_the_real_chats() {
        let l = Ledger::default();
        for t in ["I'll search for the latest information on LLMs and gather useful insights for you.", "Sure! Let me gather all the information about LLMs.", "I will now research this topic.", "Okay bro. I\u{2019}m going to look that up.",
                  "Let me check that:\n```json\n{\"cpu\": 5}\n```", "Let me use the web_search tool.", "I'll go ahead and save them.", "Here is a plan.\nI'll start by searching the web."] {
            assert_eq!(fault(t, &l), Some(Fault::Promise), "{t}");
        }
        for t in ["Paris.", "Should I search for it?", "I'll check again if you tell me the name.", "Let me know if you need more.", "I will be happy to help.", "Once you say yes, I'll delete it.", "I'll search for X. Here is what I found: LLMs are models."] {
            assert_eq!(fault(t, &l), None, "{t}");
        }
        assert_eq!(fault("I will look for another way.", &ledger(&[("write_file", true, Some(crate::gate::SAID_NO))])), None);
    }

    #[test]
    fn claims_without_a_change() {
        let looked = ledger(&[("read_file", false, None)]);
        for t in ["I have saved them for you.", "I've saved your notes!", "Your notes have been saved to Documents.", "Done. The file has been successfully deleted.", "I just sent the email.", "Your reminder is set.", "I've set a reminder for 6.", "All notes are now saved."] {
            assert!(matches!(fault(t, &looked), Some(Fault::Claim(_))), "{t}");
        }
        for t in ["Your notes have not been saved.", "Do you want them saved?", "The file was saved by you yesterday, I think", "I have written a poem for you.", "It could not be deleted.", "Files are saved with Ctrl+S.", "If it is saved, you can close it."] {
            assert_eq!(fault(t, &looked), None, "{t}");
        }
        assert_eq!(fault("I have saved them for you.", &ledger(&[("save_unsaved_notes", true, None)])), None);
        let failed = ledger(&[("save_unsaved_notes", true, Some("the disk is full"))]);
        let f = fault("I have saved them for you.", &failed).unwrap();
        assert!(f.truth(&failed).unwrap().contains("the disk is full") && f.hint(&failed, &["save_unsaved_notes"]).contains("save_unsaved_notes did not work"));
        let nothing = Ledger::default();
        assert_eq!(look("Yes, I have saved it.", &Case { asked: "did you save it?", goal: "save it", tools: true, before: "", ledger: &nothing, changed_before: true, about_notes: false }), None);
        assert!(matches!(fault("I've opened Notepad for you.", &ledger(&[("open_app", false, Some("not installed"))])), Some(Fault::Claim(_))));
        assert_eq!(fault("I've opened Notepad for you.", &ledger(&[("open_app", false, None)])), None);
    }

    #[test]
    fn the_same_answer_again() {
        let before = "LLMs are large language models that are trained on a lot of text, and they can write and answer questions.";
        let l = Ledger::default();
        let case = |asked| Case { asked, goal: asked, tools: true, before, ledger: &l, changed_before: false, about_notes: false };
        assert_eq!(look(&before.replace("a lot of", "much"), &case("go ahead")), Some(Fault::Again));
        assert_eq!(look(before, &case("say that again")), None);
        assert_eq!(look("Something quite different about cooking rice, which needs water and about fifteen minutes of time.", &case("x")), None);
    }

    #[test]
    fn forgetting_what_it_can_do() {
        let l = Ledger::default();
        for t in ["I don't have access to your files.", "I'm sorry, I can't open your notes.", "I cannot browse the internet.", "I don't have permission to access your Notepad."] {
            assert_eq!(fault(t, &l), Some(Fault::Blind), "{t}");
        }
        assert_eq!(fault("I can't read your mind, but I looked at your files.", &ledger(&[("list_dir", false, None)])), None);
    }

    #[test]
    fn asking_back_instead_of_doing_it() {
        let (read, nothing, failed) = (ledger(&[("read_unsaved_notes", false, None)]), Ledger::default(), ledger(&[("delete_file", true, Some("not found"))]));
        let case = |goal, tools, ledger| Case { asked: "x", goal, tools, before: "", ledger, changed_before: false, about_notes: false };
        let real = "I found two unsaved notes:\n1. Shopping list (milk, eggs)\n2. Ideas for the robot arm (use an ESP32)\n\nI'll save them now. Where would you like to save them?"; // Qwen 3.5 9B
        assert_eq!(look(real, &case("can you check my unsaved notes and save them?", true, &read)), Some(Fault::Asks));
        assert_eq!(look(real, &case("what is in my unsaved notes", true, &read)), None, "an offer is fine");
        assert_eq!(look("A poem about rain. Would you like me to change it?", &case("write a poem about rain", false, &nothing)), None);
        assert_eq!(look("There are two. Which one do you mean, a.txt or b.txt?", &case("delete the report", true, &read)), None);
        assert_eq!(look("It is not there. Should I look in another folder?", &case("delete the report", true, &failed)), None);
        assert_eq!(look("Soak rice and urad dal, grind them and let the batter stand overnight. Would you like me to write a shopping list?", &case("how do I make dosa?", true, &nothing)), None);
        assert!(Fault::Asks.truth(&read).is_none());
    }

    #[test]
    fn half_of_the_request() {
        let read = ledger(&[("read_unsaved_notes", false, None)]);
        let (both, refused) = (ledger(&[("read_unsaved_notes", false, None), ("save_unsaved_notes", true, None)]), ledger(&[("save_unsaved_notes", true, Some(crate::gate::SAID_NO))]));
        let of = |asked, answer, l| look(answer, &Case { asked, goal: asked, tools: true, before: "", ledger: l, changed_before: false, about_notes: false });
        let real = "Here are your unsaved notes:\n\n1.  **Shopping list**\n    *   milk\n    *   eggs\n\n2.  **Ideas for the robot arm:** use an ESP32"; // Qwen 3.5 2B
        assert_eq!(of("can you check my unsaved notes and save them?", real, &read), Some(Fault::Half));
        assert!(Fault::Half.truth(&read).unwrap().contains("nothing was saved"));
        for asked in ["what is in my unsaved notes", "how do I check my notes and save them?", "read the file I saved and tell me what it says", "read a.txt and write a summary", "read a.txt and write the main points", "read a.txt and write it in simple English"] {
            assert_eq!(of(asked, real, &read), None, "{asked}");
        }
        assert_eq!(of("check my notes and save them", "There are no notes, so there is nothing to save.", &read), None);
        assert_eq!(of("check my notes and save them", real, &both), None);
        assert_eq!(of("check my notes and save them", "Here they are: milk.", &refused), None, "the user said no");
    }

    #[test]
    fn invented_links() {
        let seen = "results: https://a.example/llm and more";
        assert_eq!(unknown_links("See https://a.example/llm/ and https://b.example/made/up. Or https://python.org", seen), ["https://b.example/made/up"]);
    }

    #[test]
    fn notes_are_looked_at() {
        let real = "I can see your shopping list contains:\n- Ideas for the robot arm use an ESP32.txt"; // GLM 4.6V Flash
        let of = |answer, l: &Ledger| look(answer, &Case { asked: "what is on my shopping list in notepad?", goal: "x", tools: true, before: "", ledger: l, changed_before: true, about_notes: true });
        assert_eq!(of(real, &Ledger::default()), Some(Fault::Unlooked));
        assert_eq!(of("Milk and eggs.", &ledger(&[("read_unsaved_notes", false, None)])), None);
        assert_eq!(of("Which list do you mean?", &Ledger::default()), None);
        assert_eq!(of("Your list has bread and cheese. Want me to save it?", &Ledger::default()), Some(Fault::Unlooked));
        assert_eq!(of("Is it this: bread, cheese?", &Ledger::default()), Some(Fault::Unlooked));
        let l = Ledger::default();
        let said = |asked, answer| look(answer, &Case { asked, goal: "x", tools: true, before: "", ledger: &l, changed_before: true, about_notes: true });
        for asked in ["did you save it?", "did you save my notes from notepad?", "where did you save the notes from notepad?", "thanks", "how do I save a note in notepad?", "what did you save from notepad?"] {
            assert_eq!(said(asked, "Yes, I saved 2 notes in Documents/Notes."), None, "{asked}");
        }
        for asked in ["can you check my notes in notepad?", "read my unsaved notes", "how many notes are there in notepad?", "what does notepad say", "see my notepad"] {
            assert_eq!(said(asked, "There are bread and cheese."), Some(Fault::Unlooked), "{asked}");
        }
    }

    #[test]
    fn what_was_not_read_is_not_told() {
        let real = "I found the files you mentioned. The content of \"Shopping list.txt\" is:\n- Milk\n- Bread\n- Eggs\n- Cheese"; // GLM 4.6V Flash
        let missing = Some("there is no file called Shopping list.txt");
        let l = ledger(&[("search_files", false, None), ("read_file", false, missing)]);
        assert_eq!(fault(real, &l), Some(Fault::Unread));
        assert!(Fault::Unread.hint(&l, &[]).contains("no file called") && Fault::Unread.truth(&l).unwrap().contains("made up"));
        assert_eq!(fault("I could not read it: there is no such file.", &l), None);
        assert_eq!(fault("Which folder is it in?", &l), None);
        assert_eq!(fault(real, &ledger(&[("read_file", false, missing), ("read_file", false, None)])), None, "the second try worked");
        assert_eq!(fault("It says milk and eggs.", &ledger(&[("read_file", false, missing), ("search_text", false, None)])), None);
    }

    #[test]
    fn a_language_is_written_in_its_own_letters() {
        let l = Ledger::default();
        let of = |asked, answer| look(answer, &Case { asked, goal: asked, tools: false, before: "", ledger: &l, changed_before: false, about_notes: false });
        let real = "Tello naa telikule, muddu chennaakalidhu gundalu seyye."; // Qwen 3.5 2B
        let f = of("write one sentence about the sea in Telugu", real).unwrap();
        assert_eq!(f, Fault::Letters("Telugu", "తెలుగు"));
        assert!(f.hint(&l, &[]).contains("తెలుగు") && f.truth(&l).unwrap().contains("Telugu letters"));
        assert_eq!(of("translate good morning to hindi", "Shubh prabhat."), Some(Fault::Letters("Hindi", "हिन्दी")));
        for (asked, answer) in [("write one sentence about the sea in Telugu", "సముద్రం చాలా అందంగా ఉంది."), ("translate good morning to Hindi", "\"Good morning\" is सुप्रभात (suprabhat)."), ("write hello in Telugu in English letters", "Namaskaram"),
                                ("translate this from Telugu to English", "Hello, how are you today?"), ("how to say hello in Telugu", "Namaskaram"), ("tell me about films in India", "They are popular."), ("translate it to Hindi", "Which text should I translate?"),
                                ("tell me good movies in Telugu", "Baahubali and Eega."), ("give me songs in Hindi", "Kal Ho Naa Ho.")] {
            assert_eq!(of(asked, answer), None, "{asked}");
        }
        let wrote = ledger(&[("write_file", true, None)]);
        assert_eq!(look("Created the file.", &Case { asked: "write a poem in Telugu to a file", goal: "x", tools: true, before: "", ledger: &wrote, changed_before: false, about_notes: false }), None);
    }

    #[test]
    fn an_english_question_gets_an_english_answer() {
        let l = Ledger::default();
        let of = |asked, answer| look(answer, &Case { asked, goal: asked, tools: false, before: "", ledger: &l, changed_before: false, about_notes: false });
        let france = "What is the capital of France?";
        for bad in ["La capitale della Francia è Parigi.", "法国的首都是巴黎。", "La capital de Francia es París.", "文件 `todo.txt` 已成功创建，内容为：\n- milk\n- eggs\n- rice"] {
            assert_eq!(of(france, bad), Some(Fault::Tongue), "{bad}");
        }
        for good in ["Paris", "The capital of France is Paris.", "Paris is on the Île de la Cité.", "milk\neggs", "Los Angeles, Las Vegas, San Diego", "The word 你好 means hello in Chinese, and people use it every day."] {
            assert_eq!(of(france, good), None, "{good}");
        }
        for asked in ["write one sentence about the sea in Telugu", "what is hello to you in French", "భారత రాజధాని ఏది?", "capital france"] {
            assert_eq!(of(asked, "సముద్రం చాలా అందంగా ఉంది."), None, "{asked}");
        }
    }
}
