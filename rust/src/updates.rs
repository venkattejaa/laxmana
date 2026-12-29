//! Finds out whether there is a newer Laxmana, and fetches it when the owner says so.
//!
//! Once a day it asks GitHub for the newest release. It says nothing about the user or this computer, and can be turned off in About. A new
//! version is only installed if packaging/sign_release.py signed it on the maintainer's computer. So somebody who takes over the GitHub
//! account can announce a version, but Laxmana won't install it. The model has no tool for any of this, and no phone can.

use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::Duration;

use base64::{Engine as _, engine::general_purpose::STANDARD};
use futures_util::future::BoxFuture;
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use tokio::io::AsyncWriteExt;

use crate::bus::Bus;

const NOW: &str = env!("CARGO_PKG_VERSION");
const PAGE: &str = "https://github.com/venkattejaa/laxmana/releases/latest";
/// packaging/try_rust.py builds a copy that asks its own small server, knows another key and presses the button by itself. No release has these.
const TEST_FEED: Option<&str> = option_env!("LAXMANA_TEST_UPDATE_FEED");
const TEST_KEY: Option<&str> = option_env!("LAXMANA_TEST_UPDATE_KEY");
const FEED: &str = "https://api.github.com/repos/venkattejaa/laxmana/releases/latest";
/// Who may sign. The other half is only on the maintainer's computer.
const KEY: &str = "X7pFihmROeLYoXbagDUtOoBlFuvkrwU+yB1LgmL3gaM=";
const SIGNED: &str = "laxmana-update.json";
const SYSTEM: &str = if cfg!(windows) { "windows" } else if cfg!(target_os = "macos") { "mac" } else { "" };
const FIRST: Duration = Duration::from_secs(if TEST_FEED.is_some() { 1 } else { 20 });
const AGAIN: Duration = Duration::from_secs(24 * 3600);
/// The new version ends this program long before that.
const STUCK: Duration = Duration::from_secs(180);
const LARGEST: u64 = 500_000_000;
const NOT_DESCRIBED: &str = "The new version is not described the way it should be, so it was not installed.";

/// Lets Laxmana.exe or Laxmana.app install the file.
pub type HandOver = Box<dyn Fn(PathBuf) -> BoxFuture<'static, ()> + Send + Sync>;

/// 0.10.2 is newer than 0.9.9.
fn numbers(version: &str) -> Option<[u32; 3]> {
    let parts: Vec<&str> = version.strip_prefix('v').unwrap_or(version).split('.').collect();
    let good = |p: &&str| (1..=4).contains(&p.len()) && p.bytes().all(|b| b.is_ascii_digit());
    if parts.len() != 3 || !parts.iter().all(good) {
        return None;
    }
    Some([parts[0].parse().ok()?, parts[1].parse().ok()?, parts[2].parse().ok()?])
}

fn newer(version: &str) -> bool {
    numbers(version) > numbers(NOW)
}

/// The version that ran here last time, if it was an older one. The file then holds this version. used: Laxmana has worked here before.
pub fn version_before(file: &Path, used: bool) -> String {
    let before = match std::fs::read_to_string(file) {
        Ok(said) if numbers(said.trim()).is_some_and(|n| Some(n) < numbers(NOW)) => said.trim().to_owned(),
        Ok(_) => String::new(),
        Err(_) if used && !file.exists() => "an older version".into(),
        Err(_) => String::new(),
    };
    let _ = std::fs::write(file, NOW);
    before
}

struct File {
    name: String,
    size: u64,
    sha256: String,
}

