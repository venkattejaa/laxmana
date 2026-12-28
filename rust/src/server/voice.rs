//! Who listens and who reads aloud. Phones can use what the owner chose.

use super::*;
use crate::voice::{self, Speech};
use crate::connect;

pub fn routes() -> Router<Arc<Laxmana>> {
    Router::new()
        .route("/api/voice", get(show))
        .route("/api/voice/models", get(models))
        .route("/api/voice/listen", post(set_listen))
        .route("/api/voice/speak", post(set_speak))
        .route("/api/listen", post(listen))
        .route("/api/speak", post(speak))
}

async fn show(State(s): App, _: Owner) -> Answer {
    let settings = s.world().settings();
    let c = settings.clone();
    let list = tokio::task::spawn_blocking(move || {
        let all = services::all(&c).into_iter().filter(|x| x.own || voice::known(&x.id).is_some());
        all.map(|x| {
            let mut v = json!({"id": x.id, "name": x.name, "key_saved": !services::keys(&c, &x).is_empty()});
            if let Some(k) = voice::known(&x.id) {
                (v["listen"], v["speak"], v["voice"], v["piece"]) = (json!(k.listen), json!(k.speak), json!(k.voice), json!(k.piece));
            }
            v
        }).collect::<Vec<_>>()
    }).await.map_err(|e| Fail::from(anyhow::anyhow!(e)))?;
    Ok(Json(json!({"listen": voice::still_there(&settings, &settings.listen), "speak": voice::still_there(&settings, &settings.speak), "services": list})))
}

async fn models(_: Owner, Query(q): Query<HashMap<String, String>>) -> Json<Value> {
    Json(json!(voice::models(q.get("address").map_or("", String::as_str)).await))
}

/// A choice in the form that the settings keep.
fn checked(s: &Laxmana, c: Speech) -> Result<Speech, Fail> {
    let plain = |t: &str, most: usize| t.chars().count() <= most && t.chars().all(|c| c.is_alphanumeric() || "_-./:@+ ".contains(c));
    let mut c = Speech { model: c.model.trim().into(), voice: c.voice.trim().into(), language: c.language.trim().into(), ..c };
    if c.model.is_empty() || (c.provider != "local" && services::find(&s.world().settings(), &c.provider).is_none()) {
        return Err(wrong("choose who does it, and a model"));
    }
    if !plain(&c.model, 200) || !plain(&c.voice, 100) || c.language.len() > 8 || !c.language.chars().all(|c| c.is_ascii_alphabetic() || c == '-') {
        return Err(wrong("this name has letters that can't be in it"));
    }
    c.url = if c.provider == "local" { connect::local_url(&c.url).map_err(wrong)? } else { String::new() };
    Ok(c)
}

/// Used only if it answers now. It gets one second of silence.
async fn set_listen(State(s): App, _: Owner, In(c): In<Speech>) -> Answer {
    let c = if c.provider.is_empty() { Speech::default() } else { Speech { voice: String::new(), ..checked(&s, c)? } };
    if !c.provider.is_empty() {
        voice::transcribe(&s.world().settings(), &c, voice::silence()).await.map_err(not_now)?;
    }
    s.world().change(&["listen"], |now| now.listen = c)?;
    Ok(Json(voice::describe(&s.world().settings())))
}

/// Used only if it answers now. It has to say one word.
async fn set_speak(State(s): App, _: Owner, In(c): In<Speech>) -> Answer {
    let c = if c.provider.is_empty() { Speech::default() } else { Speech { language: String::new(), ..checked(&s, c)? } };
    if !c.provider.is_empty() {
        voice::say(&s.world().settings(), &c, "Hello.").await.map_err(not_now)?;
    }
    s.world().change(&["speak"], |now| now.speak = c)?;
    Ok(Json(voice::describe(&s.world().settings())))
}

/// A WAV recording becomes text for the message box. It is not kept, and it is not sent as a message.
async fn listen(State(s): App, request: Request) -> Answer {
    let sound = body(request, voice::LONGEST, "this recording is too long").await?;
    if !sound.starts_with(b"RIFF") {
        return Err(wrong("send a WAV recording"));
    }
    let settings = s.world().settings();
    let text = voice::transcribe(&settings, &voice::still_there(&settings, &settings.listen), sound.to_vec()).await.map_err(not_now)?;
    Ok(Json(json!({"text": text})))
}

async fn speak(State(s): App, In(t): In<Text>) -> Result<Response, Fail> {
    if t.text.is_empty() {
        return Err(wrong("there is nothing to read"));
    }
    at_most(&t.text, 1000, "A text to read")?;
    let settings = s.world().settings();
    let (kind, sound) = voice::say(&settings, &voice::still_there(&settings, &settings.speak), &t.text).await.map_err(not_now)?;
    Ok(([(header::CONTENT_TYPE, kind)], sound).into_response())
}
