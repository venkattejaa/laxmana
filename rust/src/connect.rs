//! Finding models: servers already running on this computer, and the lists of cloud services. Nothing here sends chats or files.

use std::sync::LazyLock;
use std::time::Duration;

use futures_util::future::join_all;
use regex::Regex;
use reqwest::Client;
use serde_json::{Value, json};

use crate::gate::start;
use crate::safe::redact;
use crate::services::Service;

/// Apps that run models on this computer, and the port each one uses unless it was changed.
const LOCAL: &[(&str, u16)] = &[("Ollama", 11434), ("LM Studio", 1234), ("llama.cpp", 8080), ("vLLM or llama-server", 8000), ("Jan", 1337), ("GPT4All", 4891), ("KoboldCpp", 5001)];
pub static NOT_CHAT: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new("(?i)embed|rerank|retriev|guard|safety|reward|parse|whisper|tts|translate|starcoder|topic-control|clip|gliner|detector|calibration|deci[ds]").expect("a fixed pattern")
});
/// Ollama also offers models that run on its own servers.
static CLOUD: LazyLock<Regex> = LazyLock::new(|| Regex::new("(?i)[:-]cloud$").expect("a fixed pattern"));

/// Something that can be a key.
pub fn is_key(text: &str) -> bool {
    (20..=400).contains(&text.len()) && text.bytes().all(|b| b.is_ascii_graphic())
}

/// A checked address of a model server on this computer, ending in /v1.
pub fn local_url(text: &str) -> Result<String, String> {
    let text = text.trim();
    let whole = if text.contains("://") { text.to_owned() } else { format!("http://{text}") };
    let wrong = "use an address on this computer, like http://127.0.0.1:8000";
    let u = url::Url::parse(&whole).map_err(|_| wrong)?;
    if u.scheme() != "http" || !matches!(u.host_str(), Some("127.0.0.1" | "localhost")) || !u.username().is_empty() || u.password().is_some() {
        return Err(wrong.into());
    }
    if !matches!(u.path().trim_end_matches('/'), "" | "/v1") || u.query().is_some() || u.fragment().is_some() {
        return Err("leave out everything after the port, like http://127.0.0.1:8000".into());
    }
    Ok(format!("http://127.0.0.1:{}/v1", u.port().unwrap_or(80)))
}

/// For this computer: never through a proxy.
fn here(seconds: u64) -> Client {
    Client::builder().no_proxy().redirect(reqwest::redirect::Policy::none()).timeout(Duration::from_secs(seconds)).build().expect("a web client")
}

/// For services. A key never follows to another address.
fn away(seconds: u64) -> Client {
    Client::builder().redirect(reqwest::redirect::Policy::none()).timeout(Duration::from_secs(seconds)).build().expect("a web client")
}

async fn get(c: &Client, url: &str) -> Option<Value> {
    c.get(url).send().await.ok()?.error_for_status().ok()?.json().await.ok()
}

async fn post(c: &Client, url: &str, body: Value, seconds: u64) -> Option<Value> {
    c.post(url).json(&body).timeout(Duration::from_secs(seconds)).send().await.ok()?.error_for_status().ok()?.json().await.ok()
}

fn names(data: &Value) -> Option<Vec<String>> {
    // OpenRouter says what each model takes. Laxmana needs tools.
    let tools = |m: &Value| m["supported_parameters"].as_array().is_none_or(|p| p.is_empty() || p.iter().any(|x| x == "tools"));
    let mut all: Vec<String> = data["data"].as_array()?.iter().filter(|m| tools(m)).filter_map(|m| m["id"].as_str())
        .filter(|id| !id.is_empty() && id.len() <= 200).map(|id| id.strip_prefix("models/").unwrap_or(id).to_owned()).filter(|n| !NOT_CHAT.is_match(n)).collect();
    all.sort_by_key(|n| n.to_lowercase());
    all.dedup();
    all.truncate(500);
    Some(all)
}

