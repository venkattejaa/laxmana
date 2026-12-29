//! What the page and the phone app talk to. The addresses and answers are those of the Python version (tests/contract.json), so both still work.
//!
//! Nothing but the page itself and pairing is open without a token. The owner's token is new on every start and works only from this
//! computer. A phone gets its own when it is paired, can do less, and loses it, and its open connection, when it is removed.

use std::collections::{HashMap, HashSet, VecDeque};
use std::net::{IpAddr, SocketAddr};
use std::path::PathBuf;
use std::sync::atomic::AtomicBool;
use std::sync::{Arc, Mutex, MutexGuard, OnceLock, RwLock};
use std::time::Duration;

use axum::body::{Body, Bytes};
use axum::extract::{ConnectInfo, Extension, FromRequest, FromRequestParts, Path, Query, Request, State};
use axum::http::{HeaderValue, Method, StatusCode, header, request::Parts};
use axum::middleware::Next;
use axum::response::{IntoResponse, Response};
use axum::routing::{delete, get, post};
use axum::{Json, Router};
use serde::{Deserialize, de::DeserializeOwned};
use serde_json::{Value, json};
use tokio::sync::mpsc::Receiver;

use crate::bus::Bus;
use crate::config::{Choice, Settings};
use crate::engine::{Engine, usual_program};
use crate::gate::Gate;
use crate::ledger::Ledger;
use crate::model::several::Rests;
use crate::model::test_mode::TestMode;
use crate::shelf::Shelf;
use crate::phones::Phones;
use crate::store::{Store, now, random, sha256};
use crate::tools::{self, World};
use crate::updates::Updates;
use crate::work::Assistant;
use crate::{pictures, safe, services};

mod models;
mod voice;

const PUBLIC: &[(&Method, &str)] = &[(&Method::GET, "/"), (&Method::GET, "/app.js"), (&Method::GET, "/theme.js"), (&Method::GET, "/app.css"), (&Method::GET, "/figtree.ttf"), (&Method::POST, "/api/pair")];
const BIGGEST: usize = 1_000_000;
const AT_ONCE: usize = 100; // messages. app.js knows this number
const LONGEST_MESSAGE: usize = 20_000;
const PAIR_SECONDS: f64 = 300.0;
const PAIR_TRIES: u32 = 5;
const LETTERS: &[u8] = b"ABCDEFGHJKMNPQRSTUVWXYZ23456789";
const POLICY: &str = "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; connect-src 'self'; img-src data: blob:; media-src blob:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";

/// Phone access, when it is on.
#[derive(Clone, Debug)]
pub struct Lan {
    pub url: String,
    pub fingerprint: String,
    /// What this computer is called on its network. May be empty.
    pub name: String,
}

#[derive(Default)]
struct Pairing {
    code: String,
    until: f64,
    tries: u32,
}

pub struct Laxmana {
    pub assistant: Arc<Assistant>,
    pub token: String,
    /// The names that this computer answers to.
    pub hosts: RwLock<HashSet<String>>,
    pub lan: RwLock<Option<Lan>>,
    pub phones: Phones,
    /// Looks for newer versions. Tests have none.
    pub updates: OnceLock<Arc<Updates>>,
    pairing: Mutex<Pairing>,
    pub engine: Arc<Engine>,
    shelf: Arc<Shelf>,
    rests: Arc<Rests>,
    /// MB of the biggest graphics card, once somebody has looked.
    graphics: Mutex<Option<u64>>,
    looked: AtomicBool,
    /// The model that will be used when its download is ready.
    wanted: Mutex<String>,
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

type App = State<Arc<Laxmana>>;
type Answer = Result<Json<Value>, Fail>;

impl Laxmana {
    pub fn open(settings: Settings) -> anyhow::Result<Arc<Laxmana>> {
        Laxmana::with(settings, usual_program())
    }

