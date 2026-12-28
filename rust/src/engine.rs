//! Runs a model with llama.cpp, so that nobody has to install or set up anything else.
//!
//! The installers bring llama.cpp's server along. It is the only program this file starts. Nothing here is a tool, so the model in the chat
//! can't reach it, and no phone can. The server listens only on this computer, on another port each time, and answers only to a key that is
//! new on every start. Its own web page, tools and downloads are off.
//!
//! Each start is a task that owns its process from the beginning to the end. A new one waits until the one before has ended its process.

use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, LazyLock, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use regex::Regex;
use serde_json::{Value, json};
use tokio::process::{Child, Command};
use tokio::sync::watch;

use crate::bus::Bus;
use crate::gguf;
use crate::store::random;
use crate::tools::World;

pub const NOT_THERE: &str = "This copy of Laxmana came without llama.cpp, so it can't run a model itself.";
const ROOM: usize = 16_384; // tokens
const CACHE: usize = 512; // MB for chats that are not open now. llama.cpp's own choice would be 8,192
/// Without a question for this long, it gives the memory back. The next question loads the model again.
const IDLE: Duration = Duration::from_secs(900);
const LOADING: Duration = Duration::from_secs(600); // a slow disk needs minutes for a big model

/// Settings of the user's own llama.cpp could switch on its tools or open it to the network. Keys are nobody's business.
static NOT_FOR_IT: LazyLock<Regex> = LazyLock::new(|| Regex::new("(?i)^(LLAMA|GGML|MTMD|HF|HUGGING)|KEY|TOKEN|SECRET|PASS|CREDENTIAL").expect("a fixed pattern"));
static NO_MEMORY: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)out of memory|OutOf\w*Memory|failed to allocate|unable to allocate|bad_alloc|insufficient memory|cannot allocate").expect("a fixed pattern"));
static TOO_NEW: LazyLock<Regex> = LazyLock::new(|| Regex::new("(?i)unknown model architecture|unknown pre-tokenizer|unsupported model").expect("a fixed pattern"));
static DEVICE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?m)^\s+\w+: (.+) \((\d+) MiB").expect("a fixed pattern"));
/// Graphics inside the processor say how much of the computer's memory they could take, but they are much slower than a real card.
static INSIDE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)Intel|Radeon(\(TM\))? (Vega \d+ )?Graphics|Radeon(\(TM\))? \d{3}M\b|llvmpipe").expect("a fixed pattern"));
/// Of Intel's, only the Arc cards with a letter and three digits are real ones.
static ARC: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)Intel.*\bArc\b.*\b[AB]\d{3}\b").expect("a fixed pattern"));

#[derive(Clone, Debug)]
pub struct Running {
    pub url: String,
    pub key: String,
    /// Tokens.
    pub room: usize,
    /// It can look at pictures.
    pub sees: bool,
}

#[derive(Clone, Debug)]
enum State {
    /// With what went wrong, if something did.
    Off(String),
    Loading,
    Ready(Running),
}

struct Now {
    id: String,
    /// Counts the starts and stops, so that a task knows when its time is over.
    run: u64,
    state: State,
    /// Requests that are being answered, and when the last one was.
    busy: usize,
    used: Instant,
}

/// Gives the model's file and the one for pictures, or says why not.
pub type Files = Box<dyn Fn(&str) -> Result<(PathBuf, Option<PathBuf>), String> + Send + Sync>;

pub struct Engine {
    program: PathBuf,
    files: Files,
    world: Arc<World>,
    bus: Arc<Bus>,
    log: PathBuf,
    record: PathBuf,
    now: Mutex<Now>,
    changed: watch::Sender<u64>,
    /// Held by the task that has a process.
    turn: tokio::sync::Mutex<()>,
    first: AtomicBool,
}

/// The model stays loaded as long as this lives.
pub struct Using {
    pub running: Running,
    engine: Arc<Engine>,
}

impl Drop for Using {
    fn drop(&mut self) {
        let mut now = self.engine.now();
        now.busy -= 1;
        now.used = Instant::now();
    }
}

