//! Makes a chat fit into the room a model has, and into the form that strict servers want.

use base64::Engine;
use serde_json::{Value, json};

use super::{Message, Role};
use crate::gate::{end, start};

const GAP: &str = "\n...[shortened to save space]...\n";
const OLD_RESULT: usize = 300;

/// A careful guess at the number of tokens: a third of the bytes, so that Telugu and other scripts are not underestimated, but a whole one
/// for every digit and the mark after it. Measured with Qwen and Nemotron: a table of numbers takes three times what its bytes suggest.
pub fn tokens(text: &str) -> usize {
    let (mut digits, mut last) = (0, false);
    for c in text.chars() {
        let digit = c.is_ascii_digit();
        digits += usize::from(digit || (last && ".,:/-".contains(c)));
        last = digit;
    }
    (text.len() + 2 * digits) / 3
}

fn size(m: &Message) -> usize {
    let calls: usize = m.calls.iter().map(|c| tokens(&c.name) + tokens(&c.args.to_string()) + 20).sum();
    6 + tokens(&m.text) + calls + m.pictures.iter().map(|p| p.tokens).sum::<usize>()
}

pub fn total(messages: &[Message]) -> usize {
    messages.iter().map(size).sum()
}

fn cut(text: &mut String, most: usize) {
    let n = text.chars().count();
    if n > most + GAP.len() {
        *text = format!("{}{GAP}{}", start(text, most / 2), end(text, most / 2));
    }
}

/// Results and arguments of tools only. Never the user's words.
fn shorten(m: &mut Message, most: usize) {
    if m.role == Role::Tool {
        cut(&mut m.text, most);
    }
    for c in &mut m.calls {
        for v in c.args.as_object_mut().into_iter().flat_map(|o| o.values_mut()) {
            if let Value::String(s) = v {
                cut(s, most);
            }
        }
    }
}

/// What the user wrote in messages that no longer fit, as one short message. The newest matter most.
fn earlier(said: &[String], most: usize) -> Option<Message> {
    let (mut lines, mut left) = (vec![], most);
    for text in said.iter().rev() {
        let mut line = text.split_whitespace().collect::<Vec<_>>().join(" ");
        cut(&mut line, 300);
        let n = tokens(&line) + 2;
        if n > left {
            break;
        }
        left -= n;
        lines.push(format!("- {line}"));
    }
    lines.reverse();
    (!lines.is_empty()).then(|| Message::user(format!(
        "(My older messages in this chat, shortened. They were dealt with at the time, so don't do or answer them again. Wishes and rules in them still count.)\n{}\n(End of my older messages.)",
        lines.join("\n"))))
}

/// A copy of at most about `room` tokens. messages[0] is the system message, and `turn` is where the message that is answered now begins.
pub fn fit(messages: &[Message], turn: usize, room: usize) -> Vec<Message> {
    let mut out = messages.to_vec();
    let mut turn = turn.clamp(1, out.len().max(1));
    if total(&out) <= room {
        return out;
    }
    let newest = out.iter().rposition(|m| !m.calls.is_empty()).unwrap_or(out.len()).max(turn);
    for i in turn..newest { // old results of this turn first
        shorten(&mut out[i], OLD_RESULT);
        if total(&out) <= room {
            return out;
        }
    }
    let (mut said, most) = (vec![], (room / 8).min(2000));
    let mut note: Option<Message> = None;
    while turn > 1 && total(&out) + note.as_ref().map_or(0, size) > room { // then the oldest messages of the chat
        let gone = out.remove(1);
        turn -= 1;
        if gone.role == Role::User {
            said.push(gone.text);
            note = earlier(&said, most);
        }
        while turn > 1 && out[1].role == Role::Tool { // a result without its call means nothing
            out.remove(1);
            turn -= 1;
        }
    }
    if let Some(note) = note {
        out.insert(1, note);
        turn += 1;
    }
    for most in [6000, 2000, OLD_RESULT, 80] { // then the newest results
        for i in turn..out.len() {
            if total(&out) <= room {
                return out;
            }
            shorten(&mut out[i], most);
        }
    }
    out
}

/// The messages as OpenAI's protocol has them, and in an order that every chat template takes: the user speaks first, nobody speaks twice in
/// a row, and every call has its own id. pictures: how many of the newest pictures may go along.
pub fn wire(messages: &[Message], mut pictures: usize) -> Vec<Value> {
    let mut keep: Vec<usize> = vec![0; messages.len()];
    for (i, m) in messages.iter().enumerate().rev() {
        keep[i] = m.pictures.len().min(pictures);
        pictures -= keep[i];
    }
    let (mut out, mut ids, mut number): (Vec<Value>, Vec<String>, usize) = (vec![], vec![], 0);
    for (m, keep) in messages.iter().zip(keep) {
        let mut text = m.text.clone();
        let role = match m.role {
            Role::System => "system",
            Role::User => "user",
            Role::Assistant => "assistant",
            Role::Tool => {
                let id = if ids.is_empty() { "call00000".into() } else { ids.remove(0) };
                out.push(json!({"role": "tool", "tool_call_id": id, "content": text}));
                continue;
            }
        };
        if role == "assistant" && text.trim().is_empty() && m.calls.is_empty() {
            continue;
        }
        if role == "assistant" && out.last().is_some_and(|l| l["role"] == "system") {
            out.push(json!({"role": "user", "content": "(Earlier messages are not shown.)"}));
        }
        let gone = m.pictures.len() - keep;
        if gone > 0 {
            text = format!("{text}\n\n(Sent with {gone} pictures that you can't see any more: {})", m.pictures[..gone].iter().take(5).map(|p| p.label.as_str()).collect::<Vec<_>>().join(", "));
        }
        let mut content = json!(text);
        if keep > 0 {
            let mut parts = vec![json!({"type": "text", "text": text})];
            for p in &m.pictures[gone..] {
                parts.push(json!({"type": "text", "text": format!("{}:", p.label)}));
                parts.push(json!({"type": "image_url", "image_url": {"url": format!("data:{};base64,{}", p.mime, base64::engine::general_purpose::STANDARD.encode(p.data.as_slice()))}}));
            }
            content = json!(parts);
        }
        if let Some(last) = out.last_mut().filter(|l| l["role"] == role && role != "system" && l.get("tool_calls").is_none()) {
            content = join(last["content"].take(), content);
            out.pop();
        }
        let mut one = json!({"role": role, "content": content});
        if !m.calls.is_empty() {
            let calls: Vec<Value> = m.calls.iter().map(|c| {
                number += 1;
                ids.push(format!("call{number:05}")); // nine letters and digits, which every server accepts
                let name: String = c.name.chars().map(|x| if x.is_ascii_alphanumeric() || "_-".contains(x) { x } else { '_' }).take(64).collect();
                let args = if c.args.is_object() { c.args.to_string() } else { "{}".into() };
                json!({"id": ids[ids.len() - 1], "type": "function", "function": {"name": if name.is_empty() { "unknown".into() } else { name }, "arguments": args}})
            }).collect();
            one["tool_calls"] = json!(calls);
        }
        out.push(one);
    }
    out
}