/// What was signed: the version and the file for this system. Everything in it is checked here.
fn opened(text: &[u8], key: &str) -> Result<(String, Option<File>), String> {
    let read = || -> Option<(Vec<u8>, Vec<u8>, Vec<u8>)> {
        let outer: Value = serde_json::from_slice(text).ok()?;
        Some((STANDARD.decode(outer["signed"].as_str()?).ok()?, STANDARD.decode(outer["signature"].as_str()?).ok()?, STANDARD.decode(key).ok()?))
    };
    let (inner, signature, key) = read().ok_or(NOT_DESCRIBED)?;
    ring::signature::UnparsedPublicKey::new(&ring::signature::ED25519, key).verify(&inner, &signature)
        .map_err(|_| "The new version is not signed by Laxmana's maintainer, so it was not installed.")?;
    let what = || -> Option<(String, Option<File>)> {
        let what: Value = serde_json::from_slice(&inner).ok()?;
        let version = what["version"].as_str().filter(|v| numbers(v).is_some())?.to_owned();
        let mut mine = None;
        for (system, f) in what["files"].as_object()? {
            let (name, size, sha256) = (f["name"].as_str()?, f["size"].as_u64()?, f["sha256"].as_str()?);
            let good = (1..=100).contains(&name.len()) && !name.starts_with('.') && name.bytes().all(|b| b.is_ascii_alphanumeric() || b"_.-".contains(&b))
                && sha256.len() == 64 && sha256.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)) && (1..=LARGEST).contains(&size);
            if !good {
                return None;
            }
            if system == SYSTEM {
                mine = Some(File { name: name.into(), size, sha256: sha256.into() });
            }
        }
        Some((version, mine))
    };
    what().ok_or_else(|| NOT_DESCRIBED.into())
}

#[derive(Default)]
struct News {
    version: String,
    notes: String,
    problem: String,
    assets: Map<String, Value>,
    wanted: bool,
    /// While it is fetched.
    percent: Option<u64>,
    /// Handed over.
    ready: bool,
}

pub struct Updates {
    folder: PathBuf,
    before: String,
    feed: String,
    key: String,
    bus: Arc<Bus>,
    hand_over: Option<HandOver>,
    news: Mutex<News>,
    client: reqwest::Client,
}

impl Updates {
    /// Without hand_over (not started by Laxmana.exe or Laxmana.app) there is only the news.
    pub fn new(folder: PathBuf, before: String, wanted: bool, bus: Arc<Bus>, hand_over: Option<HandOver>) -> Arc<Updates> {
        Arc::new(Updates::with(folder, before, wanted, bus, hand_over, TEST_FEED.unwrap_or(FEED), TEST_KEY.unwrap_or(KEY)))
    }

    fn with(folder: PathBuf, before: String, wanted: bool, bus: Arc<Bus>, hand_over: Option<HandOver>, feed: &str, key: &str) -> Updates {
        let mut client = reqwest::Client::builder().user_agent("Laxmana").connect_timeout(Duration::from_secs(30)).read_timeout(Duration::from_secs(30));
        if feed.starts_with("http://127.0.0.1") {
            client = client.no_proxy();
        }
        Updates { folder, before, feed: feed.into(), key: key.into(), bus, hand_over, news: Mutex::new(News { wanted, ..Default::default() }), client: client.build().expect("a web client") }
    }

    fn news(&self) -> MutexGuard<'_, News> {
        self.news.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn tell(&self) {
        self.bus.send(json!({"type": "update"}));
    }

    fn can_install(&self, n: &News) -> bool {
        !n.version.is_empty() && self.hand_over.is_some() && !SYSTEM.is_empty() && n.assets.contains_key(SIGNED)
    }

    pub fn describe(&self) -> Value {
        let n = self.news();
        json!({"now": NOW, "before": self.before, "newest": n.version, "notes": n.notes, "page": PAGE, "automatic": n.wanted, "problem": n.problem,
               "can_install": self.can_install(&n), "percent": n.percent, "installing": n.ready})
    }

    pub fn automatic(&self, on: bool) {
        self.news().wanted = on;
    }

