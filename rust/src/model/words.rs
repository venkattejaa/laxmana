//! Reads the answers of models: thoughts are taken out, and tool calls that a model wrote as text are found.

use std::sync::LazyLock;

use regex::Regex;
use serde_json::{Map, Value, json};

use super::{Call, Reply};

fn re(p: &str) -> Regex {
    Regex::new(p).expect("a fixed pattern")
}

static THOUGHT: LazyLock<Regex> = LazyLock::new(|| re(r"(?s)<think(?:ing)?>.*?(?:</think(?:ing)?>|\z)"));
static CALL: LazyLock<Regex> = LazyLock::new(|| re(r"(?s)<\|?tool_call\|?>\s*(.*?)\s*(?:</?\|?/?tool_call\|?>|\z)"));
static GLM: LazyLock<Regex> = LazyLock::new(|| re(r"(?s)<arg_key>\s*(.*?)\s*</arg_key>\s*<arg_value>(.*?)(?:</arg_value>|\z)"));
static FUNCTION: LazyLock<Regex> = LazyLock::new(|| re(r"(?s)<function=([\w.\-]+)>(.*?)(?:</function>|\z)"));
static PARAMETER: LazyLock<Regex> = LazyLock::new(|| re(r"(?s)<parameter=([\w.\-]+)>\n?(.*?)\n?(?:</parameter>|\z)"));
static FENCE: LazyLock<Regex> = LazyLock::new(|| re(r"(?s)\A```(?:json|tool_call|tool_code)?\s*(.*?)\s*```\z"));
/// What a model writes to end its turn, if a server lets it through.
static MARKS: LazyLock<Regex> = LazyLock::new(|| re(r"<\|(?:im_end|im_start|endoftext|end|eot_id|observation|user|assistant|return|end_of_turn)\|>.*\z|\[/?(?:INST|TOOL_CALLS)\]"));

/// The text without thoughts and without marks that are not for people.
pub fn plain(text: &str) -> String {
    let text = THOUGHT.replace_all(text, "");
    // Some templates open the thought themselves, so only its end is there.
    let text = text.rsplit_once("</think>").map_or(text.as_ref(), |(_, after)| after);
    MARKS.replace(text, "").trim().to_owned()
}

/// What may be shown while an answer is written: nothing that could still become a tool call.
pub fn so_far(text: &str) -> String {
    let text = plain(text);
    let cut = ["<tool_call", "<|tool_call", "<function=", "<think", "<|"].iter().filter_map(|m| text.find(m)).min().unwrap_or(text.len());
    let mut text = &text[..cut];
    // The start of such a mark at the very end: "<tool_c".
    if let Some(i) = text.rfind('<').filter(|i| text.len() - i < 14 && !text[*i..].contains([' ', '>'])) {
        text = &text[..i];
    }
    let text = text.trim_end();
    if text.starts_with('{') || text.starts_with("```json") || text.starts_with("[{") { String::new() } else { text.to_owned() }
}

fn one(v: &Value) -> Option<Call> {
    let v = v.get("function").filter(|f| f.is_object()).unwrap_or(v);
    let name = v["name"].as_str().filter(|n| !n.is_empty())?;
    let args = ["arguments", "parameters", "args"].iter().find_map(|k| v.get(*k)).cloned().unwrap_or(json!({}));
    Some(Call { name: name.to_owned(), args: arguments(args) })
}

/// Arguments come as an object or as text with an object in it. Text that can't be read stays as it is, and the gate says so.
pub fn arguments(v: Value) -> Value {
    match v {
        Value::String(s) if s.trim().is_empty() => json!({}),
        Value::String(s) => serde_json::from_str::<Value>(&s).ok().or_else(|| serde_json::from_str(&closed(&s)).ok()).unwrap_or(Value::String(s)),
        Value::Null => json!({}),
        other => other,
    }
}

/// Small models forget the last brackets, and write line breaks as they are.
fn closed(text: &str) -> String {
    let (mut open, mut quoted, mut escaped, mut out) = (vec![], false, false, String::new());
    for c in text.trim().chars() {
        if quoted {
            match c {
                '\n' => { out.push_str("\\n"); escaped = false; continue }
                '\t' => { out.push_str("\\t"); escaped = false; continue }
                '\r' => continue,
                '"' if !escaped => quoted = false,
                _ => {}
            }
            escaped = c == '\\' && !escaped;
        } else {
            match c {
                '"' => quoted = true,
                '{' => open.push('}'),
                '[' => open.push(']'),
                '}' | ']' => { open.pop(); }
                _ => {}
            }
        }
        out.push(c);
    }
    if quoted {
        out.push('"');
    }
    out.extend(open.into_iter().rev());
    out
}

fn from_json(text: &str) -> Vec<Call> {
    let Some(v) = serde_json::from_str::<Value>(text).ok().or_else(|| serde_json::from_str(&closed(text)).ok()) else { return vec![] };
    match &v {
        Value::Array(a) => a.iter().filter_map(one).collect(),
        v => one(v).into_iter().collect(),
    }
}

