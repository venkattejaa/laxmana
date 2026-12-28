//! Whether an answer says where its facts are from, and whether that is true.
//!
//! A small model likes to write [1] after things that page 1 does not say. So the program compares each fact with the page that it names.
//! It can only compare words: names and numbers have to be there, and some of the other words.

use std::collections::HashSet;
use std::sync::LazyLock;

use regex::{Captures, Regex};

/// [1] or [2, 5]
pub static NUMBER: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\[(\d{1,2}(?:\s*,\s*\d{1,2})*)\]").expect("a fixed pattern"));
static WORD: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[\p{L}\p{M}\d]+(?:[.,]\d+)*").expect("a fixed pattern"));

const STEM: usize = 5;
/// Where a number was taken out. The space before it goes too.
const GONE: &str = "\0";

/// The words of a page.
pub struct Words {
    all: HashSet<String>,
    stems: HashSet<String>,
}

fn plain(word: &str) -> String {
    let w = word.to_lowercase().replace(',', "");
    if w.len() > 3 && w.is_ascii() { w.strip_suffix('s').map(str::to_owned).unwrap_or(w) } else { w }
}

fn stem(word: &str) -> String {
    word.chars().take(STEM).collect()
}

impl Words {
    pub fn of(text: &str) -> Words {
        let all: HashSet<String> = WORD.find_iter(text).map(|w| plain(w.as_str())).collect();
        Words { stems: all.iter().map(|w| stem(w)).collect(), all }
    }

    fn has(&self, word: &str) -> bool {
        let w = plain(word);
        self.all.contains(&w) || !w.contains(|c: char| c.is_ascii_digit()) && w.chars().count() >= STEM && self.stems.contains(&stem(&w))
    }

    fn count(&self, words: &[&str]) -> usize {
        words.iter().filter(|w| self.has(w)).count()
    }
}

/// The names and numbers of a text, and its other longer words.
fn parts(text: &str) -> (Vec<&str>, Vec<&str>) {
    let (mut hard, mut soft, mut begins) = (vec![], vec![], true);
    let mut last = 0;
    for m in WORD.find_iter(text) {
        begins |= text[last..m.start()].contains(['.', ':', '!', '?', '*', '#', '"', '(']);
        last = m.end();
        let w = m.as_str();
        let inside = w.chars().skip(1).any(char::is_uppercase);
        if w.contains(|c: char| c.is_ascii_digit()) || inside || !begins && w.starts_with(char::is_uppercase) {
            hard.push(w);
        } else if w.chars().count() >= STEM {
            soft.push(w);
        }
        begins = false;
    }
    (hard, soft)
}

fn says(page: &Words, piece: &str) -> bool {
    let (hard, soft) = parts(piece);
    if page.count(&hard) * 2 < hard.len() {
        return false;
    }
    let latin = piece.chars().filter(|c| c.is_alphabetic()).all(|c| c < '\u{250}'); // an answer in Telugu has only names and numbers in common
    let found = page.count(&soft);
    !latin || soft.len() < 4 || found * 4 >= soft.len() || found >= 2 && found * 8 >= soft.len()
}

/// The words that a number stands for: the sentence before it.
fn sentence(text: &str) -> &str {
    let t = text.trim_end_matches(|c: char| !c.is_alphanumeric() && c != ')' && c != '%');
    let from = t.rmatch_indices(['.', '!', '?']).map(|(i, _)| i + 1).find(|i| t[*i..].starts_with(' '));
    match from {
        Some(i) if WORD.find_iter(&t[i..]).count() > 2 => &t[i..],
        _ => t,
    }
}

pub struct Checked {
    /// With only the numbers that are true.
    pub text: String,
    pub right: usize,
    /// The facts whose page does not say them.
    pub wrong: Vec<String>,
}

impl Checked {
    /// So much is wrong that the model should write it again.
    pub fn bad(&self) -> bool {
        self.wrong.len() >= 2 && self.wrong.len() * 3 >= self.right + self.wrong.len()
    }
}

/// Compares every fact that has a number with the page of that number.
pub fn check(text: &str, pages: &[Words]) -> Checked {
    let (mut right, mut wrong, mut unknown) = (0, vec![], false);
    let mut lines: Vec<String> = vec![];
    for line in text.lines() {
        let heading = line.trim_start().starts_with('#') || line.trim().starts_with("**") && line.trim().ends_with("**");
        if heading { // about a thing like "GPT-4o" or "Claude 3.5" that is on no page?
            let name = line.trim_start_matches(|c: char| !c.is_alphabetic());
            let (hard, soft) = parts(name);
            let named = hard.iter().any(|w| w.contains(|c: char| c.is_ascii_digit()) && !w.chars().all(|c| c.is_ascii_digit()));
            let words: Vec<&str> = hard.into_iter().chain(soft).filter(|w| w.contains(char::is_alphabetic)).collect();
            unknown = named && pages.iter().all(|p| p.count(&words) == 0);
        }
        let (mut last, mut piece) = (0, "");
        let new = NUMBER.replace_all(line, |m: &Captures| {
            let at = m.get(0).expect("the whole");
            let before = &line[last..at.start()];
            last = at.end();
            if before.contains(char::is_alphanumeric) {
                piece = sentence(before);
            }
            let named: Vec<usize> = m[1].split(',').filter_map(|n| n.trim().parse().ok()).filter(|n| (1..=pages.len()).contains(n)).collect();
            if named.is_empty() {
                return GONE.into();
            }
            let mut good: Vec<usize> = named.into_iter().filter(|n| !unknown && says(&pages[n - 1], piece)).collect();
            if good.is_empty() && !unknown && !parts(piece).0.is_empty() { // the right fact with the number of another page
                good.extend((1..=pages.len()).find(|n| { let p = &pages[n - 1]; let hard = parts(piece).0; p.count(&hard) == hard.len() && says(p, piece) }));
            }
            if good.is_empty() {
                wrong.push(piece.trim_matches(|c: char| !c.is_alphanumeric()).to_owned());
                return GONE.into();
            }
            right += 1;
            good.iter().map(|n| format!("[{n}]")).collect::<String>()
        });
        lines.push(new.replace(&format!(" {GONE}"), "").replace(GONE, "").trim_end().to_owned());
    }
    Checked { text: lines.join("\n"), right, wrong }
}