/// llama.cpp next to this program, or where a developer says.
pub fn usual_program() -> PathBuf {
    if let Some(p) = std::env::var_os("LAXMANA_LLAMA") {
        return p.into();
    }
    let here = std::env::current_exe().ok().and_then(|p| dunce::canonicalize(p).ok()).and_then(|p| p.parent().map(Path::to_owned)).unwrap_or_default();
    here.join("llama").join(if cfg!(windows) { "llama-server.exe" } else { "llama-server" })
}

/// Everything that matters is said here, because some of llama.cpp's own choices don't suit an app like this.
fn arguments(model: &Path, eyes: Option<&Path>, port: u16, sign: Option<u64>) -> Vec<String> {
    let words = |t: &str| t.split(' ').map(str::to_owned).collect::<Vec<_>>();
    let mut a = vec!["--model".to_owned(), model.to_string_lossy().into_owned()];
    match eyes {
        Some(e) => a.extend(["--mmproj".to_owned(), e.to_string_lossy().into_owned()]),
        None => a.push("--no-mmproj".into()),
    }
    a.extend(words(&format!("--host 127.0.0.1 --port {port} --cors-origins localhost --no-ui --no-slots --offline --ctx-size {ROOM} --parallel 1 --cache-ram {CACHE} --reasoning off")));
    if let Some(n) = sign {
        a.extend(["--override-kv".to_owned(), format!("tokenizer.ggml.eom_token_id=int:{n}")]);
    }
    a
}

impl Engine {
    pub fn new(program: PathBuf, files: Files, world: Arc<World>, bus: Arc<Bus>) -> Arc<Engine> {
        let folder = world.settings().data_dir;
        Arc::new(Engine {
            program, files, world, bus, log: folder.join("llama.log"), record: folder.join("llama.json"),
            now: Mutex::new(Now { id: String::new(), run: 0, state: State::Off(String::new()), busy: 0, used: Instant::now() }),
            changed: watch::channel(0).0, turn: tokio::sync::Mutex::new(()), first: AtomicBool::new(true),
        })
    }

    pub fn there(&self) -> bool {
        self.program.is_file()
    }

    fn now(&self) -> MutexGuard<'_, Now> {
        self.now.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn tell(&self) {
        self.changed.send_modify(|n| *n += 1);
        self.bus.send(json!({"type": "builtin"}));
    }

    /// Says why this model can't be used, if so. Does not load it.
    pub fn has(&self, id: &str) -> Result<(), String> {
        if !self.there() {
            return Err(NOT_THERE.into());
        }
        (self.files)(id).map(|_| ())
    }

    /// Which model, "off", "loading" or "ready", and what went wrong.
    pub fn state(&self) -> (String, &'static str, String) {
        let now = self.now();
        let (state, problem) = match &now.state {
            State::Off(p) => ("off", p.clone()),
            State::Loading => ("loading", String::new()),
            State::Ready(_) => ("ready", String::new()),
        };
        (now.id.clone(), state, problem)
    }

    /// Loads the model if it is not loaded yet, and waits for it. Who stops waiting does not stop the loading.
    pub async fn ready(self: &Arc<Self>, id: &str) -> Result<Using, String> {
        let mut changes = self.changed.subscribe();
        let (run, new) = {
            let mut now = self.now();
            now.used = Instant::now();
            let new = now.id != id || matches!(now.state, State::Off(_));
            if new {
                now.run += 1;
                now.id = id.to_owned();
                now.state = State::Loading;
                tokio::spawn(self.clone().keep(now.run, id.to_owned()));
            }
            (now.run, new)
        };
        if new {
            self.tell();
        }
        loop {
            changes.borrow_and_update();
            {
                let mut now = self.now();
                if now.run != run {
                    return Err("Another model was chosen meanwhile.".into());
                }
                match now.state.clone() {
                    State::Loading => {}
                    State::Off(why) => return Err(why),
                    State::Ready(running) => {
                        now.busy += 1;
                        return Ok(Using { running, engine: self.clone() });
                    }
                }
            }
            if changes.changed().await.is_err() {
                return Err("Laxmana is ending.".into());
            }
        }
    }

