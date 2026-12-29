//! The user's files. Looking asks nothing. A change is worked out first, shown line by line and approved, and the old version is kept.

use std::collections::VecDeque;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use serde_json::{Value, json};

use super::{Job, Kind, Outcome, Plan, Planned, Step, Tool, as_given, did, may, needs};
use crate::config::Settings;
use crate::safe::{allowed, fits, inside, is_secret, redact, resolve};
use crate::store::sha256;

const BIGGEST: u64 = 5_000_000;
const PART: usize = 11_000; // characters of a file per call
const SKIP: &[&str] = &[".git", ".venv", "node_modules", "__pycache__", "site-packages", "target"];
const LOOK_FOR: Duration = Duration::from_secs(5);

pub fn tools() -> Vec<Tool> {
    let look = |name, about, params, run| Tool { name, kind: Kind::Files, about, params, asks: false, changes: false, outside: true, note: "", plan: Step::Here(as_given), run: Step::Here(run) };
    let change = |name, about, params, plan, run| Tool { name, kind: Kind::Files, about, params, asks: true, changes: true, outside: true, note: "", plan: Step::Here(plan), run: Step::Here(run) };
    vec![
        look("list_dir", "List what is in a folder.", vec![needs("path", "the folder, like Documents or Documents/school", 500)], list),
        look("search_files", "Find files and folders by a word of their name.", vec![needs("query", "a word of the name, or a pattern like *.pdf", 200), may("path", "only in this folder", 500)], by_name),
        look("search_text", "Find text inside the user's files.", vec![needs("query", "the text", 200), may("path", "only in this folder", 500)], by_text),
        look("read_file", "Read a text file.", vec![needs("path", "the file", 500), may("start", "the first line to read, for long files", 9)], read),
        change("write_file", "Create a text file, or replace all of its text. To change a part, use edit_file.", vec![needs("path", "the file, like notes.txt", 500), needs("content", "the whole text", 200_000)], plan_write, write),
        change("edit_file", "Change one place in a text file. Read the file first.", vec![needs("path", "the file", 500), needs("old", "the exact text to replace, copied from the file", 50_000), needs("new", "the text that replaces it", 50_000)], plan_edit, write),
        change("delete_file", "Move one file to Laxmana's trash. It can be brought back.", vec![needs("path", "the file", 500)], plan_delete, delete),
        change("restore_file", "Undo the last change that Laxmana made to a file, or bring back one it deleted.", vec![needs("path", "the file", 500)], plan_restore, restore),
    ]
}

// ---------------------------------------------------------------- looking

fn folder(job: &Job) -> Result<PathBuf, String> {
    let s = job.world.settings();
    let raw = job.arg("path");
    let path = if raw.is_empty() { s.roots[0].clone() } else { resolve(raw, &s, false).map_err(|e| e.0)? };
    if path.is_dir() {
        return Ok(path);
    }
    let what = if path.exists() { "is a file, not a folder" } else { "does not exist" };
    Err(format!("{raw} {what}. These folders can be used: {}", allowed(&s)))
}

fn names_in(path: &Path) -> Result<Value, String> {
    let mut items: Vec<String> = fs::read_dir(path).map_err(|e| format!("this folder can't be read ({})", e.kind()))?
        .flatten()
        .filter(|e| !is_secret(Path::new(&e.file_name())))
        .map(|e| format!("{}{}", e.file_name().to_string_lossy(), if e.path().is_dir() { "/" } else { "" }))
        .collect();
    items.sort_by_key(|n| n.to_lowercase());
    let total = items.len();
    items.truncate(300);
    Ok(json!({"path": path.display().to_string(), "items": items, "total": total}))
}

fn list(job: &Job, _: &Value) -> Outcome {
    Ok(names_in(&folder(job)?)?.into())
}