    /// With another program in place of llama.cpp, for tests.
    pub fn with(mut settings: Settings, llama: PathBuf) -> anyhow::Result<Arc<Laxmana>> {
        let keys = services::all_keys(&settings);
        settings.data_dir = dunce::canonicalize(&settings.data_dir)?;
        let store = Arc::new(Store::open(&settings.data_dir.join("laxmana.db"))?);
        let token = random(32);
        let (world, bus) = (Arc::new(World::new(settings.clone(), store)), Arc::new(Bus::default()));
        world.private.write().unwrap_or_else(|e| e.into_inner()).extend(keys.into_iter().chain([token.clone()])); // so a copied link never reaches a model
        let shelf = Shelf::new(world.clone(), bus.clone());
        let files = shelf.clone();
        let engine = Engine::new(llama, Box::new(move |id| files.files(id)), world.clone(), bus.clone());
        let rests = Arc::new(Rests::default());
        let model = crate::brain::make(&settings, &engine, &rests, &bus).unwrap_or_else(|why| { // it starts all the same, because the page is where this is fixed
            println!("Starting in test mode: {why}");
            world.settings.write().unwrap_or_else(|e| e.into_inner()).provider = "fake".into();
            Arc::new(TestMode)
        });
        let gate = Arc::new(Gate::new(world, bus));
        Ok(Arc::new(Laxmana {
            engine, shelf, rests, graphics: Mutex::default(), looked: AtomicBool::new(false), wanted: Mutex::default(),
            assistant: Assistant::new(gate, model), token, hosts: RwLock::new(["127.0.0.1", "localhost"].map(str::to_owned).into()), lan: RwLock::default(), phones: Phones::default(), updates: OnceLock::new(), pairing: Mutex::default(),
        }))
    }

    fn world(&self) -> &World {
        &self.assistant.gate.world
    }

    fn store(&self) -> &Store {
        &self.assistant.store
    }

    fn send(&self, event: Value) {
        self.assistant.bus.send(event);
    }