/// Finds calls that are written into the text. known: only names of real tools count when there is no clear mark.
pub fn calls_in(text: &str, known: &[&str]) -> Reply {
    let text = plain(text);
    let mut calls = vec![];
    for m in CALL.captures_iter(&text) {
        let inside = &m[1];
        if inside.starts_with(['{', '[']) {
            calls.extend(from_json(inside));
        } else if let Some(f) = FUNCTION.captures(inside) {
            calls.push(function(&f));
        } else {
            let name: String = inside.trim_start().chars().take_while(|c| c.is_alphanumeric() || "_-.".contains(*c)).collect();
            let args: Map<String, Value> = GLM.captures_iter(inside).map(|a| (a[1].to_owned(), Value::String(a[2].to_owned()))).collect();
            if !name.is_empty() {
                calls.push(Call { name, args: Value::Object(args) });
            }
        }
    }
    let mut rest = CALL.replace_all(&text, "").trim().to_owned();
    if calls.is_empty() {
        calls.extend(FUNCTION.captures_iter(&rest).map(|f| function(&f)));
        rest = FUNCTION.replace_all(&rest, "").trim().to_owned();
    }
    if calls.is_empty() {
        let bare = FENCE.captures(&rest).map_or(rest.as_str(), |m| m.get(1).map_or("", |x| x.as_str()));
        if bare.starts_with(['{', '[']) {
            let found = from_json(bare);
            if !found.is_empty() && found.iter().all(|c| known.contains(&c.name.as_str())) {
                return Reply { text: String::new(), calls: found };
            }
        }
    }
    Reply { text: rest, calls }
}

fn function(m: &regex::Captures) -> Call {
    let args: Map<String, Value> = PARAMETER.captures_iter(&m[2]).map(|p| (p[1].to_owned(), Value::String(p[2].to_owned()))).collect();
    Call { name: m[1].to_owned(), args: Value::Object(args) }
}

/// Whether the end of a text is the same thing again and again. Then a small model would go on like this until its room is used up.
pub fn repeats(text: &str) -> bool {
    let end: Vec<char> = text.chars().rev().take(1600).collect();
    if end.len() < 400 {
        return false;
    }
    (1..=200).any(|n| {
        let times = (240 / n).max(4); // so a line of dashes or a table is not enough
        let need = n * times;
        need <= end.len() && !end[..n].iter().all(|c| "-=_ *.|#~\n".contains(*c)) && end[..need].iter().zip(&end[n..need]).all(|(a, b)| a == b)
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn calls_in_every_dialect() {
        let want = vec![Call { name: "read_file".into(), args: json!({"path": "a.txt"}) }];
        for text in [
            r#"<tool_call>{"name": "read_file", "arguments": {"path": "a.txt"}}</tool_call>"#,
            r#"<think>hm</think><tool_call>{"name": "read_file", "arguments": "{\"path\": \"a.txt\"}"}</tool_call><|im_end|>"#,
            "<tool_call>read_file\n<arg_key>path</arg_key>\n<arg_value>a.txt</arg_value>\n</tool_call>",
            "<tool_call>\n<function=read_file>\n<parameter=path>\na.txt\n</parameter>\n</function>\n</tool_call>",
            "<function=read_file><parameter=path>a.txt</parameter></function>",
            r#"{"name": "read_file", "parameters": {"path": "a.txt"}}"#,
            "```json\n{\"name\": \"read_file\", \"arguments\": {\"path\": \"a.txt\"}}\n```",
            r#"[{"name": "read_file", "arguments": {"path": "a.txt"}}]"#,
            r#"<tool_call>{"name": "read_file", "arguments": {"path": "a.txt"}"#,
        ] {
            assert_eq!(calls_in(text, &["read_file"]).calls, want, "{text}");
        }
        assert_eq!(calls_in("Let me look.\n<tool_call>{\"name\": \"x\"}</tool_call>", &[]).text, "Let me look.");
        for text in [r#"{"name": "Teja", "age": 5}"#, "Use {\"name\": \"read_file\"} like this", "{", "plain"] {
            let r = calls_in(text, &["read_file"]);
            assert!(r.calls.is_empty() && r.text == text, "{text}: {r:?}");
        }
    }

    #[test]
    fn a_draft_never_shows_half_a_call() {
        assert_eq!(so_far("I look now. <tool_c"), "I look now.");
        assert_eq!(so_far("I look now.\n<tool_call>{\"na"), "I look now.");
        assert_eq!(so_far("<think>secret pl"), "");
        assert_eq!(so_far("a < b and c"), "a < b and c");
        assert_eq!(so_far("{\"name\": \"rea"), "");
        assert_eq!(so_far("thought</think>Hello"), "Hello");
    }

    #[test]
    fn going_round_in_circles() {
        assert!(repeats(&"I will search. ".repeat(40)));
        assert!(repeats(&format!("Start. {}", "ab\n".repeat(300))));
        assert!(!repeats(&"-".repeat(900)) && !repeats("short") && !repeats(&(0..400).map(|i| format!("{i}, ")).collect::<String>()));
        assert!(!repeats(&(0..60).map(|i| format!("| row {i} | value {} |\n", i * 7)).collect::<String>()));
    }

    #[test]
    fn arguments_with_small_mistakes() {
        assert_eq!(arguments(json!("{\"a\": \"x\ny\", \"b\": [1, 2")), json!({"a": "x\ny", "b": [1, 2]}));
        assert_eq!(arguments(json!("")), json!({}));
        assert_eq!(arguments(json!("nonsense")), json!("nonsense"));
    }
}
