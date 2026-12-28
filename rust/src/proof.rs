//! Whether an answer says where its facts are from, and whether that is true.
//!
//! A small model likes to write [1] after things that page 1 does not say. So the program compares each fact with the page that it names.
//! It can only compare words: names and numbers have to be there, and some of the other words.

use std::collections::HashSet;
use std::sync::LazyLock;

use chrono::Local;
use regex::{Captures, Regex};

/// [1] or [2, 5]
pub static NUMBER: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\[(\d{1,2}(?:\s*,\s*\d{1,2})*)\]").expect("a fixed pattern"));
static WORD: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[\p{L}\p{M}\d]+(?:[.,]\d+)*").expect("a fixed pattern"));

/// "3. " before a point of a list
static POINT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^\s*\d{1,2}[.)]\s").expect("a fixed pattern"));

const STEM: usize = 5;
/// Where a number was taken out. The space before it goes too.
const GONE: &str = "\0";

/// The words of a text.
#[derive(Default)]
struct Set {
    all: HashSet<String>,
    stems: HashSet<String>,
}

/// The words of a page, as a whole and of each two sentences that follow each other.
pub struct Words {
    page: Set,
    near: Vec<Set>,
}

fn plain(word: &str) -> String {
    let w = word.to_lowercase().replace(',', "");
    if w.len() > 3 && w.is_ascii() { w.strip_suffix('s').map(str::to_owned).unwrap_or(w) } else { w }
}

fn stem(word: &str) -> String {
    word.chars().take(STEM).collect()
}

fn digits(word: &str) -> bool {
    word.contains(|c: char| c.is_ascii_digit())
}

impl Set {
    fn of(text: &str) -> Set {
        let all: HashSet<String> = WORD.find_iter(text).map(|w| plain(w.as_str())).collect();
        Set { stems: all.iter().map(|w| stem(w)).collect(), all }
    }

    fn has(&self, word: &str) -> bool {
        let w = plain(word);
        self.all.contains(&w) || !digits(&w) && w.chars().count() >= STEM && self.stems.contains(&stem(&w))
    }

    fn count(&self, words: &[&str]) -> usize {
        words.iter().filter(|w| self.has(w)).count()
    }
}

impl Words {
    pub fn of(text: &str) -> Words {
        let all = sentences(text);
        Words { page: Set::of(text), near: (0..all.len()).map(|i| Set::of(&all[i..all.len().min(i + 2)].concat())).collect() }
    }
}