    /// Returns when the memory is free again.
    pub async fn stop(&self) {
        {
            let mut now = self.now();
            now.run += 1;
            now.id.clear();
            now.state = State::Off(String::new());
        }
        self.tell();
        drop(self.turn.lock().await);
    }

    fn mine(&self, run: u64) -> bool {
        self.now().run == run
    }

    fn set(&self, run: u64, state: State) {
        {
            let mut now = self.now();
            if now.run != run {
                return;
            }
            now.state = state;
            now.used = Instant::now();
        }
        self.tell();
    }

    /// One start, from the beginning to the end of its process.
    async fn keep(self: Arc<Self>, run: u64, id: String) {
        let _turn = self.turn.lock().await;
        if self.first.swap(false, Ordering::Relaxed) {
            let (record, program) = (self.record.clone(), self.program.clone());
            let _ = tokio::task::spawn_blocking(move || end_the_old_one(&record, &program)).await;
        }
        if !self.mine(run) {
            return;
        }
        let mut child = None;
        let mut changes = self.changed.subscribe();
        let key = random(32);
        self.world.private.write().unwrap_or_else(|e| e.into_inner()).push(key.clone()); // so it never reaches a model
        match self.start(run, &id, &key, &mut child).await {
            Ok(Some(running)) => self.set(run, State::Ready(running)),
            Ok(None) => {}
            Err(why) => self.set(run, State::Off(why)),
        }
        let forget = || self.world.private.write().unwrap_or_else(|e| e.into_inner()).retain(|k| *k != key);
        let Some(mut child) = child else { return forget() };
        while self.mine(run) && matches!(self.now().state, State::Ready(_)) {
            tokio::select! {
                _ = child.wait() => self.set(run, State::Off(String::new())), // it stopped by itself. The next question starts it again
                _ = changes.changed() => {}
                () = tokio::time::sleep(IDLE / 30) => {
                    let mut now = self.now();
                    if now.run == run && now.busy == 0 && now.used.elapsed() > IDLE {
                        now.run += 1;
                        now.state = State::Off(String::new());
                        drop(now);
                        self.tell();
                    }
                }
            }
        }
        let _ = child.kill().await;
        let _ = std::fs::remove_file(&self.record);
        forget();
    }