    pub async fn run(self: Arc<Self>) {
        tokio::time::sleep(FIRST).await;
        loop {
            let (idle, wanted) = { let n = self.news(); (n.percent.is_none() && !n.ready, n.wanted) };
            if idle {
                self.tidy(); // this version came from there, and the file is large
            }
            if wanted {
                let _ = self.look().await; // no network now is no news. The owner sees problems only after asking
            }
            if TEST_FEED.is_some() {
                let version = self.news().version.clone();
                if let Err(why) = self.clone().install(&version).await {
                    eprintln!("the update did not work: {why}");
                }
            }
            tokio::time::sleep(AGAIN).await;
        }
    }

    /// The folder is only ever filled by fetch().
    fn tidy(&self) {
        for old in std::fs::read_dir(&self.folder).into_iter().flatten().flatten() {
            let _ = std::fs::remove_file(old.path()); // the installer may still be at work
        }
    }

    /// Asks GitHub.
    pub async fn look(&self) -> Result<(), String> {
        let answer = self.client.get(&self.feed).header("Accept", "application/vnd.github+json").timeout(Duration::from_secs(30)).send().await
            .and_then(reqwest::Response::error_for_status).map_err(|_| "GitHub could not be reached. Try again later.")?;
        let bad = "GitHub's answer could not be read. Try again later.";
        let found: Value = answer.json().await.map_err(|_| bad)?;
        let version = found["tag_name"].as_str().map(|v| v.trim_start_matches('v').to_owned()).filter(|v| numbers(v).is_some()).ok_or(bad)?;
        let assets = found["assets"].as_array().ok_or(bad)?.iter().filter_map(|a| Some((a["name"].as_str()?.to_owned(), a["browser_download_url"].clone()))).collect();
        let changed = {
            let mut n = self.news();
            let before = n.version.clone();
            n.problem.clear();
            (n.version, n.assets, n.notes) = if newer(&version) { (version, assets, crate::gate::start(found["body"].as_str().unwrap_or(""), 20_000).to_owned()) } else { Default::default() };
            n.version != before
        };
        if changed {
            self.tell();
        }
        Ok(())
    }

    /// The owner pressed the button for exactly this version.
    pub async fn install(self: Arc<Self>, version: &str) -> Result<(), String> {
        {
            let mut n = self.news();
            if n.percent.is_some() || n.ready {
                return Err("The update is already on its way.".into());
            }
            if version != n.version || !self.can_install(&n) {
                return Err("This version can't be installed from here. Get it from the download page.".into());
            }
            (n.problem, n.percent) = (String::new(), Some(0));
        }
        self.tell();
        let done = self.fetch(version).await;
        {
            let mut n = self.news();
            n.percent = None;
            match &done {
                Ok(_) => n.ready = true,
                Err(why) => n.problem = why.clone(),
            }
        }
        self.tell();
        if let Some(hand_over) = &self.hand_over {
            hand_over(done?).await;
        }
        let me = self.clone();
        tokio::spawn(async move { // if the installer did not do its work, the page must not say "ready" for ever
            tokio::time::sleep(STUCK).await;
            {
                let mut n = me.news();
                (n.ready, n.problem) = (false, "The update did not start, so nothing was changed. Try again, or get it from the download page.".into());
            }
            me.tell();
        });
        Ok(())
    }

    async fn get(&self, name: &str) -> Result<reqwest::Response, String> {
        let url = self.news().assets.get(name).and_then(Value::as_str).unwrap_or_default().to_owned();
        self.client.get(url).send().await.and_then(reqwest::Response::error_for_status).map_err(|_| no_download())
    }