/// Cut after each end of a sentence. Nothing is lost, and "1." is no sentence.
pub fn sentences(text: &str) -> Vec<&str> {
    let (mut cuts, mut from) = (vec![0], 0);
    let mut it = text.char_indices().peekable();
    while let Some((i, c)) = it.next() {
        let next = it.peek().map(|x| x.1);
        if (c == '\n' || matches!(c, '.' | '!' | '?') && next.is_some_and(char::is_whitespace)) && WORD.find_iter(&text[from..i]).count() > 1 {
            from = i + c.len_utf8();
            cuts.push(from);
        }
    }
    if cuts.len() > 1 && !text[from..].contains(char::is_alphanumeric) {
        cuts.pop(); // only signs are left, which belong to the last one
    }
    cuts.push(text.len());
    cuts.windows(2).map(|c| &text[c[0]..c[1]]).filter(|s| !s.is_empty()).collect()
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

/// Whether the page has the words of this fact somewhere. In another language, only the names and numbers are the same.
fn says(page: &Words, piece: &str, foreign: bool) -> bool {
    let ((hard, soft), page) = (parts(piece), &page.page);
    if page.count(&hard) * 2 < hard.len() {
        return false;
    }
    let latin = piece.chars().filter(|c| c.is_alphabetic()).all(|c| c < '\u{250}');
    let found = page.count(&soft);
    foreign || !latin || soft.len() < 4 || found * 4 >= soft.len() || found >= 2 && found * 8 >= soft.len()
}

/// The page that clearly says this: all names and numbers, and most of the other words, in two sentences.
fn page_of(piece: &str, pages: &[Words]) -> Option<usize> {
    let piece = POINT.replace(piece, "");
    let piece = piece.as_ref();
    let (hard, soft) = parts(piece);
    if hard.len() + soft.len() < 4 {
        return None;
    }
    let best = |p: &Words| p.near.iter().filter(|s| s.count(&hard) == hard.len()).map(|s| s.count(&soft)).max();
    let (n, found) = pages.iter().enumerate().filter_map(|(i, p)| Some((i + 1, best(p)?))).max_by_key(|(i, f)| (*f, usize::MAX - i))?;
    (found * 10 >= soft.len() * 6).then_some(n)
}

/// "128K", "1,000", "3.5" or "GPT4", if no page has it and the user did not say it. Small numbers are everywhere, and this year is no news.
fn made_up(word: &str, pages: &[Words], asked: &Set) -> bool {
    let number: String = word.chars().filter(|c| c.is_ascii_digit() || matches!(c, '.' | ',')).collect();
    let mixed = number.len() < word.len();
    if !digits(word) || !mixed && (number.len() < 3 || number == Local::now().format("%Y").to_string()) {
        return false;
    }
    let (word, number) = (plain(word), plain(&number));
    let mut forms = vec![word.clone()];
    if mixed {
        forms.push(number.clone());
    }
    if word == format!("{number}k") {
        forms.push(format!("{number}000"));
    }
    if let Some(n) = number.strip_suffix("000") {
        forms.push(format!("{n}k"));
    }
    !pages.iter().map(|p| &p.page).chain([asked]).any(|p| forms.iter().any(|f| p.all.contains(f)))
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

/// What the program found out about one line of an answer.
#[derive(Clone, Copy, PartialEq)]
enum Mark {
    Fine,
    /// It says something as a fact that is on none of the pages.
    MadeUp,
}

pub struct Checked {
    lines: Vec<(String, Mark)>,
    /// How many facts have a page.
    pub right: usize,
    /// The facts that no page says, or not the page that was named.
    pub wrong: Vec<String>,
    /// The answer is in another language than the pages, so less can be compared.
    pub foreign: bool,
}

/// "One [1][2][2][5][6]." has more numbers than anyone reads.
fn few(line: &str) -> String {
    static MANY: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?:\[\d+\]){2,}").expect("a pattern"));
    MANY.replace_all(line, |m: &Captures| {
        let mut out: Vec<&str> = vec![];
        for n in m[0].split_inclusive(']') {
            if !out.contains(&n) && out.len() < 3 {
                out.push(n);
            }
        }
        out.concat()
    }).into_owned()
}

impl Checked {
    /// So much is wrong that the model should write it again.
    pub fn bad(&self) -> bool {
        self.wrong.len() >= 2 && self.wrong.len() * 3 >= self.right + self.wrong.len()
    }

    /// Everything, with only the numbers that are true.
    pub fn text(&self) -> String {
        self.lines.iter().map(|l| l.0.as_str()).collect::<Vec<_>>().join("\n")
    }

    /// Without the lines that are made up.
    pub fn true_text(&self) -> String {
        without(self.lines.iter().map(|(l, m)| (l.as_str(), *m == Mark::MadeUp)).collect())
    }
}

/// Compares an answer with the pages. A fact with a number has to be on that page. One without gets the number of the page that says it.
/// asked: what the user wrote.
pub fn check(text: &str, pages: &[Words], asked: &str) -> Checked {
    let asked = Set::of(asked);
    let (mut right, mut wrong, mut unknown) = (0, vec![], false);
    let soft = parts(text).1;
    let foreign = soft.len() >= 12 && soft.iter().filter(|w| pages.iter().any(|p| p.page.has(w))).count() * 4 < soft.len();
    let mut lines = vec![];
    for line in text.lines() {
        let title = heading(line).is_some();
        if title { // about a thing like "GPT-4o" or "Claude 3.5" that is on no page?
            let exact = |w: &str| digits(w) && w.contains(|c: char| !c.is_ascii_digit());
            let named: Vec<&str> = WORD.find_iter(line.trim_start_matches(|c: char| !c.is_alphabetic())).map(|w| w.as_str()).filter(|w| exact(w)).collect();
            let known = |w: &&str| { let n: String = w.chars().filter(|c| c.is_ascii_digit() || *c == '.').collect(); pages.iter().map(|p| &p.page).chain([&asked]).any(|p| p.has(w) || n.len() > 1 && p.has(&n)) };
            unknown = !named.is_empty() && !named.iter().any(known);
        }
        let before = (right, wrong.len());
        let new = if NUMBER.is_match(line) {
            let (mut last, mut piece) = (0, "");
            NUMBER.replace_all(line, |m: &Captures| {
                let at = m.get(0).expect("the whole");
                let words = &line[last..at.start()];
                last = at.end();
                if words.contains(char::is_alphanumeric) {
                    piece = sentence(words);
                }
                let named: Vec<usize> = m[1].split(',').filter_map(|n| n.trim().parse().ok()).filter(|n| (1..=pages.len()).contains(n)).collect();
                if named.is_empty() {
                    return GONE.into();
                }
                let mut good: Vec<usize> = named.into_iter().filter(|n| !unknown && says(&pages[n - 1], piece, foreign)).collect();
                if good.is_empty() && !unknown { // perhaps the right fact with the number of another page
                    let same = |p: &Words| { let hard = parts(piece).0; !hard.is_empty() && p.page.count(&hard) == hard.len() && says(p, piece, foreign) };
                    good.extend(page_of(piece, pages).or_else(|| (1..=pages.len()).find(|n| same(&pages[n - 1]))));
                }
                if good.is_empty() {
                    wrong.push(piece.trim_matches(|c: char| !c.is_alphanumeric()).to_owned());
                    return GONE.into();
                }
                right += 1;
                good.iter().map(|n| format!("[{n}]")).collect::<String>()
            }).replace(&format!(" {GONE}"), "").replace(GONE, "").trim_end().to_owned()
        } else if title || lead(line) {
            line.to_owned()
        } else {
            let all = sentences(line);
            let from: Vec<Option<usize>> = all.iter().map(|s| if unknown { None } else { page_of(s, pages) }).collect();
            let mut out = String::new();
            for (i, s) in all.iter().enumerate() {
                match from[i] {
                    Some(n) => {
                        right += 1;
                        let end = s.trim_end_matches(|c: char| c.is_whitespace() || matches!(c, '.' | '!' | '?' | ';')).len();
                        let number = if from.get(i + 1) == Some(&Some(n)) { String::new() } else { format!(" [{n}]") }; // one is enough for sentences from the same page
                        out += &format!("{}{number}{}", &s[..end], &s[end..]);
                    }
                    None => {
                        let words: Vec<&str> = WORD.find_iter(s).map(|w| w.as_str()).collect();
                        if words.iter().any(|w| made_up(w, pages, &asked)) || unknown && words.len() > 4 {
                            wrong.push(s.trim_matches(|c: char| !c.is_alphanumeric()).to_owned());
                        }
                        out += s;
                    }
                }
            }
            out
        };
        lines.push((few(&new), if wrong.len() > before.1 && right == before.0 { Mark::MadeUp } else { Mark::Fine }));
    }
    Checked { lines, right, wrong, foreign }
}

fn indent(line: &str) -> usize {
    line.len() - line.trim_start().len()
}

/// 1 for the biggest one.
fn heading(line: &str) -> Option<usize> {
    let t = line.trim();
    if t.starts_with('#') { Some(t.chars().take_while(|c| *c == '#').count()) } else { (t.starts_with("**") && t.ends_with("**") && t.len() > 4).then_some(7) }
}

/// "Technical details:" with the points under it.
fn lead(line: &str) -> bool {
    line.trim_end_matches(['*', ' ']).ends_with(':')
}

fn bullet(line: &str) -> bool {
    let t = line.trim_start();
    t.starts_with(['-', '*', '+', '\u{2022}']) && !t.starts_with("**") || t.trim_start_matches(|c: char| c.is_ascii_digit()).starts_with(". ") && t.starts_with(|c: char| c.is_ascii_digit())
}

/// Leaves out the marked lines, and then the headings that have nothing under them any more.
fn without(mut lines: Vec<(&str, bool)>) -> String {
    if lines.iter().all(|l| !l.1) {
        return lines.iter().map(|l| l.0).collect::<Vec<_>>().join("\n");
    }
    let mut below: Option<usize> = None; // the next line that stays: how deep its heading is. Text is deeper than any
    for i in (0..lines.len()).rev() {
        let (line, gone) = lines[i];
        if gone || line.trim().is_empty() {
            continue;
        }
        if let Some(level) = heading(line) {
            lines[i].1 = below.is_none_or(|b| b <= level);
        } else if lead(line) {
            let mine = |l: &str| if bullet(line) { indent(l) > indent(line) } else { bullet(l) };
            let points: Vec<bool> = lines[i + 1..].iter().filter(|l| !l.0.trim().is_empty()).take_while(|l| heading(l.0).is_none() && mine(l.0)).map(|l| l.1).collect();
            lines[i].1 = !points.is_empty() && points.iter().all(|gone| *gone);
        }
        if !lines[i].1 {
            below = Some(heading(line).unwrap_or(99));
        }
    }
    let mut out: Vec<&str> = vec![];
    for (line, _) in lines.iter().filter(|l| !l.1) {
        if !line.trim().is_empty() || out.last().is_some_and(|l| !l.trim().is_empty()) {
            out.push(line);
        }
    }
    out.join("\n").trim_end().to_owned()
}

/// Without the lines that say again what stands above. Small models go in circles when an answer gets long.
pub fn once(text: &str) -> String {
    if text.contains("```") {
        return text.to_owned();
    }
    let mut seen: Vec<HashSet<String>> = vec![];
    without(text.lines().map(|line| {
        if heading(line).is_some() || line.trim_start().starts_with('|') {
            return (line, false);
        }
        let words: HashSet<String> = WORD.find_iter(&NUMBER.replace_all(line, "")).map(|w| plain(w.as_str())).collect();
        if words.len() < 6 {
            return (line, false);
        }
        let again = seen.iter().any(|s| { let both = s.intersection(&words).count(); both * 5 >= (s.len() + words.len() - both) * 4 });
        if !again {
            seen.push(words);
        }
        (line, again)
    }).collect())
}

/// What an answer was about: its headings, or its beginning if it has none.
pub fn topics(text: &str) -> String {
    let all: Vec<String> = text.lines().filter(|l| heading(l).is_some()).map(|l| format!("- {}", l.trim().trim_matches(|c: char| !c.is_alphanumeric() && c != ')'))).filter(|l| l.len() > 4).take(15).collect();
    if all.is_empty() { format!("- {}", crate::gate::start(text, 200)) } else { all.join("\n") }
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
            let c = check(good, &pages(), "");
            assert_eq!((c.text().as_str(), c.wrong.len()), (good, 0), "{:?}", c.wrong);
        }
        assert_eq!(check("Adapted with LoRA [1]. Text [1, 2].", &pages(), "").text(), "Adapted with LoRA [2]. Text [1][2].", "the number of the right page");
    }

    #[test]
    fn made_up_ones_lose_them() {
        // From a real answer of a small model. Page 1 says nothing about any of this.
        let c = check("#### **2. Claude 3.5 Sonnet (Anthropic)**\n*   **Release Date:** Late 2024 (Available in 2026).\n*   **Code Execution:** Highly advanced at writing, debugging, and executing complex code in multiple programming languages. [1]\n\
                       *   **Learning:** It learns from text and has billions of parameters. [1]\n\n### Costs\n*   Hallucination and cost are problems. [3]\nGoogle has 500 million users [1]. Nothing [9].", &pages(), "");
        assert_eq!((c.right, c.wrong.len()), (1, 4), "{:?}", c.wrong);
        assert!(c.bad() && c.text().contains("languages.\n") && c.text().contains("problems. [3]") && c.text().ends_with("users. Nothing."), "{}", c.text());
        assert_eq!(c.true_text(), "### Costs\n*   Hallucination and cost are problems. [3]");
        assert!(!check("One fact about the moon landing of 1969 [1]. LLMs learn from text [1]. LoRA needs little memory [2]. Cost is a problem [3].", &pages(), "").bad());
    }

    #[test]
    fn facts_without_a_number_are_looked_up() {
        let text = "Language models learn from text and have billions of parameters.\n1. LoRA needs little memory, and it was released as version 1.101.0.\nBuild a small tool first.\n- Try it with 50 examples.";
        let c = check(text, &pages(), "");
        assert_eq!(c.text(), "Language models learn from text and have billions of parameters [1].\n1. LoRA needs little memory, and it was released as version 1.101.0 [2].\nBuild a small tool first.\n- Try it with 50 examples.");
        assert_eq!((c.right, c.wrong.len()), (2, 0));

        // From a real answer of a small model that wrote from memory.
        let c = check("Here is an overview.\n### **4. Gemma 2 (2B)**\n*   **Primary Strength:** Very low memory footprint on a single consumer GPU.\n*   **Technical Specs:**\n    *   **Context Window:** 512 tokens.\n    *   **Window of the next one:** Supports up to 128K tokens.\n\
                       ### What you can do\nBuild a small tool with LoRA.", &pages(), "");
        assert_eq!((c.right, c.wrong.len()), (0, 3), "{:?}", c.wrong);
        assert_eq!(c.true_text(), "Here is an overview.\n### What you can do\nBuild a small tool with LoRA.");
        let asked = Set::of("best phone under 20000, or 30k");
        for (word, want) in [("1969", true), ("16", false), ("1000", false), ("1K", false), (&Local::now().format("%Y").to_string(), false), ("20,000", false), ("20K", false), ("30,000", false), ("40,000", true), ("128K", true)] {
            assert_eq!(made_up(word, &pages(), &asked), want, "{word}");
        }
        assert_eq!(topics("# A big one\ntext\n**Costs of it**\n- x"), "- A big one\n- Costs of it");
        assert_eq!(sentences("1. Go there. It is **good.** e.g. now!"), ["1. Go there.", " It is **good.** e.g.", " now!"]);
    }

    fn whole_pages() -> Vec<Words> {
        let list: serde_json::Value = serde_json::from_str(include_str!("../tests/pages.json")).unwrap();
        list.as_array().unwrap().iter().map(|p| Words::of(&format!("{} {}", p["title"], p["text"].as_str().unwrap()))).collect()
    }

    /// Both are from Qwen 3.5 2B, about the pages in tests/pages.json. The first one read them, the second one wrote from memory.
    #[test]
    fn real_answers() {
        let pages = whole_pages();
        let good = check("### **Training and Optimization**\nFine-tuning adapts a model to a specific task. **Full fine-tuning** changes all parameters and requires several big graphics cards, whereas **LoRA** and **QLoRA** train only small extra matrices, needing less memory. \
**QLoRA** specifically loads the model in **4 bits**, allowing a 7 billion parameter model to be adapted on a single card with **8 to 12 GB** of memory [3].\n### **Local Deployment**\nOpen models like Qwen, Llama, Gemma, and Mistral can run on normal computers using tools like **llama.cpp** and formats like **.gguf**. \
Quantization stores parameters with **4 bits** instead of 16, making a 9 billion parameter model about **four times smaller** and costing little quality.\n### **Costs and Hardware**\nTraining a leading model costs **tens to hundreds of millions of dollars**, mostly for graphics cards and electricity. \
Running a model costs money for every token, with output tokens costing **three to five times more** than input tokens.\n### **Language Support**\nA major limitation is the **tokenizer**: a sentence in Telugu often needs **three to six times more tokens** than the same sentence in English, which makes it slower and more expensive [9].\n\
### **Next Steps and Product Ideas**\nIf you are building a product, start with a finished model and good instructions. Before building, collect **fifty real tasks with correct answers** to use as a test set after every change [10].", &pages, "");
        println!("{}\n{} right, {:?}", good.text(), good.right, good.wrong);
        assert!(good.wrong.is_empty() && good.right >= 6);

        let memory = check("### **1. Qwen (Qwen2.5)**\n*   **Primary Strength:** Exceptional performance across a wide range of tasks, including complex reasoning, code generation, and multilingual support.\n*   **Technical Specs:**\n    *   **Parameters:** 250 billion (Qwen2.5-72B) or 100 billion (Qwen2.5-72B-Instruct).\n\
    *   **Context Window:** Supports up to 128K tokens.\n### **2. Llama 3.1 (8B)**\n*   **Weaknesses:** Smaller parameter count (8 billion) limits its ability to handle complex multi-step reasoning tasks compared to larger models.\n*   **Technical Specs:**\n    *   **Parameters:** 8 billion [3].\n\
    *   **Context Window:** Supports up to 256K tokens.\n    *   **Training:** Trained on a large dataset of high-quality text [8].\n### **4. Gemma 2 (2B)**\n*   **Weaknesses:** Extremely limited context window (512 tokens) and poor performance on long documents or complex logic.\n\
### **What You Can Do Next**\n*   **Mitigate Hallucinations:** Implement a verification step where the system checks the answers of the model.", &pages, "");
        println!("{}\n{} right, {:#?}\n-----\n{}", memory.text(), memory.right, memory.wrong, memory.true_text());
        assert!(memory.bad() && memory.right == 0 && !["250", "128K", "256K", "512", "Llama"].iter().any(|w| memory.true_text().contains(w)));
    }

    #[test]
    fn answers_in_another_language() {
        let spanish = "Los modelos de lenguaje aprenden primero prediciendo palabras en muchos textos [1]. Despues reciben ejemplos de conversaciones para seguir instrucciones [1]. Google tiene quinientos millones de usuarios nuevos cada semana [2].";
        let c = check(spanish, &whole_pages(), "");
        assert!(c.foreign && c.wrong.len() <= 1, "{:?}", c.wrong);
        assert!(!check("Large models are changing quickly, and companies everywhere are spending money on training language models with graphics cards for many different tasks.", &whole_pages(), "").foreign);
        assert_eq!((few("One [1][2][2][5][6]. Two [3]."), few("a[0] b [1, 2]")), ("One [1][2][5]. Two [3].".to_owned(), "a[0] b [1, 2]".to_owned()));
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