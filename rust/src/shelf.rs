//! The models that Laxmana runs itself: a short list to download, and model files that are already on this computer.
//!
//! A download starts only when the owner presses the button. It asks huggingface.co for one exact version of each file, and the file is
//! used only if its SHA-256 is the one written here. The model in the chat has no tool for any of this, and no phone can do it.

use std::path::{Path, PathBuf};
use std::sync::{Arc, LazyLock, Mutex, MutexGuard};
use std::time::Duration;

use futures_util::StreamExt;
use regex::Regex;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use tokio::io::AsyncWriteExt;
use tokio::task::{AbortHandle, JoinHandle};

use crate::bus::Bus;
use crate::config::{Settings, home};
use crate::connect::NOT_CHAT;
use crate::tools::World;

const GB: u64 = 1_000_000_000;
/// A model file below this has about 3 billion parameters or fewer.
const SMALL: u64 = 2 * GB;
const SPARE: u64 = 2 * GB; // stays free on the disk
const TRIES: u32 = 6; // in a row without getting anything
/// llama.cpp finds the other parts of a big model by itself.
static PART: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"-(\d{5})-of-\d{5}$").expect("a fixed pattern"));

pub struct File {
    pub name: &'static str,
    pub size: u64,
    pub sha256: &'static str,
}

pub struct Ready {
    pub id: &'static str,
    pub name: &'static str,
    pub about: &'static str,
    /// MB of a graphics card, or of a Mac, that hold all of it.
    pub memory: u64,
    pub repo: &'static str,
    pub revision: &'static str,
    /// The model, and the part that looks at pictures.
    pub files: [File; 2],
}

/// All by Qwen, under the Apache 2.0 licence, in the form that Unsloth made for llama.cpp. From small to big.
pub const MODELS: &[Ready] = &[
    Ready { id: "qwen3.5-2b", name: "Qwen 3.5 2B", about: "Small and quick. For older computers.", memory: 4_000, repo: "unsloth/Qwen3.5-2B-GGUF", revision: "f6d5376be1edb4d416d56da11e5397a961aca8ae", files: [
        File { name: "Qwen3.5-2B-Q4_K_M.gguf", size: 1_280_835_840, sha256: "aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223" },
        File { name: "mmproj-F16.gguf", size: 668_227_264, sha256: "7035e9cb8d7c6a9681d07eef9a364783e86ea4cd73faab2eabb4f43a101830c7" }] },
    Ready { id: "qwen3.5-4b", name: "Qwen 3.5 4B", about: "Understands more, and still quick on most graphics cards.", memory: 6_000, repo: "unsloth/Qwen3.5-4B-GGUF", revision: "e87f176479d0855a907a41277aca2f8ee7a09523", files: [
        File { name: "Qwen3.5-4B-Q4_K_M.gguf", size: 2_740_937_888, sha256: "00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4" },
        File { name: "mmproj-F16.gguf", size: 672_423_616, sha256: "cd88edcf8d031894960bb0c9c5b9b7e1fea6ebee02b9f7ce925a00d12891f864" }] },
    Ready { id: "qwen3.5-9b", name: "Qwen 3.5 9B", about: "The best answers of the three. For a strong graphics card, or a Mac with 24 GB or more.", memory: 11_500, repo: "unsloth/Qwen3.5-9B-GGUF", revision: "3885219b6810b007914f3a7950a8d1b469d598a5", files: [
        File { name: "Qwen3.5-9B-Q4_K_M.gguf", size: 5_680_522_464, sha256: "03b74727a860a56338e042c4420bb3f04b2fec5734175f4cb9fa853daf52b7e8" },
        File { name: "mmproj-F16.gguf", size: 918_166_080, sha256: "f70dc3509053962b0d0d3ee8a7eacebf5d60aa560cad78254ae8698516ae029f" }] },
];

pub fn ready(id: &str) -> Option<&'static Ready> {
    MODELS.iter().find(|m| m.id == id)
}

