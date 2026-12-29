//! Web search. Without a key: Parallel, Tavily and Wikipedia, one after the other until one answers. With a Tavily key: that first.

use std::sync::LazyLock;
use std::time::Duration;

use futures_util::future::join_all;
use serde_json::{Value, json};

#[derive(Clone, Debug, PartialEq)]
pub struct Found {
    pub title: String,
    pub url: String,
    pub text: String,
}

/// For the card: who gets the words.
pub fn goes_to(key: bool) -> &'static str {
    if key { "tavily.com with your key. If it does not answer: parallel.ai or wikipedia.org" } else { "parallel.ai. If it does not answer: tavily.com or wikipedia.org" }
}

static CLIENT: LazyLock<reqwest::Client> = LazyLock::new(|| {
    reqwest::Client::builder().timeout(Duration::from_secs(25)).connect_timeout(Duration::from_secs(8)).redirect(reqwest::redirect::Policy::none())
        .user_agent(concat!("Laxmana/", env!("CARGO_PKG_VERSION"), " (personal assistant)")).build().expect("a web client")
});
/// The same for one run of the program, new with each start. It says nothing about the user.
static VISIT: LazyLock<String> = LazyLock::new(|| crate::store::sha256(crate::store::random(16)));

async fn answer(request: reqwest::RequestBuilder) -> Result<String, String> {
    let r = request.send().await.map_err(|e| if e.is_timeout() { "did not answer in time" } else { "could not be reached" }.to_owned())?;
    let status = r.status().as_u16();
    if status == 429 || status == 432 || status == 433 {
        return Err("has reached its limit for now".into());
    }
    let text = r.text().await.map_err(|_| "stopped in the middle of its answer".to_owned())?;
    if status == 200 { Ok(text) } else { Err(format!("answered {status}")) }
}

fn list(items: &Value, text: impl Fn(&Value) -> String) -> Vec<Found> {
    let ok = |r: &Value| r["url"].as_str().is_some_and(|u| u.starts_with("https://") || u.starts_with("http://"));
    items.as_array().map_or(vec![], |a| a.iter().filter(|r| ok(r)).map(|r| Found {
        title: r["title"].as_str().filter(|t| !t.is_empty()).or(r["url"].as_str()).unwrap_or_default().to_owned(),
        url: r["url"].as_str().unwrap_or_default().to_owned(),
        text: text(r),
    }).collect())
}

async fn parallel(query: &str, goal: &str) -> Result<Vec<Found>, String> {
    let body = json!({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "web_search", "arguments": {
        "objective": crate::gate::start(if goal.is_empty() { query } else { goal }, 500), "search_queries": [query], "session_id": *VISIT}}});
    let text = answer(CLIENT.post("https://search.parallel.ai/mcp").header("Accept", "application/json, text/event-stream").json(&body)).await?;
    read_parallel(&text)
}

fn read_parallel(text: &str) -> Result<Vec<Found>, String> {
    let line = text.lines().rev().find_map(|l| l.strip_prefix("data:")).unwrap_or(text);
    let whole: Value = serde_json::from_str(line).map_err(|_| "gave an answer that can't be read")?;
    let r = &whole["result"];
    if r["isError"] == true || !whole["error"].is_null() {
        return Err("refused this search".into());
    }
    let inner = match &r["structuredContent"]["results"] {
        Value::Null => serde_json::from_str::<Value>(r["content"][0]["text"].as_str().unwrap_or("null")).unwrap_or_default()["results"].clone(),
        there => there.clone(),
    };
    Ok(list(&inner, |r| r["excerpts"].as_array().map_or(String::new(), |a| a.iter().filter_map(Value::as_str).collect::<Vec<_>>().join("\n[...]\n"))))
}

async fn tavily(query: &str, key: Option<&str>) -> Result<Vec<Found>, String> {
    let request = CLIENT.post("https://api.tavily.com/search").json(&json!({"query": query, "max_results": 6}));
    let request = match key {
        Some(key) => request.bearer_auth(key),
        None => request.header("X-Tavily-Access-Mode", "keyless"),
    };
    let whole: Value = serde_json::from_str(&answer(request).await?).map_err(|_| "gave an answer that can't be read")?;
    Ok(list(&whole["results"], |r| r["content"].as_str().unwrap_or_default().to_owned()))
}