/// Models that Ollama lists but runs on another computer. They can have any name.
async fn elsewhere(c: &Client, root: &str) -> Vec<String> {
    let list = get(c, &format!("{root}/api/tags")).await.unwrap_or_default();
    list["models"].as_array().into_iter().flatten().filter(|m| m["remote_host"].as_str().is_some_and(|h| !h.is_empty())).filter_map(|m| m["name"].as_str().map(str::to_owned)).collect()
}

fn root(url: &str) -> &str {
    url.strip_suffix("/v1").unwrap_or(url)
}

/// Model servers that answer on this computer. With an address, only that one.
pub async fn scan(address: &str) -> Result<Value, String> {
    let places: Vec<(&str, String)> = if address.is_empty() { LOCAL.iter().map(|(n, p)| (*n, format!("http://127.0.0.1:{p}/v1"))).collect() } else { vec![("Your server", local_url(address)?)] };
    let c = here(2);
    let found = join_all(places.iter().map(|(name, url)| {
        let c = &c;
        async move {
            let models = names(&get(c, &format!("{url}/models")).await?)?;
            let away = elsewhere(c, root(url)).await;
            Some(json!({"name": name, "url": url, "models": models.iter().filter(|m| !away.contains(m) && !CLOUD.is_match(m)).collect::<Vec<_>>()}))
        }
    })).await;
    Ok(found.into_iter().flatten().collect())
}

pub fn not_here(model: &str) -> Option<String> {
    CLOUD.is_match(model).then(|| elsewhere_text(model))
}

fn elsewhere_text(model: &str) -> String {
    format!("{model} runs on Ollama's servers, not on this computer. Choose another model.")
}

/// How many tokens a server on this computer lets the model take in, or None if it doesn't say. Often far less than the model could.
/// May load the model, which the next message would do anyway.
pub async fn context_length(url: &str, model: &str, seconds: u64) -> Result<Option<usize>, String> {
    let (c, root) = (here(3), root(url));
    let running = async || {
        let v = get(&c, &format!("{root}/api/ps")).await?;
        let list = v["models"].as_array()?;
        let same = |m: &Value| m["name"].as_str().is_some_and(|n| n == model || n.strip_suffix(":latest") == Some(model));
        Some(list.iter().find(|m| same(m)).and_then(|m| m["context_length"].as_u64()))
    };
    if let Some(loaded) = running().await { // Ollama. The size is known only once the model is loaded. An empty request does just that
        if loaded.is_some() {
            return Ok(loaded.map(|n| n as usize));
        }
        let about = post(&c, &format!("{root}/api/show"), json!({"model": model}), 5).await.unwrap_or_default();
        if about["remote_host"].as_str().is_some_and(|h| !h.is_empty()) {
            return Err(elsewhere_text(model));
        }
        post(&c, &format!("{root}/api/generate"), json!({"model": model, "stream": false}), seconds).await;
        return Ok(running().await.flatten().map(|n| n as usize));
    }
    let named = |v: &Value, list: &str, key: &str| v[list].as_array().and_then(|l| l.iter().find(|m| m[key] == model).cloned()).unwrap_or_default();
    let lm_studio = async || named(&get(&c, &format!("{root}/api/v1/models")).await?, "models", "key")["loaded_instances"][0]["config"]["context_length"].as_u64();
    let llama_cpp = async || get(&c, &format!("{root}/props")).await?["default_generation_settings"]["n_ctx"].as_u64();
    let vllm = async || named(&get(&c, &format!("{root}/v1/models")).await?, "data", "id")["max_model_len"].as_u64();
    let found = match lm_studio().await {
        Some(n) => Some(n),
        None => match llama_cpp().await {
            Some(n) => Some(n),
            None => vllm().await,
        },
    };
    Ok(found.filter(|n| *n > 0).map(|n| n as usize))
}

/// Whether this model on this computer can look at pictures, or None if its server doesn't say.
pub async fn sees_pictures(url: &str, model: &str) -> Option<bool> {
    let (c, root) = (here(5), root(url));
    if let Some(v) = post(&c, &format!("{root}/api/show"), json!({"model": model}), 5).await.filter(|v| v["capabilities"].is_array()) {
        return v["capabilities"].as_array().map(|l| l.iter().any(|x| x == "vision"));
    }
    if let Some(v) = get(&c, &format!("{root}/api/v1/models")).await && let Some(m) = v["models"].as_array().and_then(|l| l.iter().find(|m| m["key"] == model)) {
        return m["capabilities"]["vision"].as_bool();
    }
    get(&c, &format!("{root}/props")).await?["modalities"]["vision"].as_bool()
}