    async fn fetch(&self, version: &str) -> Result<PathBuf, String> {
        let mut about = vec![];
        let mut answer = self.get(SIGNED).await?;
        while let Some(piece) = answer.chunk().await.map_err(|_| no_download())? {
            about.extend_from_slice(&piece);
            if about.len() > 20_000 {
                return Err(NOT_DESCRIBED.into());
            }
        }
        let (signed, file) = opened(&about, &self.key)?;
        // The signature covers the version, so an old one with a known hole can't come back under a new name.
        if signed != version || !newer(&signed) {
            return Err("The signed version is not the one that was announced, so it was not installed.".into());
        }
        let file = file.filter(|f| self.news().assets.contains_key(&f.name)).ok_or("This version has no file for your system yet.")?;
        std::fs::create_dir_all(&self.folder).map_err(|_| no_download())?;
        self.tidy();
        let (path, part) = (self.folder.join(&file.name), self.folder.join("fetching"));
        let mut out = tokio::fs::File::create(&part).await.map_err(|_| no_download())?;
        let (mut size, mut digest, mut answer) = (0u64, Sha256::new(), self.get(&file.name).await?);
        while let Some(piece) = answer.chunk().await.map_err(|_| no_download())? {
            size += piece.len() as u64;
            if size > file.size {
                break;
            }
            digest.update(&piece);
            out.write_all(&piece).await.map_err(|_| no_download())?;
            let now = Some(size * 100 / file.size);
            let changed = std::mem::replace(&mut self.news().percent, now) != now;
            if changed {
                self.tell();
            }
        }
        out.flush().await.map_err(|_| no_download())?;
        drop(out.into_std().await); // closed before it is renamed
        let found: String = digest.finalize().iter().map(|b| format!("{b:02x}")).collect();
        if size != file.size || found != file.sha256 {
            let _ = std::fs::remove_file(&part);
            return Err("The download is not the signed file, so it was not installed.".into());
        }
        std::fs::rename(&part, &path).map_err(|_| no_download())?;
        Ok(path)
    }
}

fn no_download() -> String {
    "The download did not work. Nothing was changed. Try again later.".into()
}

#[cfg(test)]
mod tests {
    use super::*;
    use ring::signature::{Ed25519KeyPair, KeyPair};

    fn key(n: u8) -> Ed25519KeyPair {
        Ed25519KeyPair::from_seed_unchecked(&[n; 32]).unwrap()
    }
    fn public(k: &Ed25519KeyPair) -> String {
        STANDARD.encode(k.public_key().as_ref())
    }
    fn sign(what: &Value, k: &Ed25519KeyPair) -> Vec<u8> {
        let inner = what.to_string();
        json!({"signed": STANDARD.encode(&inner), "signature": STANDARD.encode(k.sign(inner.as_bytes()).as_ref())}).to_string().into_bytes()
    }

    #[test]
    fn versions_are_numbers() {
        assert!(numbers("v0.10.2") > numbers("0.9.9") && newer("99.0.0") && !newer(NOW) && !newer("0.0.1"));
        for bad in ["", "1.2", "1.2.3.4", "1.2.x", "1.2.-3", "1..3", "vv1.2.3", "1.2.12345"] {
            assert!(numbers(bad).is_none() && !newer(bad), "{bad}");
        }
    }

    #[test]
    fn it_knows_which_version_was_here_before() {
        let dir = tempfile::tempdir().unwrap();
        let f = dir.path().join("version.txt");
        assert_eq!(version_before(&f, false), "");
        assert_eq!(version_before(&f, true), "", "the same one");
        std::fs::write(&f, "0.3.4").unwrap();
        assert_eq!((version_before(&f, true).as_str(), std::fs::read_to_string(&f).unwrap().as_str()), ("0.3.4", NOW));
        std::fs::remove_file(&f).unwrap();
        assert_eq!(version_before(&f, true), "an older version");
    }