    fn who(&self, token: &str, from: IpAddr) -> Option<You> {
        if token.is_empty() {
            return None;
        }
        if sha256(token) == sha256(&self.token) { // hashes, so the time this takes says nothing about the token
            return from.to_canonical().is_loopback().then(|| You { name: "laptop".into(), owner: true, token: token.into(), from });
        }
        let name = self.store().device_for(token).ok()??;
        Some(You { name, owner: false, token: token.into(), from })
    }
}

// ---------------------------------------------------------------- who may do what

/// Who sent this request.
#[derive(Clone)]
struct You {
    name: String,
    owner: bool,
    token: String,
    from: IpAddr,
}

/// For handlers that only the owner may reach, from this computer.
struct Owner;

impl<S: Send + Sync> FromRequestParts<S> for Owner {
    type Rejection = Fail;
    async fn from_request_parts(parts: &mut Parts, _: &S) -> Result<Owner, Fail> {
        if parts.extensions.get::<You>().is_some_and(|y| y.owner) { Ok(Owner) } else { Err(Fail(StatusCode::FORBIDDEN, "only from the laptop".into())) }
    }
}

/// An answer that says what is wrong. The page shows the text.
#[derive(Debug)]
struct Fail(StatusCode, String);

impl IntoResponse for Fail {
    fn into_response(self) -> Response {
        (self.0, Json(json!({"detail": self.1}))).into_response()
    }
}

impl From<anyhow::Error> for Fail {
    fn from(e: anyhow::Error) -> Fail {
        Fail(StatusCode::INTERNAL_SERVER_ERROR, format!("Something went wrong on this computer: {e}"))
    }
}

fn wrong(why: impl Into<String>) -> Fail {
    Fail(StatusCode::UNPROCESSABLE_ENTITY, why.into())
}

fn not_now(why: impl Into<String>) -> Fail {
    Fail(StatusCode::CONFLICT, why.into())
}

async fn body(request: Request, most: usize, too_big: &str) -> Result<Bytes, Fail> {
    axum::body::to_bytes(request.into_body(), most).await.map_err(|_| Fail(StatusCode::PAYLOAD_TOO_LARGE, too_big.into()))
}

/// The JSON of a request.
struct In<T>(T);

impl<T: DeserializeOwned, S: Send + Sync> FromRequest<S> for In<T> {
    type Rejection = Fail;
    async fn from_request(request: Request, _: &S) -> Result<In<T>, Fail> {
        let data = body(request, BIGGEST, "this is too big").await?;
        serde_json::from_slice(&data).map(In).map_err(|_| wrong("something is missing or wrong in this request"))
    }
}

/// Whether the request names this computer, and who sent it.
fn look(s: &Laxmana, request: &Request) -> (bool, Option<You>) {
    let text = |name| request.headers().get(name).and_then(|v: &HeaderValue| v.to_str().ok()).unwrap_or_default();
    let host = text(header::HOST).to_lowercase();
    let host = host.rsplit_once(':').map_or(host.as_str(), |(h, _)| h);
    let known = s.hosts.read().unwrap_or_else(|e| e.into_inner()).contains(host);
    let from = request.extensions().get::<ConnectInfo<SocketAddr>>().map(|c| c.0.ip());
    (known, text(header::AUTHORIZATION).split_once(' ').filter(|(kind, _)| kind.eq_ignore_ascii_case("bearer")).and_then(|(_, token)| s.who(token.trim(), from?)))
}

async fn guard(State(s): App, mut request: Request, next: Next) -> Response {
    // The name stops a web page from reaching us through an address on the internet that it controls.
    let (known, you) = look(&s, &request);
    let mut answer = if !known {
        Fail(StatusCode::BAD_REQUEST, "wrong host".into()).into_response()
    } else if you.is_none() && !PUBLIC.contains(&(request.method(), request.uri().path())) {
        Fail(StatusCode::UNAUTHORIZED, "not signed in".into()).into_response()
    } else {
        if let Some(you) = you {
            request.extensions_mut().insert(you);
        }
        next.run(request).await
    };
    for (name, value) in [(header::CACHE_CONTROL, "no-store"), (header::X_CONTENT_TYPE_OPTIONS, "nosniff"), (header::REFERRER_POLICY, "no-referrer"), (header::CONTENT_SECURITY_POLICY, POLICY)] {
        answer.headers_mut().insert(name, HeaderValue::from_static(value));
    }
    answer
}

fn number(text: &str) -> Result<i64, Fail> {
    text.parse().map_err(|_| wrong("this is not a number"))
}

fn chat_name(id: &str) -> Result<&str, Fail> {
    let ok = !id.is_empty() && id.len() <= 64 && id.chars().all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-');
    if ok { Ok(id) } else { Err(wrong("this is not the name of a chat")) }
}

fn at_most(text: &str, most: usize, what: &str) -> Result<(), Fail> {
    if text.chars().count() <= most { Ok(()) } else { Err(wrong(format!("{what} can have {most} characters at most"))) }
}

// ---------------------------------------------------------------- the page

fn file(kind: &'static str, data: &'static [u8]) -> impl IntoResponse {
    ([(header::CONTENT_TYPE, kind)], data)
}

macro_rules! page {
    ($kind:literal, $name:literal) => {
        get(|| async { file($kind, include_bytes!(concat!(env!("CARGO_MANIFEST_DIR"), "/../laxmana/web/", $name))) })
    };
}

pub fn router(s: Arc<Laxmana>) -> Router {
    Router::new()
        .route("/", page!("text/html; charset=utf-8", "index.html"))
        .route("/app.js", page!("text/javascript; charset=utf-8", "app.js"))
        .route("/theme.js", page!("text/javascript; charset=utf-8", "theme.js"))
        .route("/app.css", page!("text/css; charset=utf-8", "app.css"))
        .route("/figtree.ttf", page!("font/ttf", "figtree.ttf"))
        .route("/api/status", get(status))
        .route("/api/events", get(events))
        .route("/api/chat", post(chat))
        .route("/api/media", post(add_media))
        .route("/api/media/{id}", get(media))
        .route("/api/sessions", get(chats))
        .route("/api/sessions/{id}", delete(delete_chat))
        .route("/api/sessions/{id}/messages", get(messages))
        .route("/api/sessions/{id}/stop", post(stop))
        .route("/api/approvals", get(approvals))
        .route("/api/approvals/{id}", post(answer))
        .route("/api/memory", get(memory))
        .route("/api/memory/{id}", delete(forget))
        .route("/api/reminders", get(reminders))
        .route("/api/reminders/{id}", delete(cancel_reminder))
        .route("/api/audit", get(audit))
        .route("/api/now", get(figures))
        .route("/api/files", get(changed_files))
        .route("/api/files/restore", post(restore))
        .route("/api/instructions", get(instructions).post(set_instructions))
        .route("/api/autonomous", get(autonomous).post(set_autonomous))
        .merge(models::routes())
        .merge(voice::routes())
        .route("/api/update", get(update))
        .route("/api/update/look", post(look_for_update))
        .route("/api/update/automatic", post(look_every_day))
        .route("/api/update/install", post(install_update))
        .route("/api/phone", get(phone).post(set_phone))
        .route("/api/devices", get(devices))
        .route("/api/devices/{id}", delete(remove_device))
        .route("/api/pair/start", post(start_pairing))
        .route("/api/pair", post(pair))
        .fallback(|| async { Fail(StatusCode::NOT_FOUND, "there is nothing at this address".into()) })
        .method_not_allowed_fallback(|| async { Fail(StatusCode::METHOD_NOT_ALLOWED, "this address can't do that".into()) })
        .layer(axum::middleware::from_fn_with_state(s.clone(), guard))
        .with_state(s)
}

/// Answers until `stop` is ready.
pub async fn serve(s: Arc<Laxmana>, listener: tokio::net::TcpListener, stop: impl Future<Output = ()> + Send + 'static) -> std::io::Result<()> {
    let (app, bus) = (router(s.clone()), s.assistant.bus.clone());
    let (told, end) = tokio::sync::oneshot::channel::<()>();
    let server = axum::serve(listener, app.into_make_service_with_connect_info::<SocketAddr>()).with_graceful_shutdown(async move {
        stop.await;
        bus.close(); // the live connections, or this would wait for every open page
        let _ = told.send(());
    });
    tokio::select! {
        r = server.into_future() => r,
        () = async { let _ = end.await; tokio::time::sleep(Duration::from_secs(3)).await } => Ok(()),
    }
}

// ---------------------------------------------------------------- what is going on

async fn status(State(s): App, Extension(you): Extension<You>) -> Json<Value> {
    let mut names: Vec<&str> = tools::everything().map(|t| t.name).collect();
    names.sort_unstable();
    Json(json!({"you": {"name": you.name, "owner": you.owner}, "version": env!("CARGO_PKG_VERSION"), "autonomous": s.world().settings().autonomous, "model": services::describe(&s.world().settings()), "tools": names,
        "phone_access": s.lan.read().unwrap_or_else(|e| e.into_inner()).is_some(), "busy": s.assistant.busy_chats(), "voice": crate::voice::describe(&s.world().settings())}))
}

struct Live {
    s: Arc<Laxmana>,
    you: You,
    events: Receiver<Value>,
    first: VecDeque<String>,
}

/// Everything that happens, as it happens.
async fn events(State(s): App, Extension(you): Extension<You>, Query(q): Query<HashMap<String, String>>, headers: axum::http::HeaderMap) -> impl IntoResponse {
    if you.owner && headers.get(header::USER_AGENT).and_then(|v| v.to_str().ok()).is_some_and(|v| v.ends_with(" Laxmana")) {
        eprintln!("Laxmana's own window opened the page"); // for the log, if somebody sees an empty window
    }
    let drafts = q.get("drafts").is_some_and(|d| d == "1" || d == "true");
    let events = s.assistant.bus.listen(drafts);
    let mut first = VecDeque::from(["event: ready\ndata: {}\n\n".to_owned()]);
    if drafts { // for a page that opens in the middle of an answer
        first.extend(s.assistant.drafts().iter().map(|d| format!("data: {d}\n\n")));
    }
    let stream = futures_util::stream::unfold(Live { s, you, events, first }, |mut l| async move {
        let text = match l.first.pop_front() {
            Some(text) => text,
            None => match tokio::time::timeout(Duration::from_secs(15), l.events.recv()).await {
                Ok(None) => return None, // stuck, or Laxmana stops
                Ok(Some(e)) => format!("data: {e}\n\n"),
                Err(_) => ": ping\n\n".into(),
            },
        };
        l.s.who(&l.you.token, l.you.from)?; // a phone that was removed loses its open connection too
        Some((Ok::<_, std::convert::Infallible>(text), l))
    });
    ([(header::CONTENT_TYPE, "text/event-stream; charset=utf-8")], Body::from_stream(stream))
}

async fn figures(State(s): App, _: Owner) -> Answer {
    let mut v = tokio::task::spawn_blocking(tools::system::figures).await.map_err(|e| Fail::from(anyhow::anyhow!(e)))?;
    v["next"] = s.store().reminders()?.into_iter().next().unwrap_or_default();
    Ok(Json(v))
}

// ---------------------------------------------------------------- chats

#[derive(Deserialize)]
struct Said {
    session_id: String,
    text: String,
    #[serde(default)]
    media: Vec<String>,
}

async fn chat(State(s): App, In(m): In<Said>) -> Result<Response, Fail> {
    let id = chat_name(&m.session_id)?;
    at_most(&m.text, LONGEST_MESSAGE, "a message")?;
    if m.text.trim().is_empty() && m.media.is_empty() {
        return Err(wrong("write something first"));
    }
    if m.media.len() > pictures::MOST {
        return Err(wrong(format!("one message can have {} pictures", pictures::MOST)));
    }
    let media = s.store().waiting_media(id, &m.media)?.ok_or_else(|| not_now("the pictures are gone. Add them again"))?;
    let started = s.assistant.hear(id, &m.text, media)?;
    Ok((StatusCode::ACCEPTED, Json(if started { json!({"started": true}) } else { json!({"started": false, "added": true}) })).into_response())
}

/// One picture for the next message in this chat, as the body of the request.
async fn add_media(State(s): App, Query(q): Query<HashMap<String, String>>, request: Request) -> Answer {
    let id = chat_name(q.get("session_id").map_or("", String::as_str))?.to_owned();
    let label = q.get("label").map_or("Picture".to_owned(), |l| l.split_whitespace().collect::<Vec<_>>().join(" "));
    at_most(&label, 120, "the name of a picture")?;
    let data = body(request, pictures::LARGEST, "this picture is too big").await?;
    let (mime, tokens) = pictures::check(&data).map_err(wrong)?;
    Ok(Json(json!({"id": s.store().add_media(&id, if label.is_empty() { "Picture" } else { &label }, mime, tokens, &data)?})))
}

async fn media(State(s): App, Path(id): Path<String>) -> Result<Response, Fail> {
    let (mime, data) = s.store().media(&id)?.ok_or_else(|| Fail(StatusCode::NOT_FOUND, "no such picture".into()))?;
    Ok(([(header::CONTENT_TYPE, mime)], data).into_response())
}

async fn chats(State(s): App) -> Answer {
    Ok(Json(json!(s.store().chats()?)))
}

async fn messages(State(s): App, Path(id): Path<String>, Query(q): Query<HashMap<String, String>>) -> Answer {
    let before = q.get("before").map_or(Ok(i64::MAX), |b| number(b))?;
    Ok(Json(json!(s.store().messages(&id, AT_ONCE, before)?)))
}

async fn stop(State(s): App, Path(id): Path<String>) -> Json<Value> {
    s.assistant.stop(&id);
    Json(json!({"ok": true}))
}

async fn delete_chat(State(s): App, _: Owner, Path(id): Path<String>) -> Answer {
    if s.assistant.busy(&id) {
        return Err(not_now("press Stop in that chat first"));
    }
    s.store().delete_chat(&id)?;
    s.send(json!({"type": "chat_deleted", "session_id": id}));
    Ok(Json(json!({"ok": true})))
}

// ---------------------------------------------------------------- questions to the user

async fn approvals(State(s): App) -> Json<Value> {
    Json(json!(s.assistant.gate.open_requests()))
}

#[derive(Deserialize)]
struct Verdict {
    digest: String,
    approve: bool,
}

async fn answer(State(s): App, Extension(you): Extension<You>, Path(id): Path<String>, In(v): In<Verdict>) -> Answer {
    let who = if you.owner { you.name } else { format!("phone: {}", you.name) };
    match s.assistant.gate.answer(&id, &v.digest, v.approve, &who) {
        "ok" => Ok(Json(json!({"ok": true}))),
        "gone" => Err(Fail(StatusCode::GONE, "gone".into())),
        other => Err(not_now(other)),
    }
}

// ---------------------------------------------------------------- lists

async fn memory(State(s): App) -> Answer {
    Ok(Json(s.store().facts()?.into_iter().map(|(id, fact)| json!({"id": id, "fact": fact})).collect()))
}

async fn forget(State(s): App, Path(id): Path<String>) -> Answer {
    s.store().forget(number(&id)?)?;
    Ok(Json(json!({"ok": true})))
}

async fn reminders(State(s): App) -> Answer {
    Ok(Json(json!(s.store().reminders()?)))
}

async fn cancel_reminder(State(s): App, Path(id): Path<String>) -> Answer {
    s.store().delete_reminder(number(&id)?)?;
    Ok(Json(json!({"ok": true})))
}

async fn audit(State(s): App) -> Answer {
    Ok(Json(json!(s.store().audit_rows(100)?)))
}

async fn changed_files(State(s): App, _: Owner) -> Json<Value> {
    let mut newest: Vec<Value> = vec![];
    for row in tools::files::history(&s.world().settings()) {
        if newest.len() < 100 && newest.iter().all(|n| n["path"] != row["path"]) {
            newest.push(row);
        }
    }
    Json(json!(newest))
}

#[derive(Deserialize)]
struct Restore {
    session_id: String,
    path: String,
}

/// Asks like any other action, so the user sees first what will change.
async fn restore(State(s): App, _: Owner, In(r): In<Restore>) -> Result<Response, Fail> {
    chat_name(&r.session_id)?;
    at_most(&r.path, 500, "a path")?;
    tokio::spawn(async move {
        let result = s.assistant.gate.run(&r.session_id, "restore_file", &json!({"path": r.path}), &mut Ledger::default()).await;
        s.send(json!({"type": "notice", "detail": if result["ok"] == true { "File restored.".to_owned() } else { format!("Not restored: {}", result["error"].as_str().unwrap_or_default()) }}));
    });
    Ok((StatusCode::ACCEPTED, Json(json!({"asked": true}))).into_response())
}

// ---------------------------------------------------------------- settings

#[derive(Deserialize)]
struct Text {
    text: String,
}

async fn instructions(State(s): App, _: Owner) -> Json<Value> {
    Json(json!({"text": s.world().settings().instructions}))
}

async fn set_instructions(State(s): App, _: Owner, In(t): In<Text>) -> Answer {
    at_most(&t.text, 2000, "the instructions")?;
    s.world().change(&["instructions"], |x| x.instructions = t.text.trim().to_owned())?;
    Ok(Json(json!({"text": s.world().settings().instructions})))
}

async fn autonomous(State(s): App, _: Owner) -> Json<Value> {
    Json(json!({"on": s.world().settings().autonomous}))
}

#[derive(Deserialize)]
struct Switch {
    on: bool,
}

/// Whether tools run without asking. Remembered for the next start.
async fn set_autonomous(State(s): App, _: Owner, In(a): In<Switch>) -> Answer {
    s.world().change(&["autonomous"], |x| x.autonomous = a.on)?;
    s.send(json!({"type": "autonomous", "on": a.on}));
    Ok(Json(json!({"on": a.on})))
}

fn newest(s: &Laxmana) -> Result<Arc<Updates>, Fail> {
    s.updates.get().cloned().ok_or_else(|| not_now("updates are not possible here"))
}

async fn update(State(s): App, _: Owner) -> Answer {
    Ok(Json(newest(&s)?.describe()))
}

async fn look_for_update(State(s): App, _: Owner) -> Answer {
    let u = newest(&s)?;
    u.look().await.map_err(not_now)?;
    Ok(Json(u.describe()))
}

async fn look_every_day(State(s): App, _: Owner, In(a): In<Switch>) -> Answer {
    let u = newest(&s)?;
    s.world().change(&["check_updates"], |x| x.check_updates = a.on)?;
    u.automatic(a.on);
    Ok(Json(u.describe()))
}

#[derive(Deserialize)]
struct Version {
    version: String,
}

/// Only the owner's button gets here, never the model. The page shows how far it is.
async fn install_update(State(s): App, _: Owner, In(v): In<Version>) -> Answer {
    let u = newest(&s)?;
    if !s.assistant.busy_chats().is_empty() || !s.assistant.gate.open_requests().is_empty() {
        return Err(not_now("wait for the current answer first"));
    }
    let job = u.clone();
    // On its own, so that it goes on when the page is closed.
    tokio::spawn(async move { job.install(&v.version).await }).await.map_err(|e| Fail::from(anyhow::anyhow!(e)))?.map_err(not_now)?;
    Ok(Json(u.describe()))
}

// ---------------------------------------------------------------- phones

async fn phone(State(s): App, _: Owner) -> Json<Value> {
    let lan = s.lan.read().unwrap_or_else(|e| e.into_inner()).clone();
    let addresses = tokio::task::spawn_blocking(move || s.phones.addresses()).await.unwrap_or_default();
    Json(json!({"on": lan.is_some(), "url": lan.map_or(String::new(), |l| l.url), "addresses": addresses}))
}

#[derive(Deserialize)]
struct Access {
    on: bool,
    #[serde(default)]
    address: String,
}

/// Lets paired phones in from this computer's own network, or shuts them all out. Remembered for the next start.
async fn set_phone(State(s): App, o: Owner, In(a): In<Access>) -> Answer {
    let picked = if a.on {
        let picked = s.phones.open(&s, &a.address).await.map_err(not_now)?;
        s.phones.follow(&s);
        picked
    } else {
        s.phones.close(&s).await;
        String::new()
    };
    s.world().change(&["phone_access", "phone_address"], |c| (c.phone_access, c.phone_address) = (a.on, picked))?;
    Ok(phone(State(s), o).await)
}

async fn devices(State(s): App, _: Owner) -> Answer {
    Ok(Json(json!(s.store().devices()?)))
}

async fn remove_device(State(s): App, _: Owner, Path(id): Path<String>) -> Answer {
    s.store().revoke(number(&id)?)?;
    Ok(Json(json!({"ok": true})))
}

async fn start_pairing(State(s): App, _: Owner) -> Answer {
    let lan = s.lan.read().unwrap_or_else(|e| e.into_inner()).clone().ok_or_else(|| not_now("phone access is off. Turn it on first"))?;
    let code: String = (0..10).map(|_| LETTERS[rand::random_range(0..LETTERS.len())] as char).collect();
    let until = now() + PAIR_SECONDS;
    *s.pairing.lock().unwrap_or_else(|e| e.into_inner()) = Pairing { code: code.clone(), until, tries: 0 };
    let mut what = url::form_urlencoded::Serializer::new(String::new());
    what.append_pair("u", &lan.url).append_pair("c", &code).append_pair("f", &lan.fingerprint);
    if !lan.name.is_empty() {
        what.append_pair("n", &lan.name);
    }
    let link = format!("laxmana://pair?{}", what.finish());
    Ok(Json(json!({"link": link, "expires": until, "qr": qr(&link)?})))
}

fn qr(text: &str) -> anyhow::Result<String> {
    use base64::Engine;
    let picture = qrcode::QrCode::with_error_correction_level(text, qrcode::EcLevel::M)?.render::<qrcode::render::svg::Color>().min_dimensions(300, 300).build();
    Ok(format!("data:image/svg+xml;base64,{}", base64::engine::general_purpose::STANDARD.encode(picture)))
}

#[derive(Deserialize)]
struct Pair {
    code: String,
    name: String,
}

/// The only door that is open to strangers.
async fn pair(State(s): App, request: Request) -> Answer {
    let data = body(request, 2000, "this is too big").await?;
    let p: Pair = serde_json::from_slice(&data).map_err(|_| wrong("something is missing or wrong in this request"))?;
    {
        let mut open = s.pairing.lock().unwrap_or_else(|e| e.into_inner());
        open.tries = open.tries.saturating_add(1);
        let good = !open.code.is_empty() && now() < open.until && open.tries <= PAIR_TRIES && sha256(p.code.to_uppercase()) == sha256(&open.code);
        if good || open.tries >= PAIR_TRIES {
            open.code.clear(); // it works once
        }
        if !good {
            return Err(Fail(StatusCode::FORBIDDEN, "wrong or expired code".into()));
        }
    }
    let name = safe::visible(&p.name.split_whitespace().collect::<Vec<_>>().join(" "));
    let name = match crate::gate::start(&name, 60) { "" => "Phone", n => n };
    let token = s.store().add_device(name)?;
    s.send(json!({"type": "paired", "name": name}));
    Ok(Json(json!({"token": token})))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn place() -> (tempfile::TempDir, Arc<Laxmana>) {
        let dir = tempfile::tempdir().unwrap();
        let s = Settings { data_dir: dir.path().into(), roots: vec![dir.path().into()], ..Default::default() };
        (dir, Laxmana::open(s).unwrap())
    }

    #[test]
    fn the_owners_token_works_only_from_this_computer() {
        let (_d, s) = place();
        let from = |ip: &str| s.who(&s.token, ip.parse().unwrap()).is_some_and(|y| y.owner);
        assert!(from("127.0.0.1") && from("::ffff:127.0.0.1"));
        assert!(!from("192.168.1.20") && !from("10.0.0.2"));
        assert!(s.who("", "127.0.0.1".parse().unwrap()).is_none() && s.who("x", "127.0.0.1".parse().unwrap()).is_none());
        let phone = s.store().add_device("Phone").unwrap();
        assert!(s.who(&phone, "192.168.1.20".parse().unwrap()).is_some_and(|y| !y.owner));
        assert_eq!(s.world().hide(&format!("http://127.0.0.1/#{}", s.token)), "http://127.0.0.1/#[REDACTED]");
    }

    #[tokio::test]
    async fn a_code_pairs_one_phone_and_five_wrong_ones_end_it() {
        let (_d, s) = place();
        assert!(start_pairing(State(s.clone()), Owner).await.is_err(), "phone access is off");
        *s.lan.write().unwrap() = Some(Lan { url: "https://192.168.1.2:47811".into(), fingerprint: "ab".into(), name: "laptop.local".into() });
        let try_it = |code: String| pair(State(s.clone()), Request::new(Body::from(json!({"code": code, "name": " My\u{202e}  phone "}).to_string())));
        let code = |link: &Value| url::Url::parse(link["link"].as_str().unwrap()).unwrap().query_pairs().find(|(k, _)| k == "c").unwrap().1.into_owned();

        let Json(link) = start_pairing(State(s.clone()), Owner).await.unwrap();
        assert!(link["link"].as_str().unwrap().contains("u=https%3A%2F%2F192.168.1.2%3A47811") && link["qr"].as_str().unwrap().starts_with("data:image/svg+xml;base64,"));
        let Json(token) = try_it(code(&link).to_lowercase()).await.unwrap();
        assert!(s.store().device_for(token["token"].as_str().unwrap()).unwrap().is_some_and(|n| n.contains("phone") && !n.contains('\u{202e}')));
        assert_eq!(try_it(code(&link)).await.unwrap_err().0, StatusCode::FORBIDDEN, "works once");

        let Json(link) = start_pairing(State(s.clone()), Owner).await.unwrap();
        for _ in 0..5 {
            assert!(try_it("WRONG".into()).await.is_err());
        }
        assert!(try_it(code(&link)).await.is_err(), "too many tries");
    }
}