    /// None if something else was wanted meanwhile. The process is in `child` in any case, for the caller to end.
    async fn start(&self, run: u64, id: &str, key: &str, child: &mut Option<Child>) -> Result<Option<Running>, String> {
        let (model, eyes) = (self.files)(id)?;
        if !self.there() {
            return Err(NOT_THERE.into());
        }
        let odd = |e: std::io::Error| format!("llama.cpp could not be started ({e}). Its messages are in {}.", self.log.display());
        let file = model.clone();
        let sign = tokio::task::spawn_blocking(move || gguf::forgotten_sign(&file)).await.unwrap_or_default();
        let port = std::net::TcpListener::bind("127.0.0.1:0").and_then(|l| l.local_addr()).map_err(odd)?.port();
        let log = std::fs::File::create(&self.log).map_err(odd)?;
        let mut c = Command::new(&self.program);
        c.args(arguments(&model, eyes.as_deref(), port, sign)).stdin(Stdio::null()).stdout(log.try_clone().map_err(odd)?).stderr(log).kill_on_drop(true);
        c.env("LLAMA_API_KEY", key); // not on the command line, which other users of the computer can see
        self.surroundings(&mut c, Some("LLAMA_API_KEY"));
        #[cfg(unix)]
        c.process_group(0);
        let process = child.insert(c.spawn().map_err(odd)?);
        #[cfg(windows)]
        ends_with_us::add(process);
        self.remember(process);

        let root = format!("http://127.0.0.1:{port}");
        let client = reqwest::Client::builder().no_proxy().connect_timeout(Duration::from_millis(300)).timeout(Duration::from_secs(5)).build().map_err(|e| e.to_string())?;
        let end = Instant::now() + LOADING;
        loop {
            if let Ok(Some(code)) = process.try_wait() {
                return Err(self.why(code.code()));
            }
            if !self.mine(run) {
                return Ok(None);
            }
            if Instant::now() > end {
                return Err(format!("The model was not ready after {} minutes. Choose a smaller one.", LOADING.as_secs() / 60));
            }
            if client.get(format!("{root}/health")).send().await.is_ok_and(|r| r.status() == 200) { // 503 while it loads
                break;
            }
            tokio::time::sleep(Duration::from_millis(200)).await;
        }
        // Before it gets the key or a word of the chat: is it our own process that has this port? It says so in its log.
        let line = format!("listening on {root}");
        let mut ours = false;
        for _ in 0..20 {
            ours = self.said().lines().any(|l| l.trim_end().ends_with(&line));
            if ours {
                break;
            }
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
        if !ours {
            return Err("Another program answered in place of llama.cpp. Try again.".into());
        }
        let about: Value = async { client.get(format!("{root}/props")).bearer_auth(key).send().await?.error_for_status()?.json().await }.await
            .map_err(|e: reqwest::Error| format!("llama.cpp could not be started ({e}). Its messages are in {}.", self.log.display()))?;
        let room = about["default_generation_settings"]["n_ctx"].as_u64().filter(|n| *n > 0).ok_or("llama.cpp did not say how much this model can take in.")?;
        Ok(Some(Running { url: format!("{root}/v1"), key: key.to_owned(), room: room as usize, sees: about["modalities"]["vision"] == true }))
    }

    fn surroundings(&self, c: &mut Command, but: Option<&str>) {
        for (name, _) in std::env::vars_os() {
            if name.to_str().is_none_or(|n| NOT_FOR_IT.is_match(n) && Some(n) != but) {
                c.env_remove(name);
            }
        }
        if let Some(folder) = self.program.parent() {
            c.current_dir(folder);
        }
        #[cfg(windows)]
        c.creation_flags(0x0800_0000); // no window
    }

    fn said(&self) -> String {
        std::fs::read(&self.log).map(|b| String::from_utf8_lossy(&b).into_owned()).unwrap_or_default()
    }

    fn why(&self, code: Option<i32>) -> String {
        let said = self.said();
        let said = crate::gate::end(&said, 20_000);
        if NO_MEMORY.is_match(said) {
            return "There is not enough free memory for this model now. Close some programs and try again, or choose a smaller model.".into();
        }
        if TOO_NEW.is_match(said) {
            return "This model needs a newer llama.cpp than the one in Laxmana. Choose another model.".into();
        }
        format!("llama.cpp could not load this model (code {}). Its messages are in {}.", code.map_or("unknown".into(), |c| c.to_string()), self.log.display())
    }

    /// If Laxmana crashes, the server may stay behind and keep the memory. The next start then ends it.
    fn remember(&self, child: &Child) {
        if let Some((pid, since)) = child.id().and_then(|pid| Some((pid, look_at(pid)?.0))) {
            let _ = std::fs::write(&self.record, json!({"pid": pid, "since": since}).to_string());
        }
    }

    /// The memory of the biggest graphics card that llama.cpp can use, in MB. 0 without one.
    pub async fn graphics(&self) -> u64 {
        if !self.there() {
            return 0;
        }
        let mut c = Command::new(&self.program);
        c.arg("--list-devices").stdin(Stdio::null()).kill_on_drop(true);
        self.surroundings(&mut c, None);
        let Ok(Ok(out)) = tokio::time::timeout(Duration::from_secs(20), c.output()).await else { return 0 };
        biggest(&(String::from_utf8_lossy(&out.stdout) + String::from_utf8_lossy(&out.stderr)))
    }
}

fn biggest(said: &str) -> u64 {
    DEVICE.captures_iter(said).filter(|c| ARC.is_match(&c[1]) || !INSIDE.is_match(&c[1])).filter_map(|c| c[2].parse().ok()).max().unwrap_or(0)
}

/// When a program started, and which one it is.
fn look_at(pid: u32) -> Option<(u64, Option<PathBuf>)> {
    use sysinfo::{Pid, ProcessRefreshKind, ProcessesToUpdate, System, UpdateKind};
    let (mut s, pid) = (System::new(), Pid::from_u32(pid));
    s.refresh_processes_specifics(ProcessesToUpdate::Some(&[pid]), true, ProcessRefreshKind::nothing().with_exe(UpdateKind::Always));
    s.process(pid).map(|p| (p.start_time(), p.exe().map(Path::to_owned)))
}

/// Ends only what this file started: numbers of programs are used again, so the number alone proves nothing.
fn end_the_old_one(record: &Path, program: &Path) {
    let old: Option<Value> = std::fs::read_to_string(record).ok().and_then(|t| serde_json::from_str(&t).ok());
    let _ = std::fs::remove_file(record);
    let Some((pid, since)) = old.and_then(|o| Some((u32::try_from(o["pid"].as_u64()?).ok()?, o["since"].as_u64()?))) else { return };
    let same = |p: &Path| dunce::canonicalize(p).ok() == dunce::canonicalize(program).ok();
    if look_at(pid).is_some_and(|(started, exe)| started == since && exe.is_some_and(|e| same(&e))) {
        let mut s = sysinfo::System::new();
        s.refresh_processes(sysinfo::ProcessesToUpdate::Some(&[sysinfo::Pid::from_u32(pid)]), true);
        if let Some(p) = s.process(sysinfo::Pid::from_u32(pid)) {
            p.kill();
            p.wait();
        }
    }
}

/// Windows ends the server at the moment we end, also after a crash.
#[cfg(windows)]
mod ends_with_us {
    use std::sync::OnceLock;