pub fn title(s: &Settings, id: &str) -> String {
    match (ready(id), s.own_models.get(id)) {
        (Some(m), _) => m.name.into(),
        (None, Some(path)) => Path::new(path).file_stem().map_or(id.into(), |n| n.to_string_lossy().into_owned()),
        (None, None) => id.into(),
    }
}

/// Too small to choose well between looking at a picture and using a tool.
pub fn small(s: &Settings, id: &str) -> bool {
    match ready(id) {
        Some(m) => m.files[0].size < SMALL,
        None => s.own_models.get(id).and_then(|p| std::fs::metadata(p).ok()).is_some_and(|m| m.len() < SMALL),
    }
}

impl Ready {
    pub fn size(&self) -> u64 {
        self.files.iter().map(|f| f.size).sum()
    }
}

/// The biggest one that fits into the graphics card. Without one, a bigger model would answer too slowly.
pub fn best(graphics: u64) -> &'static str {
    MODELS.iter().rfind(|m| m.memory <= graphics).unwrap_or(&MODELS[0]).id
}

/// A part of a model, and not the first one, or the part that sees pictures.
fn only_a_part(path: &Path) -> bool {
    let stem = path.file_stem().unwrap_or_default().to_string_lossy();
    stem.to_lowercase().contains("mmproj") || PART.captures(&stem).is_some_and(|c| &c[1] != "00001")
}

fn size(path: &Path) -> u64 {
    std::fs::metadata(path).map_or(0, |m| m.len())
}

/// A model file of the owner.
pub fn checked_file(text: &str) -> Result<PathBuf, String> {
    let text = text.trim().trim_matches('"');
    let path = text.strip_prefix("~/").map_or_else(|| PathBuf::from(text), |rest| home().join(rest));
    if !path.is_absolute() || text.starts_with(r"\\") || text.starts_with("//") {
        return Err("Give the whole path of a file on this computer, such as C:\\Models\\model.gguf".into());
    }
    let mut four = [0; 4];
    std::fs::File::open(&path).and_then(|mut f| std::io::Read::read(&mut f, &mut four)).map_err(|_| "There is no such file, or it can't be opened.")?;
    if !path.extension().is_some_and(|e| e.eq_ignore_ascii_case("gguf")) || &four != b"GGUF" {
        return Err("This is not a model for llama.cpp. Their files end in .gguf".into());
    }
    if only_a_part(&path) {
        return Err("This is only a part of a model. Choose the main file.".into());
    }
    Ok(path)
}

/// The download that is on its way, and how the last one ended.
#[derive(Default)]
struct Getting {
    id: String,
    have: u64,
    step: &'static str,
    problem: String,
    failed: String,
    task: Option<AbortHandle>,
}

/// What is here, and what is on its way.
pub struct Shelf {
    world: Arc<World>,
    bus: Arc<Bus>,
    /// Where the files are from. Tests have a server of their own.
    from: String,
    client: reqwest::Client,
    getting: Mutex<Getting>,
}

impl Shelf {
    pub fn new(world: Arc<World>, bus: Arc<Bus>) -> Arc<Shelf> {
        Shelf::with(world, bus, "https://huggingface.co")
    }

    pub fn with(world: Arc<World>, bus: Arc<Bus>, from: &str) -> Arc<Shelf> {
        let client = reqwest::Client::builder().user_agent("Laxmana").connect_timeout(Duration::from_secs(30)).read_timeout(Duration::from_secs(30)).no_gzip().build().expect("a web client");
        Arc::new(Shelf { world, bus, from: from.into(), client, getting: Mutex::default() })
    }

    fn getting(&self) -> MutexGuard<'_, Getting> {
        self.getting.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn tell(&self) {
        self.bus.send(json!({"type": "builtin"}));
    }

    fn path(&self, id: &str, f: &File) -> PathBuf {
        self.world.settings().data_dir.join("models").join(id).join(f.name)
    }