/// Goes through folders, the nearest first, so a search that runs out of time has seen what is on top. Returns whether it saw everything.
fn walk(base: &Path, job: &Job, mut see: impl FnMut(&Path, &str, bool) -> bool) -> bool {
    let (mut todo, end) = (VecDeque::from([base.to_owned()]), Instant::now() + LOOK_FOR);
    while let Some(dir) = todo.pop_front() {
        let Ok(entries) = fs::read_dir(&dir) else { continue }; // not ours to read, or gone meanwhile
        for e in entries.flatten() {
            if Instant::now() > end || job.cancel.is_set() {
                return false;
            }
            let (path, name) = (e.path(), e.file_name().to_string_lossy().into_owned());
            let is_dir = path.is_dir();
            if is_dir && SKIP.contains(&name.to_lowercase().as_str()) {
                continue;
            }
            if !see(&path, &name, is_dir) {
                return false;
            }
            let link = fs::symlink_metadata(&path).map_or(true, |m| m.is_symlink()); // could lead round in circles
            if is_dir && !link {
                todo.push_back(path);
            }
        }
    }
    true
}

fn by_name(job: &Job, _: &Value) -> Outcome {
    let query = job.arg("query").trim().to_lowercase();
    let words: Vec<String> = query.split(|c: char| c.is_whitespace() || c == '_' || c == '-').filter(|w| !w.is_empty()).map(str::to_owned).collect();
    if words.is_empty() {
        return Err("query is empty".into());
    }
    let whole: usize = words.iter().map(|w| w.chars().count()).sum();
    let score = |name: &str| {
        let name = name.to_lowercase();
        if name.contains(&query) || (query.contains(['*', '?']) && fits(&name, &query)) { whole } else { words.iter().filter(|w| name.contains(w.as_str())).map(|w| w.chars().count()).sum() }
    };
    let (base, s) = (folder(job)?, job.world.settings());
    let (mut best, mut folders, mut files) = (1, vec![], vec![]);
    let complete = walk(&base, job, |path, name, is_dir| {
        let n = score(name);
        if n < best || resolve(&path.to_string_lossy(), &s, false).is_err() {
            return true;
        }
        if n > best {
            best = n;
            folders.clear();
            files.clear();
        }
        if is_dir { &mut folders } else { &mut files }.push(path.display().to_string());
        best < whole || folders.len() + files.len() < 100
    });
    let all = folders.len() + files.len();
    folders.truncate(50);
    files.truncate(100 - folders.len());
    let mut out = json!({"folders": folders, "files": files, "complete": complete && all == folders.len() + files.len()});
    if all > 0 && best < whole {
        out["note"] = json!("no name has all these words, so these have only some of them");
    }
    if all == 0 {
        out["note"] = json!(format!("nothing in {} has this name. search_text finds words inside files.", base.display()));
    }
    Ok(out.into())
}

fn by_text(job: &Job, _: &Value) -> Outcome {
    let query = job.arg("query").to_lowercase();
    if query.trim().is_empty() {
        return Err("query is empty".into());
    }
    let (base, s, mut found) = (folder(job)?, job.world.settings(), vec![]);
    let complete = walk(&base, job, |path, _, is_dir| {
        // A pipe is not a file here, and reading one would never end.
        if is_dir || !path.is_file() || path.metadata().map_or(0, |m| m.len()) > 1_000_000 {
            return true;
        }
        let Ok(real) = resolve(&path.to_string_lossy(), &s, false) else { return true };
        let Some((text, _)) = fs::read(&real).ok().and_then(|raw| decode(&raw)) else { return true };
        if text.to_lowercase().contains(&query) {
            // Redacted as a whole, because one line of a private key does not look like one.
            for (n, line) in redact(&text).split('\n').enumerate() {
                if found.len() < 50 && line.to_lowercase().contains(&query) {
                    found.push(format!("{}:{}: {}", real.display(), n + 1, crate::gate::start(line.trim(), 300)));
                }
            }
        }
        found.len() < 50
    });
    Ok(json!({"matches": found, "complete": complete}).into())
}

