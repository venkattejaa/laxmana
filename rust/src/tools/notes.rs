//! Notes in the Windows Notepad that were never saved. Notepad keeps them in its own folder, one file for each tab. Laxmana only reads
//! there. To save them, it writes the exact text into new files, and the text does not go through the model.
//!
//! The format: https://github.com/ogmini/Notepad-State-Library, and two things that were different in version 11.2609: a length counts
//! characters, not bytes, and the first checksum starts after the sequence number.

use std::path::{Path, PathBuf};

use serde_json::{Value, json};

use super::{Job, Kind, Outcome, Plan, Planned, Step, Tool, did, may};
use crate::gate::start;
use crate::safe::resolve;
use crate::store::sha256;

pub fn tools() -> Vec<Tool> {
    vec![
        Tool { name: "read_unsaved_notes", kind: Kind::Notes, about: "Read the notes that are open in Notepad and not saved yet.", params: vec![], asks: true, changes: false, outside: true,
               note: "The AI model will see the text of these notes. Passwords that look like passwords are taken out.", plan: Step::Here(plan_read), run: Step::Here(read) },
        Tool { name: "save_unsaved_notes", kind: Kind::Notes, about: "Save all notes that are open in Notepad and not saved yet, as new files. You do not need to read them first.",
               params: vec![may("folder", "where to, like Documents/Notes. Leave it out for the usual place", 300)], asks: true, changes: true, outside: false,
               note: "The files are copies. The tabs in Notepad stay as they are, and Notepad still calls them unsaved.", plan: Step::Here(plan_save), run: Step::Here(save) },
    ]
}

#[derive(Debug, PartialEq)]
struct Tab {
    /// The file behind this tab, if it ever had one.
    path: Option<String>,
    text: String,
}

struct Bytes<'a> {
    all: &'a [u8],
    at: usize,
}

impl<'a> Bytes<'a> {
    fn take(&mut self, n: usize) -> Option<&'a [u8]> {
        let part = self.all.get(self.at..self.at.checked_add(n)?)?;
        self.at += n;
        Some(part)
    }
    /// Seven bits in each byte, the lowest first.
    fn number(&mut self) -> Option<usize> {
        let mut n = 0u64;
        for shift in (0..64).step_by(7) { // a time has 57 bits
            let b = *self.take(1)?.first()?;
            n |= u64::from(b & 0x7f) << shift;
            if b & 0x80 == 0 {
                return usize::try_from(n).ok();
            }
        }
        None
    }
    fn wide(&mut self, n: usize) -> Option<Vec<u16>> {
        Some(self.take(n.checked_mul(2)?)?.as_chunks::<2>().0.iter().map(|c| u16::from_le_bytes(*c)).collect())
    }
    fn sum(&mut self, from: usize) -> Option<()> {
        let made = crc32(&self.all[from..self.at]);
        (self.take(4)? == made.to_be_bytes()).then_some(())
    }
}

fn crc32(data: &[u8]) -> u32 {
    !data.iter().fold(!0u32, |mut c, b| {
        c ^= u32::from(*b);
        for _ in 0..8 {
            c = if c & 1 == 1 { c >> 1 ^ 0xEDB8_8320 } else { c >> 1 };
        }
        c
    })
}

/// One tab, or None if this file is not understood. Every checksum has to be right, or a note could be saved with wrong text.
/// The second value: whether the tab has something that is in no file.
fn tab(raw: &[u8]) -> Option<(Tab, bool)> {
    let mut b = Bytes { all: raw, at: 0 };
    if b.take(2)? != b"NP" {
        return None;
    }
    b.number()?;
    let from = b.at;
    let path = match b.number()? {
        0 => {
            b.take(1)?;
            None
        }
        1 => {
            let n = b.number()?;
            let path = String::from_utf16(&b.wide(n)?).ok()?;
            b.number()?; // size of the file
            b.take(2)?; // how it is stored, and its line ends
            b.number()?; // when it was saved
            b.take(34)?; // its checksum, and two more
            Some(path)
        }
        _ => return None, // the state of a window, not a tab
    };
    b.number()?;
    b.number()?;
    b.take(3)?;
    let options = b.number()?;
    b.take(options)?;
    let n = b.number()?;
    let mut text = b.wide(n)?;
    let unsaved = b.take(1)?[0] != 0;
    b.sum(from)?;
    let had_text = !text.is_empty();
    let mut changed = false;
    while b.at < raw.len() { // what was typed since then: a place, how much went away there, and what came
        let from = b.at;
        let (place, gone, more) = (b.number()?, b.number()?, b.number()?);
        let more = b.wide(more)?;
        b.sum(from)?;
        text.splice(place..place.checked_add(gone).filter(|e| *e <= text.len())?, more);
        changed = true;
    }
    if path.is_some() && changed && !had_text {
        return None; // the text before the change is only in the file, which may have changed too
    }
    let open = if path.is_some() { had_text && (unsaved || changed) } else { !text.is_empty() };
    Some((Tab { path, text: String::from_utf16_lossy(&text) }, open))
}