    #[test]
    fn only_what_the_maintainer_signed_counts() {
        let good = json!({"version": "99.0.0", "files": {"windows": {"name": "a.exe", "size": 5, "sha256": "a".repeat(64)}}});
        assert_eq!(opened(&sign(&good, &key(1)), &public(&key(1))).unwrap().0, "99.0.0");
        assert!(opened(&sign(&good, &key(2)), &public(&key(1))).err().unwrap().contains("not signed"));
        assert!(opened(b"{}", KEY).is_err() && opened(b"x", KEY).is_err());
        for (name, size, sum) in [("../a.exe", 5, "a".repeat(64)), (".a", 5, "a".repeat(64)), ("a b", 5, "a".repeat(64)), ("a.exe", 0, "a".repeat(64)), ("a.exe", 5, "A".repeat(64)), ("a.exe", 5, "a".repeat(63))] {
            let bad = json!({"version": "99.0.0", "files": {"windows": {"name": name, "size": size, "sha256": sum}}});
            assert!(opened(&sign(&bad, &key(1)), &public(&key(1))).is_err(), "{name} {size}");
        }
    }

    /// packaging/sign_release.py looks for the key there.
    #[test]
    fn both_versions_know_the_same_key() {
        assert!(include_str!("../../laxmana/updates.py").contains(&format!("KEY = \"{KEY}\"")));
    }

    /// A small server in place of GitHub.
    #[cfg(any(windows, target_os = "macos"))]
    async fn site(files: Vec<(&'static str, Vec<u8>)>) -> String {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let root = format!("http://{}", listener.local_addr().unwrap());
        let assets: Vec<Value> = files.iter().map(|(n, _)| json!({"name": n, "browser_download_url": format!("{root}/{n}")})).collect();
        let latest = json!({"tag_name": "v99.0.0", "body": "Newer", "assets": assets});
        let mut app = axum::Router::new().route("/latest", axum::routing::get(move || async move { axum::Json(latest) }));
        for (name, data) in files {
            app = app.route(&format!("/{name}"), axum::routing::get(move || async move { data }));
        }
        tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
        root
    }

    #[cfg(any(windows, target_os = "macos"))]
    async fn try_with(sent: &[u8], signer: u8, version: &str) -> (Result<(), String>, Option<Vec<u8>>, Value) {
        let real = b"a new program".to_vec();
        let sum: String = Sha256::digest(&real).iter().map(|b| format!("{b:02x}")).collect();
        let about = json!({"name": "new.bin", "size": real.len(), "sha256": sum});
        let signed = sign(&json!({"version": version, "files": {"windows": about, "mac": about}}), &key(signer));
        let root = site(vec![("new.bin", sent.to_vec()), (SIGNED, signed)]).await;
        let dir = tempfile::tempdir().unwrap();
        let got = Arc::new(Mutex::new(None));
        let to = got.clone();
        let hand_over: HandOver = Box::new(move |p| { *to.lock().unwrap() = std::fs::read(p).ok(); Box::pin(async {}) });
        let u = Arc::new(Updates::with(dir.path().join("updates"), String::new(), true, Arc::default(), Some(hand_over), &format!("{root}/latest"), &public(&key(1))));
        u.look().await.unwrap();
        assert_eq!(u.describe()["newest"], "99.0.0");
        assert!(u.clone().install("98.0.0").await.is_err(), "not the version that was shown");
        let end = u.clone().install("99.0.0").await;
        let given = got.lock().unwrap().take();
        (end, given, u.describe())
    }

    #[tokio::test]
    #[cfg(any(windows, target_os = "macos"))]
    async fn a_signed_version_is_handed_over_and_nothing_else() {
        let (end, given, now) = try_with(b"a new program", 1, "99.0.0").await;
        assert_eq!((end, given.as_deref(), now["installing"].as_bool()), (Ok(()), Some(&b"a new program"[..]), Some(true)));
        for (sent, signer, version, why) in [(&b"a bad program"[..], 1, "99.0.0", "not the signed file"), (b"a new program and more", 1, "99.0.0", "not the signed file"),
                                             (b"a new program", 2, "99.0.0", "not signed"), (b"a new program", 1, "98.0.0", "not the one that was announced")] {
            let (end, given, now) = try_with(sent, signer, version).await;
            assert!(end.unwrap_err().contains(why) && given.is_none() && now["problem"].as_str().unwrap().contains(why) && now["installing"] == false, "{why}");
        }
    }
}