fn join(a: Value, b: Value) -> Value {
    if let (Value::String(a), Value::String(b)) = (&a, &b) {
        return json!([a.as_str(), b.as_str()].iter().filter(|t| !t.is_empty()).copied().collect::<Vec<_>>().join("\n\n"));
    }
    let parts = |v: Value| match v {
        Value::Array(a) => a,
        text => vec![json!({"type": "text", "text": text})],
    };
    json!([parts(a), parts(b)].concat())
}

#[cfg(test)]
mod tests {
    use super::super::{Call, Picture};
    use super::*;

    fn call(n: &str) -> Message {
        Message::calls("", vec![Call { name: n.into(), args: json!({"path": "x".repeat(500)}) }])
    }

    #[test]
    fn a_long_chat_fits_and_keeps_what_matters() {
        let mut m = vec![Message::system("rules")];
        for i in 0..40 {
            m.push(Message::user(format!("wish {i} {}", "word ".repeat(100))));
            m.push(call("read_file"));
            m.push(Message::result(&json!({"text": "y".repeat(3000)})));
            m.push(Message::assistant("fine ".repeat(100)));
        }
        let turn = m.len();
        m.push(Message::user("the question"));
        m.push(call("a"));
        m.push(Message::result(&json!("old ".repeat(2000))));
        m.push(call("b"));
        m.push(Message::result(&json!("new ".repeat(1000))));
        let out = fit(&m, turn, 4000);
        assert!(total(&out) <= 4000, "{}", total(&out));
        assert!(out[0].text == "rules" && out[1].text.starts_with("(My older messages") && out[1].text.contains("wish 38"), "{}", out[1].text);
        assert!(["wish 39", "the question"].iter().all(|w| out.iter().filter(|m| m.text.contains(w)).count() == 1));
        assert!(out.last().unwrap().text.len() > 2000, "the newest result stays the longest");
        for (i, x) in out.iter().enumerate() {
            assert!(x.role != Role::Tool || out[i - 1].role == Role::Tool || !out[i - 1].calls.is_empty(), "a result without its call");
        }
        let small = fit(&m, turn, 300);
        assert!(small.iter().any(|m| m.text == "the question"));
        assert_eq!(fit(&m[..1], 1, 10).len(), 1);
    }

    #[test]
    fn strict_servers_accept_it() {
        let w = wire(&[Message::system("s"), Message::assistant("hello"), Message::assistant(""), Message::user("a"), Message::user("b"), Message::calls("", vec![Call { name: "x y".into(), args: json!("bad") }, Call { name: "".into(), args: json!({"a": "1"}) }]),
                       Message::result(&json!(1)), Message::result(&json!(2)), Message::user("c")], 0);
        let roles: Vec<&str> = w.iter().map(|m| m["role"].as_str().unwrap()).collect();
        assert_eq!(roles, ["system", "user", "assistant", "user", "assistant", "tool", "tool", "user"]);
        assert_eq!(w[3]["content"], "a\n\nb");
        assert_eq!(w[4]["tool_calls"][0]["function"], json!({"name": "x_y", "arguments": "{}"}));
        assert_eq!(w[4]["tool_calls"][1]["function"]["name"], "unknown");
        assert_eq!((w[5]["tool_call_id"].as_str(), w[6]["tool_call_id"].as_str()), (Some("call00001"), Some("call00002")));
    }

    #[test]
    fn only_the_newest_pictures_go_along() {
        let p = |l: &str| Picture { label: l.into(), mime: "image/png".into(), tokens: 100, data: vec![1, 2].into(), new: false };
        let m = [Message { pictures: vec![p("one"), p("two")], ..Message::user("look") }, Message::assistant("ok"), Message { pictures: vec![p("three")], ..Message::user("and here") }];
        let w = wire(&m, 2);
        assert!(w[0]["content"][0]["text"].as_str().unwrap().contains("can't see any more: one"));
        assert_eq!(w[0]["content"][1]["text"], "two:");
        assert_eq!(w[2]["content"][2]["image_url"]["url"], "data:image/png;base64,AQI=");
        assert!(wire(&m, 0)[2]["content"].is_string());
    }
}
