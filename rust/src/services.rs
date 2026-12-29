//! Cloud services that have models, and the keys the user saved for them.
//!
//! The keys are in the password store of the system. config.json only knows their names, such as GROQ_API_KEY_2.

use std::sync::LazyLock;

use regex::Regex;
use serde_json::{Value, json};

use crate::config::{Choice, Settings};
use crate::{shelf, vault};

const MOST_KEYS: usize = 50;

#[derive(Clone, Debug, PartialEq)]
pub struct Service {
    pub id: String,
    pub name: String,
    pub url: String,
    /// The name of its first key. More keys end in _2, _3 and so on.
    pub key: String,
    /// Where to get a key.
    pub page: String,
    /// A small model to try a key with, for services that show their list of models to everyone.
    pub asks: &'static str,
    /// Otherwise an address that needs a good key.
    pub check: &'static str,
    /// The longest answer in tokens.
    pub answer: usize,
    pub own: bool,
}

fn known() -> Vec<Service> {
    let s = |id: &str, name: &str, url: &str, key: &str, page: &str| Service {
        id: id.into(), name: name.into(), url: url.into(), key: key.into(), page: page.into(), asks: "", check: "/models", answer: 8192, own: false,
    };
    vec![
        Service { asks: "nvidia/nemotron-3.5-super-vl-120b-a12b", answer: 32_768, ..s("nvidia", "NVIDIA", "https://integrate.api.nvidia.com/v1", "NVIDIA_NIM_KEY_1", "https://build.nvidia.com") },
        s("groq", "Groq", "https://api.groq.com/openai/v1", "GROQ_API_KEY", "https://console.groq.com/keys"),
        s("google", "Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY", "https://aistudio.google.com/apikey"),
        Service { check: "/key", ..s("openrouter", "OpenRouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", "https://openrouter.ai/keys") },
        s("mistral", "Mistral", "https://api.mistral.ai/v1", "MISTRAL_API_KEY", "https://console.mistral.ai/api-keys"),
        s("cerebras", "Cerebras", "https://api.cerebras.ai/v1", "CEREBRAS_API_KEY", "https://cloud.cerebras.ai"),
        Service { asks: "sarvam-105b", ..s("sarvam", "Sarvam", "https://api.sarvam.ai/v1", "SARVAM_API_KEY", "https://dashboard.sarvam.ai") },
        s("deepseek", "DeepSeek", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY", "https://platform.deepseek.com/api_keys"),
        s("openai", "OpenAI", "https://api.openai.com/v1", "OPENAI_API_KEY", "https://platform.openai.com/api-keys"),
    ]
}

/// The built-in service that the name of a key belongs to, such as nvidia for NVIDIA_NIM_KEY_3.
pub fn owner_of(name: &str) -> Option<String> {
    let numbered = |key: &str| name.strip_prefix(key.trim_end_matches("_1")).and_then(|r| r.strip_prefix('_')).is_some_and(|n| (1..=2).contains(&n.len()) && !n.starts_with('0') && n.bytes().all(|b| b.is_ascii_digit()));
    known().into_iter().find(|s| s.key == name || numbered(&s.key)).map(|s| s.id)
}

/// The names and values of these keys in an old .env, and nothing else from it.
pub fn keys_in(text: &str) -> Vec<(String, String)> {
    static LINE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^\s*(?:export\s+)?(\w+)\s*=\s*(.*?)\s*$").expect("a fixed pattern"));
    text.trim_start_matches('\u{feff}').lines().filter_map(|l| LINE.captures(l)).filter(|c| owner_of(&c[1]).is_some())
        .map(|c| (c[1].to_owned(), c[2].trim_matches(['"', '\'']).to_owned())).filter(|(_, v)| !v.is_empty()).collect()
}

/// Copies them into the system's password store, and remembers which there are. Gives their names, never a value.
pub fn import(s: &mut Settings, text: &str) -> Result<Vec<String>, String> {
    let found = keys_in(text);
    for (name, key) in &found {
        vault::save(name, key)?;
    }
    let names: Vec<String> = found.into_iter().map(|(n, _)| n).collect();
    remember(s, &names);
    s.save(&["keys"]).map_err(|e| e.to_string())?;
    Ok(names)
}

fn remember(s: &mut Settings, names: &[String]) {
    for name in names {
        let Some(id) = owner_of(name) else { continue };
        let known = s.keys.entry(id).or_default();
        if !known.contains(name) {
            known.push(name.clone());
        }
    }
}

/// The services above and the ones the user added.
pub fn all(s: &Settings) -> Vec<Service> {
    static OWN: LazyLock<Regex> = LazyLock::new(|| Regex::new("^own-[a-z0-9-]{1,60}$").expect("a fixed pattern"));
    let mut out = known();
    for (id, url) in s.services.iter().filter(|(id, _)| OWN.is_match(id)) {
        let name = url::Url::parse(url).ok().and_then(|u| u.host_str().map(str::to_owned)).unwrap_or_else(|| id.clone());
        out.push(Service { id: id.clone(), name, url: url.clone(), key: id.to_uppercase().replace('-', "_") + "_KEY", page: String::new(), asks: "", check: "/models", answer: 8192, own: true });
    }
    out
}

pub fn find(s: &Settings, id: &str) -> Option<Service> {
    all(s).into_iter().find(|x| x.id == id)
}

/// A checked address of another service that speaks OpenAI's language, and the id it gets.
pub fn own(text: &str) -> Result<(String, String), String> {
    let text = text.trim().trim_end_matches('/');
    let ok = url::Url::parse(text).is_ok_and(|u| u.scheme() == "https" && u.host_str().is_some() && u.username().is_empty() && u.password().is_none() && u.query().is_none() && u.fragment().is_none());
    if !ok {
        return Err("use the service's address for OpenAI clients, like https://api.example.com/v1".into());
    }
    let words = text["https://".len()..].to_lowercase().split(|c: char| !c.is_ascii_alphanumeric()).filter(|w| !w.is_empty()).collect::<Vec<_>>().join("-");
    Ok((format!("own-{}", words.chars().take(60).collect::<String>().trim_matches('-')), text.to_owned()))
}

/// The names its saved keys can have, oldest first.
pub fn key_names(s: &Settings, service: &Service) -> Vec<String> {
    let mut names = vec![service.key.clone()];
    for n in s.keys.get(&service.id).into_iter().flatten() {
        if !names.contains(n) {
            names.push(n.clone());
        }
    }
    names
}

/// Name and key, for the keys that are really there. The same key twice counts once.
pub fn keys(s: &Settings, service: &Service) -> Vec<(String, String)> {
    let mut found: Vec<(String, String)> = vec![];
    for name in key_names(s, service) {
        if let Some(key) = vault::read(&name).filter(|k| found.iter().all(|f| f.1 != *k)) {
            found.push((name, key));
        }
    }
    found
}

/// A name for one more key.
pub fn new_name(s: &Settings, service: &Service) -> Result<String, String> {
    if vault::read(&service.key).is_none() {
        return Ok(service.key.clone());
    }
    let (base, taken) = (service.key.trim_end_matches("_1"), key_names(s, service));
    (2..=MOST_KEYS).map(|n| format!("{base}_{n}")).find(|n| !taken.contains(n) && std::env::var_os(n).is_none()).ok_or(format!("{MOST_KEYS} keys for one service is the most"))
}

/// Every key, so that none ever reaches a model.
pub fn all_keys(s: &Settings) -> Vec<String> {
    all(s).iter().flat_map(|x| keys(s, x)).map(|(_, key)| key).collect()
}

// ---------------------------------------------------------------- the model in use

/// Nothing leaves this computer.
pub fn is_here(provider: &str) -> bool {
    matches!(provider, "local" | "builtin")
}

/// The model in use and its backups, in the order they are asked. Empty in test mode.
pub fn choices(s: &Settings) -> Vec<Choice> {
    let mut out: Vec<Choice> = vec![];
    if s.provider == "fake" {
        return out;
    }
    for c in std::iter::once(s.choice()).chain(s.backups.iter().cloned()) {
        if (is_here(&c.provider) || find(s, &c.provider).is_some()) && !out.contains(&c) { // a service may have been removed
            out.push(c);
        }
    }
    out
}

/// For a card: who gets what the model is shown. A backup may be asked too.
pub fn who_sees(s: &Settings, what: &str) -> String {
    let mut names: Vec<String> = choices(s).iter().filter(|c| !is_here(&c.provider)).filter_map(|c| Some(find(s, &c.provider)?.name)).collect();
    names.dedup();
    if names.is_empty() { "It stays on this computer.".into() } else { format!("{what} is sent to {}.", names.join(" or ")) }
}

pub fn name_of(s: &Settings, c: &Choice) -> String {
    match c.provider.as_str() {
        "local" => format!("This computer: {}", c.model),
        "builtin" => format!("This computer: {}", shelf::title(s, &c.model)),
        id => format!("{}: {}", find(s, id).map_or(id.to_owned(), |x| x.name), c.model.rsplit('/').next().unwrap_or(&c.model)),
    }
}

/// The model in use, in words for the page.
pub fn describe(s: &Settings) -> Value {
    let mut named: Vec<Value> = choices(s).iter().map(|c| {
        let mut v = json!(c);
        v["name"] = json!(name_of(s, c));
        v
    }).collect();
    if named.is_empty() {
        return json!({"provider": "fake", "model": "", "name": "Test mode (no AI)", "backups": []});
    }
    let first = named.remove(0);
    json!({"provider": first["provider"], "model": first["model"], "name": first["name"], "backups": named})
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keys_from_an_old_env_file() {
        let found = keys_in("\u{feff}# mine\nexport NVIDIA_NIM_KEY_3=\"a b\"\nNVIDIA_NIM_KEY_1 = one \nSUDO_PASSWORD=never\nGROQ_API_KEY=\nGROQ_API_KEY_2='two'\nGROQ_API_KEY_X=no\nGROQ_API_KEY_0=no\n");
        let pair = |a: &str, b: &str| (a.to_owned(), b.to_owned());
        assert_eq!(found, [pair("NVIDIA_NIM_KEY_3", "a b"), pair("NVIDIA_NIM_KEY_1", "one"), pair("GROQ_API_KEY_2", "two")]);
        let mut s = Settings::default();
        let names: Vec<String> = found.into_iter().map(|(n, _)| n).collect();
        remember(&mut s, &names);
        remember(&mut s, &names);
        assert_eq!(key_names(&s, &find(&s, "nvidia").unwrap()), ["NVIDIA_NIM_KEY_1", "NVIDIA_NIM_KEY_3"]);
        assert_eq!(key_names(&s, &find(&s, "groq").unwrap()), ["GROQ_API_KEY", "GROQ_API_KEY_2"]);
    }

    #[test]
    fn own_services_need_a_plain_https_address() {
        assert_eq!(own(" https://api.example.com/v1/ ").unwrap(), ("own-api-example-com-v1".into(), "https://api.example.com/v1".into()));
        for bad in ["http://api.example.com/v1", "https://me:pw@a.example/v1", "https://a.example/v1?key=1", "https://a.example/#x", "a.example", ""] {
            assert!(own(bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn the_model_in_words() {
        let mut s = Settings { provider: "builtin".into(), builtin_model: "own-x".into(), ..Default::default() };
        s.own_models.insert("own-x".into(), if cfg!(windows) { r"C:\m\GLM.Q4.gguf" } else { "/m/GLM.Q4.gguf" }.into());
        s.backups = vec![Choice { provider: "nvidia".into(), model: "nvidia/nemotron".into(), url: String::new() }, Choice { provider: "gone".into(), model: "x".into(), url: String::new() }, s.choice()];
        let d = describe(&s);
        assert_eq!((d["name"].as_str(), d["backups"][0]["name"].as_str(), d["backups"].as_array().map(Vec::len)), (Some("This computer: GLM.Q4"), Some("NVIDIA: nemotron"), Some(1)));
        assert_eq!(who_sees(&s, "The picture"), "The picture is sent to NVIDIA.");
        assert_eq!((describe(&Settings::default())["provider"].as_str(), who_sees(&Settings::default(), "The picture").as_str()), (Some("fake"), "It stays on this computer."));
    }
}