/// Without the lines that say again what stands above. Small models go in circles when an answer gets long.
pub fn once(text: &str) -> String {
    if text.contains("```") {
        return text.to_owned();
    }
    let heading = |l: &str| l.trim_start().starts_with('#');
    let (mut seen, mut out): (Vec<HashSet<String>>, Vec<&str>) = (vec![], vec![]);
    let mut dropped = false;
    for line in text.lines() {
        let words: HashSet<String> = if heading(line) || line.trim_start().starts_with('|') { HashSet::new() } else { WORD.find_iter(&NUMBER.replace_all(line, "")).map(|w| plain(w.as_str())).collect() };
        if words.len() >= 6 {
            if seen.iter().any(|s| { let both = s.intersection(&words).count(); both * 5 >= (s.len() + words.len() - both) * 4 }) {
                dropped = true;
                continue;
            }
            seen.push(words);
        }
        if dropped && heading(line) { // the one before it has lost all its lines
            while out.last().is_some_and(|l| l.trim().is_empty()) {
                out.pop();
            }
            if out.last().is_some_and(|l| heading(l)) && level(line) <= level(out[out.len() - 1]) {
                out.pop();
            }
        }
        dropped &= !heading(line);
        out.push(line);
    }
    while dropped && out.last().is_some_and(|l| heading(l) || l.trim().is_empty()) {
        out.pop();
    }
    out.join("\n")
}

fn level(line: &str) -> usize {
    line.trim_start().chars().take_while(|c| *c == '#').count()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pages() -> Vec<Words> {
        ["LLMs learn from text and have billions of parameters.", "They can be adapted with fine-tuning. LoRA needs little memory. Released on 2026-12-24 as version 1.101.0.",
         "The main problems are hallucination and cost. 1,000 users were asked in Hyderabad."].map(Words::of).into()
    }

    #[test]
    fn true_facts_keep_their_numbers() {
        for good in ["Large language models learn from text and possess billions of parameters [1].",
                     "They can be customized for specific tasks through fine-tuning, a process where techniques like LoRA allow for adaptation with minimal memory requirements [2].",
                     "The primary obstacles to widespread deployment are the tendency to hallucinate (generate incorrect information) and the significant costs associated with running these models [3].",
                     "Version 1.101.0 came out on December 24, 2026 [2].", "A study with 1000 users in Hyderabad [3].", "**Cost:** A problem. [3]", "LoRA కి తక్కువ మెమరీ చాలు [2].", "It is new [1]."] {
            let c = check(good, &pages());
            assert_eq!((c.text.as_str(), c.wrong.len()), (good, 0), "{:?}", c.wrong);
        }
        assert_eq!(check("Adapted with LoRA [1]. Text [1, 2].", &pages()).text, "Adapted with LoRA [2]. Text [1][2].", "the number of the right page");
    }

    #[test]
    fn made_up_ones_lose_them() {
        // From a real answer of a small model. Page 1 says nothing about any of this.
        let c = check("#### **2. Claude 3.5 Sonnet (Anthropic)**\n*   **Release Date:** Late 2024 (Available in 2026).\n*   **Code Execution:** Highly advanced at writing, debugging, and executing complex code in multiple programming languages. [1]\n\
                       *   **Learning:** It learns from text and has billions of parameters. [1]\n\n### Costs\n*   Hallucination and cost are problems. [3]\nGoogle has 500 million users [1]. Nothing [9].", &pages());
        assert_eq!((c.right, c.wrong.len()), (1, 3), "{:?}", c.wrong);
        assert!(c.bad() && c.text.contains("languages.\n") && c.text.contains("problems. [3]") && c.text.ends_with("users. Nothing."), "{}", c.text);
        assert!(!check("One fact about the moon landing of 1969 [1]. LLMs learn from text [1]. LoRA needs little memory [2]. Cost is a problem [3].", &pages()).bad());
    }

    #[test]
    fn nothing_is_said_twice() {
        let t = "## Risks\n- LLMs are susceptible to sensitive information disclosure, where systems expose data [1].\n- Short.\n- Short.\n## Safety\n- LLMs are susceptible to sensitive information disclosure, where systems expose data [2].\n## Next\nBuild a small tool.";
        assert_eq!(once(t), "## Risks\n- LLMs are susceptible to sensitive information disclosure, where systems expose data [1].\n- Short.\n- Short.\n## Next\nBuild a small tool.");
        let table = "| a very long row with many words in it |\n| a very long row with many words in it |";
        assert_eq!(once(table), table);
        assert_eq!(once("# A\n\n## B\ntext"), "# A\n\n## B\ntext");
    }
}