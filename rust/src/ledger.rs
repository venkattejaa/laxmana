//! What really happened while one message was answered. The tools write it, the model never does, and the answer is compared with it.

use serde_json::Value;

#[derive(Clone, Debug, PartialEq)]
pub enum End {
    Ok,
    Failed(String),
    /// By the user, or by a rule.
    Refused(String),
}

#[derive(Clone, Debug)]
pub struct Entry {
    pub tool: String,
    pub end: End,
    /// Whether this tool saves, sends or changes something when it works. Looking and opening do not count.
    pub changes: bool,
    /// For the user, in words of the program: "Saved 2 notes in Documents\Notes".
    pub did: Option<String>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Source {
    pub title: String,
    pub url: String,
}

#[derive(Clone, Debug, Default)]
pub struct Ledger {
    pub entries: Vec<Entry>,
    /// Pages that a tool returned.
    pub sources: Vec<Source>,
    /// Pictures that a tool took and the model has not seen yet.
    pub pictures: Vec<Vec<u8>>,
}

impl Ledger {
    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    /// Something was saved, sent or changed.
    pub fn changed(&self) -> bool {
        self.entries.iter().any(|e| e.changes && e.end == End::Ok)
    }

    pub fn did(&self) -> Vec<String> {
        self.entries.iter().filter(|e| e.end == End::Ok).filter_map(|e| e.did.clone()).collect()
    }

    pub fn refused_by_user(&self) -> bool {
        self.entries.iter().any(|e| matches!(&e.end, End::Refused(why) if why == crate::gate::SAID_NO))
    }

    /// The last step that did not work, and why. Nothing if the same tool worked later.
    pub fn trouble(&self) -> Option<(&str, &str)> {
        let (i, e, why) = self.entries.iter().enumerate().rev().find_map(|(i, e)| match &e.end {
            End::Failed(why) | End::Refused(why) => Some((i, e, why)),
            End::Ok => None,
        })?;
        let later = self.entries[i..].iter().any(|x| x.tool == e.tool && x.end == End::Ok);
        (!later).then_some((e.tool.as_str(), why.as_str()))
    }

    /// Remembers the pages in a result: {"results": [{"url", "title"}]} or {"url", "title"}.
    pub fn see(&mut self, result: &Value) {
        let one = [result.clone()];
        for r in result["results"].as_array().map_or(&one[..], |a| a.as_slice()) {
            if let Some(url) = r["url"].as_str().filter(|u| self.sources.iter().all(|s| s.url != **u)) {
                self.sources.push(Source { title: r["title"].as_str().unwrap_or(url).to_owned(), url: url.to_owned() });
            }
        }
    }
}