/// A small model often gives only the name of a file that is in a folder further down.
fn the_only_one(job: &Job, path: &Path) -> Result<Option<PathBuf>, String> {
    let (s, wanted, mut found) = (job.world.settings(), path.file_name().unwrap_or_default().to_string_lossy().to_lowercase(), vec![]);
    for base in &s.roots {
        walk(base, job, |p, name, is_dir| {
            if !is_dir && name.to_lowercase() == wanted && p.is_file() && let Ok(real) = resolve(&p.to_string_lossy(), &s, false) && !found.contains(&real) {
                found.push(real);
            }
            found.len() < 6
        });
    }
    match found.len() {
        0 | 1 => Ok(found.pop()),
        _ => Err(format!("there are several files with this name. Read one of them with its whole path: {}", found.iter().map(|p| p.display().to_string()).collect::<Vec<_>>().join(", "))),
    }
}

fn read(job: &Job, _: &Value) -> Outcome {
    let mut path = resolve(job.arg("path"), &job.world.settings(), false).map_err(|e| e.0)?;
    if !path.exists() && let Some(found) = the_only_one(job, &path)? {
        path = found;
    }
    let name = path.file_name().unwrap_or_default().to_string_lossy().into_owned();
    if path.is_dir() { // a small model often asks for a folder this way, and then does not know how to go on
        let mut out = names_in(&path)?;
        out["note"] = json!(format!("{name} is a folder. These are the names in it. Read one of its files with read_file."));
        return Ok(out.into());
    }
    if !path.is_file() {
        return Err(format!("there is no file called {name}. search_files finds files by a word of their name"));
    }
    let first = match job.arg("start") {
        "" => 1,
        n => n.trim().parse::<usize>().ok().filter(|n| *n > 0).ok_or("start must be a line number")?,
    };
    if path.metadata().map_or(0, |m| m.len()) > BIGGEST {
        return Err("this file is too big to read. search_text finds the part you need".into());
    }
    let raw = fs::read(&path).map_err(|e| format!("this file can't be read ({})", e.kind()))?;
    // Secrets are removed before splitting, or half of a private key could get through in the second part.
    let text = redact(&decode(&raw).ok_or("this is not a text file")?.0).replace("\r\n", "\n");
    let lines: Vec<&str> = text.split('\n').collect();
    if first > lines.len() {
        return Err(format!("this file has only {} lines", lines.len()));
    }
    let (mut last, mut size) = (first - 1, 0);
    while last < lines.len() && (last == first - 1 || size + lines[last].chars().count() < PART) {
        size += lines[last].chars().count() + 1;
        last += 1;
    }
    let mut out = json!({"path": path.display().to_string(), "text": lines[first - 1..last].join("\n")});
    if first > 1 || last < lines.len() {
        out["lines"] = json!(format!("{first} to {last} of {}", lines.len()));
    }
    if last < lines.len() {
        out["next_start"] = json!((last + 1).to_string());
    }
    Ok(out.into())
}

// ---------------------------------------------------------------- text as bytes

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Coding {
    Utf8,
    Utf8Mark,
    Utf16,
    Utf16Big,
}

/// The text, or None if this is not plain text. Older Windows programs still save UTF-16.
pub fn decode(raw: &[u8]) -> Option<(String, Coding)> {
    let wide = |b: &[u8], big: bool| {
        let units: Vec<u16> = b.as_chunks::<2>().0.iter().map(|c| if big { u16::from_be_bytes(*c) } else { u16::from_le_bytes(*c) }).collect();
        (b.len() % 2 == 0).then(|| String::from_utf16(&units).ok()).flatten()
    };
    if let Some(rest) = raw.strip_prefix(b"\xef\xbb\xbf") {
        return Some((String::from_utf8(rest.to_vec()).ok()?, Coding::Utf8Mark));
    }
    if let Some(rest) = raw.strip_prefix(b"\xff\xfe") {
        return Some((wide(rest, false)?, Coding::Utf16));
    }
    if let Some(rest) = raw.strip_prefix(b"\xfe\xff") {
        return Some((wide(rest, true)?, Coding::Utf16Big));
    }
    if raw.contains(&0) {
        return None;
    }
    Some((String::from_utf8(raw.to_vec()).ok()?, Coding::Utf8))
}