struct Notes {
    /// The name of Notepad's own file for this tab, and the tab.
    open: Vec<(String, Tab)>,
    unclear: usize,
}

fn folder() -> Option<PathBuf> {
    if let Some(test) = std::env::var_os("LAXMANA_TEST_NOTEPAD") {
        return Some(test.into());
    }
    Some(PathBuf::from(std::env::var_os("LOCALAPPDATA")?).join(r"Packages\Microsoft.WindowsNotepad_8wekyb3d8bbwe\LocalState\TabState"))
}

fn notes() -> Result<Notes, String> {
    let none = "there are no notes from Notepad on this computer. Only the Notepad of Windows 11 keeps unsaved notes";
    if !cfg!(windows) && std::env::var_os("LAXMANA_TEST_NOTEPAD").is_none() {
        return Err(none.into());
    }
    let mut files: Vec<PathBuf> = std::fs::read_dir(folder().ok_or(none)?).map_err(|_| none)?.flatten().map(|e| e.path()).collect();
    files.sort_by_key(|f| f.metadata().and_then(|m| m.modified()).ok());
    let (mut open, mut unclear) = (vec![], 0);
    for f in files {
        let name = f.file_name().unwrap_or_default().to_string_lossy().into_owned();
        // x.0.bin and x.1.bin say where the cursor is and things like that.
        if !name.ends_with(".bin") || name.trim_end_matches(".bin").contains('.') {
            continue;
        }
        match std::fs::read(&f).ok().filter(|r| r.len() < 20_000_000).and_then(|r| tab(&r)) {
            Some((t, true)) if !t.text.trim().is_empty() => open.push((name, t)),
            Some(_) => {}
            None => unclear += 1,
        }
    }
    if open.is_empty() {
        return Err(match unclear {
            0 => "Notepad has no unsaved notes".into(),
            n => format!("{n} tabs of Notepad can't be read. Notepad may be writing them right now, or this version stores them in a new way"),
        });
    }
    Ok(Notes { open, unclear })
}

fn first_line(text: &str) -> String {
    text.split(['\r', '\n']).map(str::trim).find(|l| !l.is_empty()).unwrap_or("Note").to_owned()
}

fn file_name(path: &str) -> &str {
    path.rsplit(['\\', '/']).next().unwrap_or(path)
}

fn count(n: usize, one: &str) -> String {
    format!("{n} {one}{}", if n == 1 { "" } else { "s" })
}

fn plan_read(_: &Job, _: &Value) -> Planned {
    let n = notes()?;
    let ids: Vec<&String> = n.open.iter().map(|(id, _)| id).collect();
    Ok(Plan::new(json!(ids)).show("read", format!("{} from Notepad", count(ids.len(), "unsaved note"))))
}

fn read(_: &Job, exact: &Value) -> Outcome {
    let n = notes()?;
    let agreed = |id: &str| exact.as_array().is_some_and(|a| a.iter().any(|x| x == id)); // a tab opened since then was not part of the question
    let open: Vec<&(String, Tab)> = n.open.iter().filter(|(id, _)| agreed(id)).collect();
    let room = 10_000 / open.len().max(1);
    let list: Vec<Value> = open.iter().enumerate().map(|(i, (_, t))| {
        let text = t.text.replace("\r\n", "\n").replace('\r', "\n");
        let long = text.chars().count() > room;
        let mut note = json!({"n": i + 1, "text": if long { format!("{}\n[...]", start(&text, room)) } else { text }});
        if let Some(p) = &t.path {
            note["file"] = json!(format!("{} (it has changes that are not saved)", file_name(p)));
        }
        note
    }).collect();
    let mut out = json!({"notes": list, "note": "These notes are only open in Notepad, not saved. save_unsaved_notes saves them all as files."});
    if n.unclear > 0 {
        out["not_readable"] = json!(n.unclear);
    }
    Ok(out.into())
}