async fn wikipedia(query: &str) -> Result<Vec<Found>, String> {
    let request = CLIENT.get("https://en.wikipedia.org/w/api.php").query(&[("action", "query"), ("format", "json"), ("generator", "search"), ("gsrsearch", query), ("gsrlimit", "4"),
        ("prop", "extracts|info"), ("exintro", "1"), ("explaintext", "1"), ("exlimit", "max"), ("inprop", "url")]);
    let whole: Value = serde_json::from_str(&answer(request).await?).map_err(|_| "gave an answer that can't be read")?;
    let mut pages: Vec<Value> = whole["query"]["pages"].as_object().map_or(vec![], |o| o.values().cloned().collect());
    pages.sort_by_key(|p| p["index"].as_i64());
    for p in &mut pages {
        p["url"] = p["fullurl"].clone();
    }
    Ok(list(&Value::Array(pages), |r| r["extract"].as_str().unwrap_or_default().to_owned()))
}

/// One search. Err says what each service answered.
async fn one(query: &str, goal: &str, key: Option<&str>) -> Result<Vec<Found>, String> {
    let mut why = vec![];
    for who in if key.is_some() { ["tavily.com", "parallel.ai", "wikipedia.org"] } else { ["parallel.ai", "tavily.com", "wikipedia.org"] } {
        let found = match who {
            "tavily.com" => tavily(query, key).await,
            "parallel.ai" => parallel(query, goal).await,
            _ => wikipedia(query).await,
        };
        match found {
            Ok(f) if !f.is_empty() => return Ok(f),
            Ok(_) => why.push(format!("{who} found nothing")),
            Err(e) => why.push(format!("{who} {e}")),
        }
    }
    Err(why.join("; "))
}

/// All searches at the same time. The results of each come in turn, every page once.
pub async fn all(queries: &[String], goal: &str, key: Option<&str>, most: usize) -> Result<Vec<Found>, String> {
    if let Some(file) = std::env::var_os("LAXMANA_TEST_SEARCH") {
        let found: Value = std::fs::read(file).ok().and_then(|f| serde_json::from_slice(&f).ok()).unwrap_or_default();
        let found = if found.is_array() { &found } else { &found["results"] };
        return Ok(list(found, |r| r["text"].as_str().unwrap_or_default().to_owned()));
    }
    all_live(queries, goal, key, most).await
}

pub async fn all_live(queries: &[String], goal: &str, key: Option<&str>, most: usize) -> Result<Vec<Found>, String> {
    let answers = join_all(queries.iter().map(|q| one(q, goal, key))).await;
    let trouble: Vec<String> = answers.iter().filter_map(|a| a.as_ref().err().cloned()).collect();
    let found = mix(answers.into_iter().flatten().collect(), most);
    if found.is_empty() { Err(format!("the search did not work: {}", trouble.join(" / "))) } else { Ok(found) }
}

fn mix(lists: Vec<Vec<Found>>, most: usize) -> Vec<Found> {
    let mut out: Vec<Found> = vec![];
    for i in 0..lists.iter().map(Vec::len).max().unwrap_or(0) {
        for f in lists.iter().filter_map(|l| l.get(i)) {
            if out.len() < most && out.iter().all(|o| o.url != f.url) {
                out.push(f.clone());
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_answer_of_parallel() {
        // The shape of a real answer on 28 December 2026.
        let results = json!({"search_id": "s", "results": [{"url": "https://a.example/llm", "title": "LLMs", "publish_date": null, "excerpts": ["one", "two"]}, {"url": "javascript:x", "title": "bad", "excerpts": []}]});
        let plain = json!({"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": results.to_string()}], "structuredContent": results, "isError": false}});
        let want = vec![Found { title: "LLMs".into(), url: "https://a.example/llm".into(), text: "one\n[...]\ntwo".into() }];
        assert_eq!(read_parallel(&plain.to_string()).unwrap(), want);
        assert_eq!(read_parallel(&format!("event: message\ndata: {plain}\n\n")).unwrap(), want);
        let text_only = json!({"result": {"content": [{"type": "text", "text": results.to_string()}]}});
        assert_eq!(read_parallel(&text_only.to_string()).unwrap(), want);
        assert!(read_parallel(r#"{"result": {"isError": true, "content": []}}"#).is_err());
        assert!(read_parallel("<html>").is_err());
    }

    #[test]
    fn every_search_gets_its_turn() {
        let f = |u: &str| Found { title: u.into(), url: u.into(), text: String::new() };
        let got = mix(vec![vec![f("a"), f("b"), f("c")], vec![f("a"), f("d")], vec![]], 3);
        assert_eq!(got.iter().map(|f| f.url.as_str()).collect::<Vec<_>>(), ["a", "b", "d"]);
    }
}