pub fn encode(text: &str, coding: Coding) -> Vec<u8> {
    match coding {
        Coding::Utf8 => text.as_bytes().to_vec(),
        Coding::Utf8Mark => [b"\xef\xbb\xbf", text.as_bytes()].concat(),
        Coding::Utf16 => [0xff, 0xfe].into_iter().chain(text.encode_utf16().flat_map(u16::to_le_bytes)).collect(),
        Coding::Utf16Big => [0xfe, 0xff].into_iter().chain(text.encode_utf16().flat_map(u16::to_be_bytes)).collect(),
    }
}

/// Every line ends the Windows way.
fn windows_lines(text: &str) -> bool {
    let bare = text.replace("\r\n", "");
    text.contains("\r\n") && !bare.contains(['\r', '\n'])
}

/// Every changed line, never shortened: this is what the user approves.
fn difference(old: &str, new: &str) -> String {
    let same = windows_lines(old) && windows_lines(new); // then the line ends are no change
    let (old, new) = if same { (old.replace("\r\n", "\n"), new.replace("\r\n", "\n")) } else { (old.to_owned(), new.to_owned()) };
    similar::TextDiff::from_lines(&old, &new).unified_diff().context_radius(2).to_string()
}

// ---------------------------------------------------------------- changing

/// Names the exact contents, so an approval can't be used after the file changed.
fn version(path: &Path) -> Result<String, String> {
    match fs::read(path) {
        Ok(raw) => Ok(sha256(raw)),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok("no file".into()),
        Err(e) => Err(format!("this file can't be read ({})", e.kind())),
    }
}

fn target(job: &Job) -> Result<PathBuf, String> {
    let path = resolve(job.arg("path"), &job.world.settings(), true).map_err(|e| e.0)?;
    if path.is_dir() { Err("that is a folder, not a file".into()) } else { Ok(path) }
}

fn small(path: &Path) -> Result<Vec<u8>, String> {
    if path.metadata().map_or(0, |m| m.len()) > BIGGEST {
        return Err("this file is too big to change".into());
    }
    fs::read(path).map_err(|e| format!("this file can't be read ({})", e.kind()))
}

fn planned(path: &Path, before: &str, after: String, coding: Coding) -> Planned {
    if before == after {
        return Err("the file already says exactly that".into());
    }
    let changes = difference(before, &after);
    Ok(Plan::new(json!({"path": path, "version": version(path)?, "text": after, "coding": coding as u8})).show("path", path.display().to_string()).show("changes", changes))
}

fn plan_write(job: &Job, _: &Value) -> Planned {
    let (path, content) = (target(job)?, job.arg("content"));
    if !path.exists() {
        let exact = json!({"path": path, "version": "no file", "text": content, "coding": 0});
        return Ok(Plan::new(exact).show("path", path.display().to_string()).show("about", "Creates a new file.").show("content", content));
    }
    let raw = small(&path)?;
    match decode(&raw) {
        Some((before, coding)) => {
            let after = if windows_lines(&before) && !content.contains('\r') { content.replace('\n', "\r\n") } else { content.to_owned() };
            planned(&path, &before, after, coding)
        }
        None => Err("this file is not plain text, so it can't be replaced with text. Choose another name".into()),
    }
}