    use tokio::process::Child;
    use windows::Win32::Foundation::HANDLE;
    use windows::Win32::System::JobObjects::{AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectExtendedLimitInformation, SetInformationJobObject};

    static JOB: OnceLock<Option<isize>> = OnceLock::new(); // open as long as we live

    fn make() -> windows::core::Result<isize> {
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        unsafe {
            let job = CreateJobObjectW(None, None)?;
            SetInformationJobObject(job, JobObjectExtendedLimitInformation, (&raw const limits).cast(), size_of_val(&limits) as u32)?;
            Ok(job.0 as isize)
        }
    }

    pub fn add(child: &Child) {
        if let (Some(job), Some(process)) = (JOB.get_or_init(|| make().ok()), child.raw_handle()) {
            let _ = unsafe { AssignProcessToJobObject(HANDLE(*job as _), HANDLE(process)) };
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn what_llama_cpp_is_told() {
        let a = arguments(Path::new("m.gguf"), Some(Path::new("mmproj.gguf")), 5, Some(7)).join(" ");
        assert_eq!(a, "--model m.gguf --mmproj mmproj.gguf --host 127.0.0.1 --port 5 --cors-origins localhost --no-ui --no-slots --offline --ctx-size 16384 --parallel 1 --cache-ram 512 --reasoning off \
                       --override-kv tokenizer.ggml.eom_token_id=int:7");
        assert!(arguments(Path::new("m"), None, 5, None).join(" ").starts_with("--model m --no-mmproj --host 127.0.0.1 "));
        for name in ["LLAMA_ARG_HOST", "GGML_X", "HF_TOKEN", "GROQ_API_KEY", "MY_PASSWORD"] {
            assert!(NOT_FOR_IT.is_match(name), "{name}");
        }
        assert!(!NOT_FOR_IT.is_match("PATH") && !NOT_FOR_IT.is_match("SystemRoot"));
    }

    #[test]
    fn only_real_graphics_cards_count() {
        let said = |name: &str| format!("Available devices:\n  Vulkan0: {name} (8000 MiB, 7000 MiB free)\n");
        for real in ["NVIDIA GeForce RTX 5050 Laptop GPU", "Intel(R) Arc(TM) A770 Graphics", "AMD Radeon RX 7800 XT", "Apple M3"] {
            assert_eq!(biggest(&said(real)), 8000, "{real}");
        }
        for inside in ["Intel(R) UHD Graphics", "Intel(R) Arc(TM) Graphics", "AMD Radeon(TM) Graphics", "AMD Radeon 780M", "llvmpipe (LLVM 15)"] {
            assert_eq!(biggest(&said(inside)), 0, "{inside}");
        }
        assert_eq!(biggest(&(said("NVIDIA A") + "  Vulkan1: NVIDIA B (24000 MiB, 1 MiB free)")), 24_000);
        assert_eq!(biggest("Available devices:\n"), 0);
    }
}