    /// A download gets its real name only after its SHA-256 was right.
    pub fn here(&self, id: &str) -> bool {
        match ready(id) {
            Some(m) => m.files.iter().all(|f| size(&self.path(id, f)) == f.size),
            None => self.world.settings().own_models.get(id).is_some_and(|p| Path::new(p).is_file()),
        }
    }

    /// The model, and the file that lets it look at pictures.
    pub fn files(&self, id: &str) -> Result<(PathBuf, Option<PathBuf>), String> {
        let s = self.world.settings();
        if !self.here(id) {
            return Err(format!("{} is not on this computer any more. Press the Model button to choose another.", title(&s, id)));
        }
        if let Some(m) = ready(id) {
            return Ok((self.path(id, &m.files[0]), Some(self.path(id, &m.files[1]))));
        }
        let path = PathBuf::from(&s.own_models[id]);
        let near = path.parent().and_then(|p| std::fs::read_dir(p).ok()).into_iter().flatten().flatten().map(|e| e.path());
        let mut eyes: Vec<PathBuf> = near.filter(|p| { let n = p.file_name().unwrap_or_default().to_string_lossy().to_lowercase(); n.ends_with(".gguf") && n.contains("mmproj") }).collect();
        Ok((path, if eyes.len() == 1 { eyes.pop() } else { None })) // with more, nobody can tell which one belongs to it
    }

    /// None: nobody knows yet what the graphics card can do, so none of them is the best one.
    pub fn describe(&self, graphics: Option<u64>) -> Value {
        let (s, fits) = (self.world.settings(), graphics.map(best));
        let mut out: Vec<Value> = MODELS.iter().map(|m| {
            let here = self.here(m.id);
            let part: u64 = if here { 0 } else { m.files.iter().map(|f| { let p = self.path(m.id, f); size(&p).max(size(&part_of(&p))) }).sum() };
            json!({"id": m.id, "name": m.name, "about": m.about, "size": m.size(), "here": here, "part": part, "best": fits == Some(m.id), "own": false, "page": format!("https://huggingface.co/{}", m.repo)})
        }).collect();
        out.extend(s.own_models.iter().map(|(id, path)| json!({"id": id, "name": title(&s, id), "about": path, "size": size(Path::new(path)), "here": self.here(id), "part": 0, "best": false, "own": true, "page": ""})));
        json!(out)
    }

    /// How far the download is, what went wrong with the last one, and which one that was.
    pub fn progress(&self) -> (Value, String, String) {
        let g = self.getting();
        let now = ready(&g.id).map_or(Value::Null, |m| json!({"id": m.id, "have": g.have, "size": m.size(), "step": g.step}));
        (now, g.problem.clone(), g.failed.clone())
    }

    /// Model files that other apps or a browser already saved on this computer.
    pub fn nearby(&self) -> Value {
        let (home, known) = (home(), self.world.settings().own_models);
        let mut found: Vec<PathBuf> = vec![];
        for (folder, deep) in [(".lmstudio/models", 6), (".cache/lm-studio/models", 6), (".cache/huggingface/hub", 8), ("Downloads", 0)] {
            models_in(&home.join(folder), deep, &mut found);
        }
        let mut seen: Vec<String> = vec![];
        found.retain(|p| { let n = p.file_name().unwrap_or_default().to_string_lossy().into_owned(); !seen.contains(&n) && { seen.push(n); true } });
        found.retain(|p| !known.values().any(|k| Path::new(k) == p));
        found.sort_by_key(|p| p.file_name().unwrap_or_default().to_string_lossy().to_lowercase());
        found.iter().take(30).map(|p| json!({"name": p.file_stem().unwrap_or_default().to_string_lossy(), "path": p, "size": size(p)})).collect()
    }

