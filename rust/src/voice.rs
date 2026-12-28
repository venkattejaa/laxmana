//! Speech: a recording becomes text, and an answer becomes sound.
//!
//! One way of asking covers both sides: OpenAI's /audio/transcriptions and /audio/speech. Apps on this computer such as Speaches,
//! Kokoro-FastAPI and LocalAI speak it, and so do Groq and OpenAI. Nothing is chosen until the user does, and what is chosen is the only
//! place where sound or text goes: there is no quiet change from this computer to a cloud service.
//!
//! Speech only ever becomes a message that the user can read and send. It can't answer an approval.

use std::time::Duration;

use reqwest::multipart::{Form, Part};
use reqwest::{Client, RequestBuilder};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::config::Settings;
use crate::gate::start;
use crate::safe::redact;
use crate::{connect, services};

/// Bytes of one recording. The page stops after two minutes, which is less than half of this.
pub const LONGEST: usize = 10_000_000;
const BIGGEST_SOUND: usize = 40_000_000;
const SECONDS: u64 = 120;

/// Who listens, or who speaks.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Speech {
    /// "local" is an app on this computer. Empty if nobody is chosen.
    #[serde(skip_serializing_if = "String::is_empty")]
    pub provider: String,
    #[serde(skip_serializing_if = "String::is_empty")]
    pub model: String,
    #[serde(skip_serializing_if = "String::is_empty")]
    pub url: String,
    /// Only for listening. Empty: the model finds out.
    #[serde(skip_serializing_if = "String::is_empty")]
    pub language: String,
    /// Only for speaking.
    #[serde(skip_serializing_if = "String::is_empty")]
    pub voice: String,
}

/// What to suggest for a service that is known to have speech.
pub struct Known {
    pub id: &'static str,
    pub listen: &'static str,
    pub speak: &'static str,
    pub voice: &'static str,
    /// Letters it may read at once.
    pub piece: usize,
}

pub const KNOWN: &[Known] = &[
    Known { id: "groq", listen: "whisper-large-v3-turbo", speak: "canopylabs/orpheus-v1-english", voice: "troy", piece: 200 },
    Known { id: "openai", listen: "gpt-4o-mini-transcribe", speak: "gpt-4o-mini-tts", voice: "alloy", piece: 500 },
];

pub fn known(id: &str) -> Option<&'static Known> {
    KNOWN.iter().find(|k| k.id == id)
}

/// Nobody, if that service is gone.
pub fn still_there(s: &Settings, c: &Speech) -> Speech {
    if c.provider == "local" || services::find(s, &c.provider).is_some() { c.clone() } else { Speech::default() }
}

fn name(s: &Settings, c: &Speech) -> String {
    match c.provider.as_str() {
        "" => String::new(),
        "local" => "This computer".into(),
        id => services::find(s, id).map(|x| x.name).unwrap_or_default(),
    }
}

/// For the page: who listens and who speaks, in words, and how much text to send at once.
pub fn describe(s: &Settings) -> Value {
    json!({"listen": name(s, &s.listen), "speak": name(s, &s.speak), "piece": known(&s.speak.provider).map_or(500, |k| k.piece)})
}

/// One second of nothing, as a WAV file to try a service with.
pub fn silence() -> Vec<u8> {
    const RATE: u32 = 16_000;
    let size = RATE * 2;
    let mut out = b"RIFF".to_vec();
    out.extend((36 + size).to_le_bytes());
    out.extend(b"WAVEfmt ");
    out.extend(16u32.to_le_bytes());
    out.extend([1, 0, 1, 0]); // plain samples, one channel
    out.extend(RATE.to_le_bytes());
    out.extend(size.to_le_bytes());
    out.extend([2, 0, 16, 0]);
    out.extend(b"data");
    out.extend(size.to_le_bytes());
    out.resize(out.len() + size as usize, 0);
    out
}

/// Its own word for the type is not trusted.
fn kind_of(sound: &[u8]) -> Option<&'static str> {
    match sound {
        [b'R', b'I', b'F', b'F', ..] => Some("audio/wav"),
        [b'I', b'D', b'3', ..] | [0xff, 0xfb | 0xf3 | 0xf2, ..] => Some("audio/mpeg"),
        [b'O', b'g', b'g', b'S', ..] => Some("audio/ogg"),
        [b'f', b'L', b'a', b'C', ..] => Some("audio/flac"),
        _ => None,
    }
}