pub async fn cloud_models(name: &str, url: &str, key: Option<&str>) -> Result<Vec<String>, String> {
    let mut request = away(10).get(format!("{url}/models"));
    if let Some(key) = key {
        request = request.bearer_auth(key);
    }
    let found = async { names(&request.send().await.ok()?.error_for_status().ok()?.json().await.ok()?) }.await;
    found.ok_or_else(|| format!("could not get the model list from {name}. Check the internet connection."))
}

/// Asks for a page that needs a good key, or sends one tiny request that says only "hi". Says in plain words why it is refused.
pub async fn check_key(service: &Service, key: &str, model: &str) -> Result<(), String> {
    let (name, model) = (&service.name, if model.is_empty() { service.asks } else { model });
    let c = away(40);
    let request = if model.is_empty() {
        c.get(format!("{}{}", service.url, service.check))
    } else {
        let mut body = json!({"model": model, "messages": [{"role": "user", "content": "hi"}]});
        if service.id == "openai" { body["max_completion_tokens"] = json!(16) } else { body["max_tokens"] = json!(1) }
        c.post(format!("{}/chat/completions", service.url)).json(&body)
    };
    let r = request.bearer_auth(key).send().await.map_err(|e| {
        if e.is_timeout() { format!("{name} did not answer for {} within 40 seconds. Try again, or choose another model.", if model.is_empty() { "this key" } else { model }) }
        else { format!("could not connect to {name}. Check the internet connection.") }
    })?;
    let status = r.status().as_u16();
    let text = r.text().await.unwrap_or_default().replace(key, "[REDACTED]");
    let low = text.to_lowercase();
    match status {
        200 | 429 => Ok(()), // the second means that the key works but is busy
        401 | 403 => Err(refused(service)),
        400 if ["api key", "api_key", "apikey", "api-key"].iter().any(|w| low.contains(w)) => Err(refused(service)),
        404 | 410 if !model.is_empty() => Err(format!("{name} does not offer {model} to this account. Choose another model.")),
        _ => Err(format!("{name} answered {status}: {}", redact(start(&text, 200)))),
    }
}

fn refused(service: &Service) -> String {
    let from = url::Url::parse(&service.page).ok().and_then(|u| u.host_str().map(|h| format!(" from {h}"))).unwrap_or_default();
    format!("{} did not accept this key. Copy it again{from}.", service.name)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_addresses_on_this_computer() {
        for (given, want) in [("127.0.0.1:9000", "http://127.0.0.1:9000/v1"), (" http://localhost:1234/v1/ ", "http://127.0.0.1:1234/v1"), ("localhost", "http://127.0.0.1:80/v1")] {
            assert_eq!(local_url(given).unwrap(), want);
        }
        for bad in ["", "192.168.1.5:80", "https://127.0.0.1", "http://me@127.0.0.1", "http://127.0.0.1.evil.example", "http://127.0.0.1:99999", "http://127.0.0.1:80/x", "http://127.0.0.1:80/v1?a", "http://127.0.0.1@evil.example"] {
            assert!(local_url(bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn a_list_of_models_for_chats() {
        let v = json!({"data": [{"id": "models/b"}, {"id": "A"}, {"id": "text-embed-3"}, {"id": "whisper-1"}, {"id": "b"}, {"id": "no-tools", "supported_parameters": ["seed"]}, {"id": "c", "supported_parameters": ["tools"]}, {"id": 5}]});
        assert_eq!(names(&v).unwrap(), ["A", "b", "c"]);
        assert!(names(&json!({"error": "x"})).is_none());
        assert!(not_here("gpt-oss:120b-cloud").is_some() && not_here("qwen3").is_none());
        assert!(is_key("gsk_0123456789abcdefghij") && !is_key("short") && !is_key("has a space in the middle"));
    }
}