    /// Remembers where a file of the owner is, and gives its id. The file stays where it is.
    pub fn add(&self, text: &str) -> Result<String, String> {
        let path = checked_file(text)?;
        let (own, whole) = (self.world.settings().own_models, path.to_string_lossy().into_owned());
        if let Some((id, _)) = own.iter().find(|(_, p)| **p == whole) {
            return Ok(id.clone());
        }
        let name: String = path.file_stem().unwrap_or_default().to_string_lossy().to_lowercase().chars().map(|c| if c.is_ascii_alphanumeric() || c == '.' { c } else { ' ' }).collect();
        let name = name.split_whitespace().collect::<Vec<_>>().join("-");
        let name = crate::gate::start(name.trim_matches(['-', '.']), 60);
        let base = format!("own-{}", if name.is_empty() { "model" } else { name });
        let id = std::iter::once(base.clone()).chain((2..1000).map(|i| format!("{base}-{i}"))).find(|n| !own.contains_key(n)).ok_or("There are too many models with this name.")?;
        self.world.change(&["own_models"], |s| { s.own_models.insert(id.clone(), whole.clone()); }).map_err(|e| e.to_string())?;
        self.tell();
        Ok(id)
    }

    /// Deletes a download. A file of the owner is only forgotten, never deleted.
    pub fn remove(&self, id: &str) -> Result<(), String> {
        if self.world.settings().own_models.contains_key(id) {
            self.world.change(&["own_models"], |s| { s.own_models.remove(id); }).map_err(|e| e.to_string())?;
        } else {
            let m = ready(id).ok_or("There is no such model.")?;
            if self.getting().id == id {
                return Err("It is still on its way. Stop the download first.".into());
            }
            for path in m.files.iter().map(|f| self.path(id, f)).flat_map(|p| [part_of(&p), p]) {
                match std::fs::remove_file(&path) {
                    Err(e) if e.kind() != std::io::ErrorKind::NotFound => return Err(format!("The file could not be deleted ({e}).")),
                    _ => {}
                }
            }
        }
        self.tell();
        Ok(())
    }

    /// Starts a download, or goes on with one. The task says whether the model is here in the end.
    pub fn get(self: &Arc<Self>, id: &str) -> Result<JoinHandle<bool>, String> {
        let m = ready(id).ok_or("There is no such model.")?;
        let mut g = self.getting();
        if !g.id.is_empty() {
            return Err("One model at a time. Another one is still on its way.".into());
        }
        *g = Getting { id: id.into(), step: "getting", ..Default::default() };
        let (me, ends) = (self.clone(), Ends(self.clone()));
        let task = tokio::spawn(async move {
            let _ends = ends; // made outside, so that it also works if the task is cancelled before it begins
            match me.fetch_all(m).await {
                Ok(()) => true,
                Err(why) => {
                    let mut g = me.getting();
                    (g.problem, g.failed) = (why, m.id.into());
                    false
                }
            }
        });
        g.task = Some(task.abort_handle());
        Ok(task)
    }

    /// What is here already stays, so that the next try goes on from there.
    pub fn cancel(&self) {
        if let Some(t) = self.getting().task.take() {
            t.abort();
        }
    }

    async fn fetch_all(&self, m: &'static Ready) -> Result<(), String> {
        let folder = self.world.settings().data_dir.join("models").join(m.id);
        std::fs::create_dir_all(&folder).map_err(|e| not_saved(&e))?;
        let missing: Vec<&File> = m.files.iter().filter(|f| size(&self.path(m.id, f)) != f.size).collect();
        self.more(m.size(), m.size() - missing.iter().map(|f| f.size).sum::<u64>(), "getting");
        let need: u64 = missing.iter().map(|f| f.size.saturating_sub(size(&part_of(&self.path(m.id, f))))).sum::<u64>() + SPARE;
        if let Some(free) = free_space(&folder).filter(|free| !missing.is_empty() && *free < need) {
            return Err(format!("The disk has {} GB free. This model needs {} GB.", free / GB, need.div_ceil(GB)));
        }
        for f in missing {
            let url = format!("{}/{}/resolve/{}/{}", self.from, m.repo, m.revision, f.name);
            let (path, before) = (self.path(m.id, f), self.getting().have);
            self.fetch(&url, &path, f.size, f.sha256, &|have, step| self.more(m.size(), before + have, step)).await?;
        }
        Ok(())
    }