/// Tries each key of the service in turn. The problem is in plain words.
async fn ask(s: &Settings, c: &Speech, path: &str, fill: impl Fn(RequestBuilder) -> RequestBuilder) -> Result<Vec<u8>, String> {
    let here = c.provider == "local";
    let (name, url, keys) = if here {
        ("The speech app on this computer".to_owned(), c.url.clone(), vec![String::new()])
    } else {
        let service = services::find(s, &c.provider).ok_or("this service is not in the list any more")?;
        let (s, x) = (s.clone(), service.clone());
        let keys: Vec<String> = tokio::task::spawn_blocking(move || services::keys(&s, &x)).await.map_err(|e| e.to_string())?.into_iter().map(|k| k.1).collect();
        if keys.is_empty() {
            return Err(format!("No {} key saved. Press the Model button and add one first.", service.name));
        }
        (service.name, service.url, keys)
    };
    let client = Client::builder().redirect(reqwest::redirect::Policy::none()).connect_timeout(Duration::from_secs(10)).timeout(Duration::from_secs(SECONDS));
    let client = if here { client.no_proxy() } else { client }.build().map_err(|e| e.to_string())?;
    let broken = |e: reqwest::Error| {
        if e.is_connect() {
            if here { format!("Nothing answers at {url}. Start the speech app first.") } else { format!("Could not connect to {name}. Check the internet connection.") }
        } else if e.is_timeout() {
            format!("{name} did not answer within {SECONDS} seconds.")
        } else {
            format!("The connection to {name} broke off. Try again.")
        }
    };
    let mut problem = String::new();
    for key in &keys {
        let mut request = fill(client.post(format!("{url}{path}")));
        if !key.is_empty() {
            request = request.bearer_auth(key);
        }
        let mut r = request.send().await.map_err(broken)?;
        let (status, mut data) = (r.status().as_u16(), vec![]);
        while let Some(part) = r.chunk().await.map_err(broken)? {
            data.extend(part);
            if data.len() > BIGGEST_SOUND {
                return Err(format!("{name} sent more than fits."));
            }
        }
        if status == 200 {
            return Ok(data);
        }
        let said = String::from_utf8_lossy(&data[..data.len().min(2000)]).into_owned();
        let said = redact(&if key.is_empty() { said } else { said.replace(key.as_str(), "[REDACTED]") });
        let said = start(&said, 200);
        problem = match status {
            429 => format!("{name} has reached its limit for speech. Wait a little, or add another key. ({said})"),
            401 | 403 => format!("{name} did not accept the key for speech ({status}). ({said})"),
            404 => format!("{name} has no such model, or no speech at all. Check the name of the model. ({said})"),
            _ => format!("{name} answered {status}: {said}"),
        };
        if !matches!(status, 401 | 402 | 403 | 429 | 500 | 502 | 503) {
            break; // another key would not help
        }
    }
    Err(problem)
}

/// The words in a WAV recording.
pub async fn transcribe(s: &Settings, c: &Speech, sound: Vec<u8>) -> Result<String, String> {
    if c.provider.is_empty() {
        return Err("Choose first who turns your speech into text. Press Voice in the menu.".into());
    }
    let sound = axum::body::Bytes::from(sound);
    let data = ask(s, c, "/audio/transcriptions", |r| {
        let file = Part::stream(sound.clone()).file_name("speech.wav").mime_str("audio/wav").expect("a fixed type");
        let mut form = Form::new().text("model", c.model.clone()).text("response_format", "json").part("file", file);
        if !c.language.is_empty() {
            form = form.text("language", c.language.clone());
        }
        r.multipart(form)
    }).await?;
    let text = serde_json::from_slice::<Value>(&data).ok().and_then(|v| v["text"].as_str().map(|t| t.split_whitespace().collect::<Vec<_>>().join(" ")));
    text.ok_or_else(|| format!("{} sent something that is not a text of the recording.", name(s, c)))
}

/// The type and the sound of this text read aloud.
pub async fn say(s: &Settings, c: &Speech, text: &str) -> Result<(&'static str, Vec<u8>), String> {
    if c.provider.is_empty() {
        return Err("Choose first who reads aloud. Press Voice in the menu.".into());
    }
    let body = json!({"model": c.model, "voice": c.voice, "input": text, "response_format": "wav"});
    let sound = ask(s, c, "/audio/speech", |r| r.json(&body)).await?;
    let kind = kind_of(&sound).ok_or_else(|| format!("{} sent something that is not a sound this page can play.", name(s, c)))?;
    Ok((kind, sound))
}

/// What a speech app on this computer has. Empty if it is off or doesn't say.
pub async fn models(address: &str) -> Vec<String> {
    let Ok(url) = connect::local_url(address) else { return vec![] };
    let Ok(client) = Client::builder().no_proxy().redirect(reqwest::redirect::Policy::none()).timeout(Duration::from_secs(3)).build() else { return vec![] };
    let list: Value = match client.get(format!("{url}/models")).send().await {
        Ok(r) => r.json().await.unwrap_or_default(),
        Err(_) => return vec![],
    };
    let mut names: Vec<String> = list["data"].as_array().into_iter().flatten().filter_map(|m| m["id"].as_str()).map(|id| start(id, 200).to_owned()).collect();
    names.sort();
    names.truncate(200);
    names
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn what_is_suggested_exists() {
        assert!(KNOWN.iter().all(|k| services::find(&Settings::default(), k.id).is_some()));
        assert!(silence().starts_with(b"RIFF") && silence().len() == 44 + 32_000 && kind_of(&silence()) == Some("audio/wav"));
        assert_eq!(kind_of(b"<html>"), None);
    }
}