fn plan_edit(job: &Job, _: &Value) -> Planned {
    let path = target(job)?;
    if !path.is_file() {
        return Err("there is no such file".into());
    }
    let (before, coding) = decode(&small(&path)?).ok_or("this is not a text file")?;
    let (mut old, mut new) = (job.arg("old").to_owned(), job.arg("new").to_owned());
    // The model sees and writes plain line breaks. The file keeps its own.
    if !old.contains('\r') && !new.contains('\r') && (windows_lines(&before) || (!before.contains(&old) && before.contains("\r\n"))) {
        (old, new) = (old.replace('\n', "\r\n"), new.replace('\n', "\r\n"));
    }
    if old.is_empty() {
        return Err("old must not be empty".into());
    }
    match before.matches(&old).count() {
        0 => Err("the old text is not in the file. Read the file again and copy it exactly".into()),
        1 => planned(&path, &before, before.replacen(&old, &new, 1), coding),
        n => Err(format!("the old text is there {n} times. Include more of the lines around it")),
    }
}

fn from(exact: &Value) -> PathBuf {
    PathBuf::from(exact["path"].as_str().unwrap_or_default())
}

/// The file must still be allowed, and exactly as the user saw it.
fn unchanged(job: &Job, exact: &Value) -> Result<PathBuf, String> {
    let path = from(exact);
    if resolve(&path.to_string_lossy(), &job.world.settings(), true).map_err(|e| e.0)? != path {
        return Err("this path leads somewhere else now".into());
    }
    if version(&path)? != exact["version"].as_str().unwrap_or_default() {
        return Err("the file changed after you were asked, so nothing was done. Read it again".into());
    }
    Ok(path)
}

fn name_of(path: &Path) -> String {
    path.file_name().unwrap_or_default().to_string_lossy().into_owned()
}

/// Creates a file that is not there yet, with the folders above it.
pub fn create(path: &Path, bytes: &[u8]) -> Result<(), String> {
    let make = || -> std::io::Result<()> {
        fs::create_dir_all(path.parent().unwrap_or(path))?;
        fs::OpenOptions::new().write(true).create_new(true).open(path)?.write_all(bytes)
    };
    make().map_err(|e| format!("{} could not be written ({})", name_of(path), e.kind()))
}

fn put(path: &Path, bytes: &[u8]) -> Result<(), String> {
    fs::write(path, bytes).map_err(|e| format!("{} could not be written ({}). The old version is in Laxmana's trash", name_of(path), e.kind()))
}

fn write(job: &Job, exact: &Value) -> Outcome {
    let path = unchanged(job, exact)?;
    let coding = [Coding::Utf8, Coding::Utf8Mark, Coding::Utf16, Coding::Utf16Big][exact["coding"].as_u64().unwrap_or(0) as usize & 3];
    let bytes = encode(exact["text"].as_str().unwrap_or_default(), coding);
    let new = exact["version"] == "no file";
    if new {
        create(&path, &bytes)?;
    } else {
        keep(&path, &job.world.settings(), "changed")?;
        put(&path, &bytes)?;
    }
    did(json!({"path": path.display().to_string()}), format!("{} {}", if new { "Created" } else { "Changed" }, path.display()))
}

fn plan_delete(job: &Job, _: &Value) -> Planned {
    let path = target(job)?;
    if !path.is_file() {
        return Err("there is no such file".into());
    }
    Ok(Plan::new(json!({"path": path, "version": version(&path)?})).show("path", path.display().to_string()))
}

fn delete(job: &Job, exact: &Value) -> Outcome {
    let path = unchanged(job, exact)?;
    keep(&path, &job.world.settings(), "deleted")?;
    fs::remove_file(&path).map_err(|e| format!("this file could not be deleted ({})", e.kind()))?;
    did(json!({"note": "moved to Laxmana's trash; restore_file brings it back"}), format!("Moved {} to Laxmana's trash", path.display()))
}

// ---------------------------------------------------------------- copies of what was changed or deleted