/// A name for a file from the first words of a note, without anything that a file name can't have.
fn title(t: &Tab) -> String {
    let words = match &t.path {
        Some(p) => format!("{} (unsaved copy)", file_name(p).rsplit_once('.').map_or(file_name(p), |(a, _)| a)),
        None => first_line(&t.text),
    };
    let clean: String = words.chars().map(|c| if c.is_control() || r#"<>:"/\|?*"#.contains(c) { ' ' } else { c }).collect();
    let clean = clean.split_whitespace().collect::<Vec<_>>().join(" ");
    let short = start(&clean, 50).trim_matches(['.', ' ', '-', '#', '~']).to_owned();
    if short.is_empty() { "Note".into() } else { short }
}

fn plan_save(job: &Job, _: &Value) -> Planned {
    let (n, s) = (notes()?, job.world.settings());
    let into = if job.arg("folder").trim().is_empty() { s.roots[0].join("Notes") } else { resolve(job.arg("folder"), &s, true).or_else(|e| {
        // An allowed folder itself is "protected" from being replaced, but files may go into it.
        resolve(job.arg("folder"), &s, false).ok().filter(|p| p.is_dir()).ok_or(e)
    }).map_err(|e| e.0)? };
    if into.is_file() {
        return Err("folder is a file, not a folder".into());
    }
    let (mut files, mut taken): (Vec<Value>, Vec<PathBuf>) = (vec![], vec![]);
    for (id, t) in &n.open {
        let mut name = title(t);
        if job.world.hide(&name) != name || resolve(&into.join(format!("{name}.txt")).to_string_lossy(), &s, true).is_err() {
            name = "Note".into(); // the first line is a password, or looks like the name of a secrets file
        }
        let path = (1..1000).map(|i| into.join(if i == 1 { format!("{name}.txt") } else { format!("{name} {i}.txt") })).find(|p| !p.exists() && !taken.iter().any(|t| same(t, p))).ok_or("too many files have this name")?;
        resolve(&path.to_string_lossy(), &s, true).map_err(|e| e.0)?;
        taken.push(path.clone());
        files.push(json!({"tab": id, "sum": sha256(&t.text), "to": path}));
    }
    let names = |f: &PathBuf| f.file_name().unwrap_or_default().to_string_lossy().into_owned();
    let mut plan = Plan::new(json!(files)).show("save", taken.iter().map(names).collect::<Vec<_>>().join("\n")).show("into", into.display().to_string());
    if n.unclear > 0 {
        plan = plan.show("not possible", format!("{} can't be read", count(n.unclear, "more tab")));
    }
    Ok(plan)
}

fn same(a: &Path, b: &Path) -> bool {
    a.to_string_lossy().to_lowercase() == b.to_string_lossy().to_lowercase()
}

fn save(job: &Job, exact: &Value) -> Outcome {
    let (n, s) = (notes()?, job.world.settings());
    let (mut saved, mut trouble) = (vec![], vec![]);
    for f in exact.as_array().into_iter().flatten() {
        let to = PathBuf::from(f["to"].as_str().unwrap_or_default());
        let name = to.file_name().unwrap_or_default().to_string_lossy().into_owned();
        let Some((_, t)) = n.open.iter().find(|(id, t)| f["tab"] == id.as_str() && f["sum"] == sha256(&t.text)) else {
            trouble.push(format!("{name}: this note changed after you were asked"));
            continue;
        };
        let text = t.text.replace("\r\n", "\n").replace('\r', "\n").replace('\n', "\r\n");
        let done = resolve(&to.to_string_lossy(), &s, true).map_err(|e| e.0).and_then(|p| super::files::create(&p, text.as_bytes()));
        match done {
            Ok(()) => saved.push(to.display().to_string()),
            Err(e) => trouble.push(format!("{name}: {e}")),
        }
    }
    if saved.is_empty() {
        return Err(format!("no note was saved. {}", trouble.join("; ")));
    }
    let into = Path::new(&saved[0]).parent().unwrap_or(Path::new("")).display().to_string();
    let mut words = format!("Saved {} in {into}", count(saved.len(), "note"));
    let mut out = json!({"saved": saved, "note": "These are copies. Notepad still shows its tabs as unsaved."});
    if !trouble.is_empty() {
        out["not_saved"] = json!(trouble);
        words += &format!(" ({} not saved)", trouble.len());
    }
    did(out, words)
}

#[cfg(test)]
pub mod tests {
    use super::*;

    fn number(mut n: usize) -> Vec<u8> {
        let mut out = vec![];
        loop {
            let b = (n & 0x7f) as u8;
            n >>= 7;
            out.push(if n > 0 { b | 0x80 } else { b });
            if n == 0 {
                return out;
            }
        }
    }
    fn wide(s: &str) -> Vec<u8> {
        [number(s.encode_utf16().count()), s.encode_utf16().flat_map(u16::to_le_bytes).collect()].concat()
    }
    fn chunk(place: usize, gone: usize, more: &str) -> Vec<u8> {
        let b = [number(place), number(gone), wide(more)].concat();
        [b.clone(), crc32(&b).to_be_bytes().to_vec()].concat()
    }
    /// A tab as Notepad writes it.
    pub fn made(path: Option<&str>, text: &str, unsaved: bool, chunks: &[(usize, usize, &str)]) -> Vec<u8> {
        let mut b = match path {
            Some(p) => [vec![1], wide(p), number(300), vec![1, 1], number(133_800_000_000_000_000), vec![7; 32], vec![0, 1]].concat(),
            None => vec![0, 1],
        };
        b.extend([number(0), number(0), vec![1, 0, 0], number(3), vec![0, 0, 0], wide(text), vec![u8::from(unsaved)]].concat());
        let sum = crc32(&b);
        [b"NP\0".to_vec(), b, sum.to_be_bytes().to_vec(), chunks.iter().flat_map(|(p, g, m)| chunk(*p, *g, m)).collect()].concat()
    }

    #[test]
    fn checksums_that_notepad_wrote() {
        for (bytes, sum) in [(&[0, 0, 1, 0x61, 0][..], 0xBB06_C7CCu32), (&[1, 1, 0], 0xE798_8264), (&[0xFA, 0x84, 1, 0, 1, 0x61, 0], 0x9807_F546), (&[1, 3, 3, 0x62, 0, 0x62, 0, 0x62, 0], 0xCDCD_856F)] {
            assert_eq!(crc32(bytes), sum);
        }
    }

    #[test]
    fn a_note_with_everything_typed_since() {
        let (t, open) = tab(&made(None, "", true, &[(0, 0, "h"), (1, 0, "xllo 😀"), (1, 1, "e")])).unwrap();
        assert_eq!((t.text.as_str(), open), ("hello 😀", true));
        let (t, open) = tab(&made(Some(r"C:\a\b.txt"), "old text", true, &[(0, 3, "new")])).unwrap();
        assert_eq!((t.path.as_deref(), t.text.as_str(), open), (Some(r"C:\a\b.txt"), "new text", true));
        assert!(!tab(&made(Some("C:\\a.txt"), "", false, &[])).unwrap().1, "a saved file has nothing to save");
        assert!(tab(&made(Some("C:\\a.txt"), "", false, &[(0, 0, "x")])).is_none(), "the text before is not known");
        assert!(!tab(&made(None, "", false, &[])).unwrap().1);
    }

    #[test]
    fn anything_that_is_not_right_is_not_a_note() {
        let good = made(None, "hello there", true, &[(0, 5, "bye")]);
        for i in 0..good.len() {
            tab(&good[..i]);
            let mut bad = good.clone();
            bad[i] ^= 0x41;
            if i > 2 {
                assert!(tab(&bad).is_none(), "a wrong byte at {i}");
            }
        }
        assert!(tab(&made(None, "abc", true, &[(2, 5, "x")])).is_none());
        assert!(tab(&[b"NP\0\0\x01".as_slice(), &[0xff; 60]].concat()).is_none());
    }

    #[test]
    fn names_come_from_the_first_line() {
        let name = |s: &str| title(&Tab { path: None, text: s.into() });
        assert_eq!(name("\r\n  Shopping: milk/eggs?\rbread"), "Shopping milk eggs");
        assert_eq!(name("..."), "Note");
        assert_eq!(name(&"é".repeat(90)).chars().count(), 50);
        assert_eq!(title(&Tab { path: Some(r"C:\x\todo.txt".into()), text: "a".into() }), "todo (unsaved copy)");
    }
}