    /// Tells the page about each new percent.
    fn more(&self, whole: u64, have: u64, step: &'static str) {
        let new = {
            let mut g = self.getting();
            let new = g.have * 100 / whole != have * 100 / whole || g.step != step;
            (g.have, g.step) = (have, step);
            new
        };
        if new {
            self.tell();
        }
    }

    /// One file. It goes on where the last try stopped, and gets its name only if it is the right one.
    pub async fn fetch(&self, url: &str, path: &Path, whole: u64, sha256: &str, more: &(dyn Fn(u64, &'static str) + Send + Sync)) -> Result<(), String> {
        let (part, mut failed) = (part_of(path), 0);
        if size(&part) > whole {
            std::fs::remove_file(&part).map_err(|e| not_saved(&e))?;
        }
        let mut have = size(&part);
        more(have, "getting");
        while have < whole {
            let before = have;
            let mut request = self.client.get(url);
            if have > 0 {
                request = request.header("Range", format!("bytes={have}-"));
            }
            if let Ok(r) = request.send().await {
                let status = r.status().as_u16();
                if (400..500).contains(&status) && !matches!(status, 408 | 429) {
                    return Err(format!("huggingface.co does not give out this file now ({status}). Try again later."));
                }
                if r.status().is_success() {
                    if status != 206 { // it starts from the beginning
                        have = 0;
                    }
                    let mut out = tokio::fs::OpenOptions::new().create(true).write(true).append(have > 0).truncate(have == 0).open(&part).await.map_err(|e| not_saved(&e))?;
                    let mut stream = r.bytes_stream();
                    while let Some(Ok(piece)) = stream.next().await { // as it comes, so that nothing is lost when the connection breaks
                        if have + piece.len() as u64 > whole {
                            return Err("The file is bigger than it should be, so it was not used.".into());
                        }
                        out.write_all(&piece).await.map_err(|e| not_saved(&e))?;
                        have += piece.len() as u64;
                        more(have, "getting");
                    }
                    out.flush().await.map_err(|e| not_saved(&e))?;
                }
            }
            if have < whole {
                failed = if have > before { 0 } else { failed + 1 };
                if failed >= TRIES {
                    return Err("The connection to huggingface.co does not hold. Press the button again later, and it goes on where it stopped.".into());
                }
                more(have, "waiting");
                tokio::time::sleep(Duration::from_secs(if cfg!(debug_assertions) { 0 } else { (1 << failed).min(30) })).await;
            }
        }
        more(have, "checking");
        let file = part.clone();
        let sum = tokio::task::spawn_blocking(move || -> std::io::Result<String> {
            let mut h = Sha256::new();
            std::io::copy(&mut std::fs::File::open(file)?, &mut h)?;
            Ok(h.finalize().iter().map(|b| format!("{b:02x}")).collect())
        }).await.map_err(|e| e.to_string())?.map_err(|e| not_saved(&e))?;
        if sum != sha256 {
            let _ = std::fs::remove_file(&part);
            return Err("The file is not the one it should be, so it was deleted. Try again.".into());
        }
        std::fs::rename(&part, path).map_err(|e| not_saved(&e))
    }
}

struct Ends(Arc<Shelf>);

impl Drop for Ends {
    fn drop(&mut self) {
        {
            let mut g = self.0.getting();
            (g.id, g.step, g.task) = (String::new(), "", None);
        }
        self.0.tell();
    }
}

fn part_of(path: &Path) -> PathBuf {
    let mut name = path.file_name().unwrap_or_default().to_owned();
    name.push(".part");
    path.with_file_name(name)
}

fn not_saved(e: &std::io::Error) -> String {
    format!("The file could not be saved ({e}).")
}

fn free_space(folder: &Path) -> Option<u64> {
    let (folder, disks) = (dunce::canonicalize(folder).ok()?, sysinfo::Disks::new_with_refreshed_list());
    disks.iter().filter(|d| folder.starts_with(d.mount_point())).max_by_key(|d| d.mount_point().as_os_str().len()).map(sysinfo::Disk::available_space)
}

fn models_in(folder: &Path, deep: usize, found: &mut Vec<PathBuf>) {
    for p in std::fs::read_dir(folder).into_iter().flatten().flatten().map(|e| e.path()) {
        if p.is_dir() {
            if deep > 0 && found.len() < 500 {
                models_in(&p, deep - 1, found);
            }
        } else if p.extension().is_some_and(|e| e.eq_ignore_ascii_case("gguf")) && size(&p) > 200_000_000 && !only_a_part(&p) && !NOT_CHAT.is_match(&p.file_stem().unwrap_or_default().to_string_lossy()) {
            found.push(p);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::store::Store;

    fn place() -> (tempfile::TempDir, Arc<Shelf>) {
        let dir = tempfile::tempdir().unwrap();
        let s = Settings { data_dir: dir.path().into(), ..Default::default() };
        let store = Arc::new(Store::open(&dir.path().join("x.db")).unwrap());
        (dir, Shelf::with(Arc::new(World::new(s, store)), Arc::default(), "nowhere:"))
    }

    #[test]
    fn the_best_one_fits_into_the_card() {
        assert_eq!([0, 3_999, 6_100, 8_000, 12_000].map(best), ["qwen3.5-2b", "qwen3.5-2b", "qwen3.5-4b", "qwen3.5-4b", "qwen3.5-9b"]);
    }

    #[test]
    fn files_of_the_owner() {
        let (dir, shelf) = place();
        let file = |name: &str, data: &[u8]| { let p = dir.path().join(name); std::fs::write(&p, data).unwrap(); p.to_string_lossy().into_owned() };
        let good = file("My Model (Q4).gguf", b"GGUF....");
        let id = shelf.add(&format!(" \"{good}\" ")).unwrap();
        assert_eq!((id.as_str(), shelf.add(&good).unwrap()), ("own-my-model-q4", id.clone()));
        assert_eq!(shelf.files(&id).unwrap().1, None);
        file("mmproj-x.gguf", b"GGUF");
        assert!(shelf.files(&id).unwrap().1.is_some_and(|p| p.ends_with("mmproj-x.gguf")));
        for bad in [file("a.txt", b"GGUF"), file("b.gguf", b"no"), file("mmproj-y.gguf", b"GGUF"), file("big-00002-of-00003.gguf", b"GGUF"), "model.gguf".into(), r"\\server\x\m.gguf".into(), "//server/m.gguf".into(), dir.path().join("none.gguf").to_string_lossy().into()] {
            assert!(shelf.add(&bad).is_err(), "{bad}");
        }
        assert!(shelf.add(&file("big-00001-of-00003.gguf", b"GGUF")).is_ok());
        shelf.remove(&id).unwrap();
        assert!(Path::new(&good).exists() && !shelf.here(&id) && shelf.files(&id).unwrap_err().contains("not on this computer"));
        assert!(shelf.remove("none").is_err() && shelf.get("none").is_err());
    }

    #[tokio::test]
    async fn a_download_that_can_be_stopped() {
        let (_d, shelf) = place();
        if free_space(&shelf.world.settings().data_dir).is_some_and(|f| f < 5 * GB) {
            return; // it would say that instead
        }
        let task = shelf.get("qwen3.5-2b").unwrap();
        assert_eq!(shelf.progress().0["id"], "qwen3.5-2b");
        assert!(shelf.get("qwen3.5-4b").is_err() && shelf.remove("qwen3.5-2b").is_err());
        shelf.cancel();
        assert!(task.await.unwrap_err().is_cancelled());
        assert!(shelf.progress().0.is_null());
        assert!(!shelf.get("qwen3.5-2b").unwrap().await.unwrap(), "there is no such place");
        assert!(shelf.progress().1.contains("does not hold") && shelf.progress().2 == "qwen3.5-2b");
    }
}