fn keep(path: &Path, s: &Settings, why: &str) -> Result<(), String> {
    let trash = s.data_dir.join("trash");
    let saved = format!("{}-{}", crate::store::random(6), name_of(path));
    let line = json!({"saved": saved, "path": path, "at": chrono::Local::now().format("%Y-%m-%d %H:%M:%S").to_string(), "why": why}).to_string();
    let make = || -> std::io::Result<()> {
        fs::create_dir_all(&trash)?;
        fs::copy(path, trash.join(&saved))?;
        writeln!(fs::OpenOptions::new().create(true).append(true).open(trash.join("index.jsonl"))?, "{line}")
    };
    make().map_err(|e| format!("no copy of the old file could be kept ({}), so nothing was done", e.kind()))
}

/// Newest first: {"saved": name in the trash, "path", "at", "why"}.
pub fn history(s: &Settings) -> Vec<Value> {
    let trash = s.data_dir.join("trash");
    let text = fs::read_to_string(trash.join("index.jsonl")).unwrap_or_default();
    // Half a line, from a crash, is left out.
    text.lines().rev().filter_map(|l| serde_json::from_str::<Value>(l).ok()).filter(|r| r["saved"].as_str().is_some_and(|n| !n.contains(['/', '\\']) && trash.join(n).is_file())).collect()
}

fn plan_restore(job: &Job, _: &Value) -> Planned {
    let (path, s) = (target(job)?, job.world.settings());
    let same = |r: &Value| {
        let old = PathBuf::from(r["path"].as_str().unwrap_or_default());
        inside(&old, &path) && inside(&path, &old)
    };
    let row = history(&s).into_iter().find(same).ok_or("Laxmana has no older copy of this file")?;
    let old = fs::read(s.data_dir.join("trash").join(row["saved"].as_str().unwrap_or_default())).map_err(|e| e.to_string())?;
    let now = if path.exists() { Some(small(&path)?) } else { None };
    let plan = Plan::new(json!({"path": path, "version": version(&path)?, "saved": row["saved"], "copy": sha256(&old)})).show("path", path.display().to_string());
    Ok(match now.as_deref().map(|raw| (decode(raw), decode(&old))) {
        Some((Some((now, _)), Some((old, _)))) if now != old => plan.show("changes", difference(&now, &old)),
        _ => plan.show("about", format!("Brings back the copy from {}.", row["at"].as_str().unwrap_or("before"))),
    })
}

fn restore(job: &Job, exact: &Value) -> Outcome {
    let (path, s) = (unchanged(job, exact)?, job.world.settings());
    let old = fs::read(s.data_dir.join("trash").join(exact["saved"].as_str().unwrap_or_default())).map_err(|_| "the copy is gone")?;
    if sha256(&old) != exact["copy"].as_str().unwrap_or_default() {
        return Err("the copy is not the one you were shown".into());
    }
    if path.exists() {
        keep(&path, &s, "restored")?;
        put(&path, &old)?;
    } else {
        create(&path, &old)?;
    }
    did(json!({"path": path.display().to_string()}), format!("Brought back {}", path.display()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn text_keeps_its_way_of_being_stored() {
        for c in [Coding::Utf8, Coding::Utf8Mark, Coding::Utf16, Coding::Utf16Big] {
            assert_eq!(decode(&encode("తెలుగు 😀\r\n", c)).unwrap(), ("తెలుగు 😀\r\n".to_owned(), c));
        }
        assert!(decode(b"a\0b").is_none() && decode(b"\xff\xfea").is_none());
    }

    #[test]
    fn only_real_changes_are_shown() {
        assert!(difference("a\r\nb\r\n", "a\r\nc\r\n").contains("-b\n+c\n"));
        assert!(!difference("a\r\nb\r\n", "a\r\nc\r\n").contains('\r'));
        assert!(difference("a\nb\n", "a\r\nb\n").contains("a\r"));
    }
}
