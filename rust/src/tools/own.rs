//! The user's own tools, from tools.json in the data folder. It is read again when it changes.
//!
//! [{"name": "git_status", "description": "Show changes in a git repository",
//!   "params": {"folder": 500}, "run": ["git", "-C", "{folder}", "status", "--short"]}]
//!
//! Each item of "run" goes to the program as one argument, and no shell reads it. The first one, the program, can't have a parameter in it.
//! These tools always ask, unless autonomous mode is on. The file has no way to change that.

use std::path::Path;
use std::sync::{Arc, LazyLock, RwLock};
use std::time::SystemTime;

use futures_util::FutureExt;
use regex::Regex;
use serde_json::{Value, json};

use super::commands::program;
use super::{Kind, Outcome, Param, Plan, Planned, Step, Tool, did, needs};

const MOST: usize = 30;

struct Read {
    changed: Option<SystemTime>,
    tools: &'static [Tool],
}

static NOW: RwLock<Read> = RwLock::new(Read { changed: None, tools: &[] });

pub fn all() -> &'static [Tool] {
    NOW.read().unwrap_or_else(|e| e.into_inner()).tools
}

/// Reads the file if it is another one than before. Err: what is wrong with it, said once. Then none of its tools can be used.
pub fn refresh(data: &Path) -> Result<(), String> {
    read_again(&NOW, data)
}

fn read_again(now: &RwLock<Read>, data: &Path) -> Result<(), String> {
    let path = data.join("tools.json");
    let changed = path.metadata().and_then(|m| m.modified()).ok();
    if now.read().unwrap_or_else(|e| e.into_inner()).changed == changed {
        return Ok(());
    }
    let read = if changed.is_some() { std::fs::read_to_string(&path).map_err(|e| e.to_string()).and_then(|t| parse(&t)) } else { Ok(vec![]) };
    let (tools, end) = match read {
        Ok(tools) => (tools, Ok(())),
        Err(why) => (vec![], Err(format!("Your own tools can't be used: {why}. The file is {}", path.display()))),
    };
    // They stay in memory until the end, like the built-in ones. That is a few hundred bytes for each time somebody edits the file.
    *now.write().unwrap_or_else(|e| e.into_inner()) = Read { changed, tools: tools.leak() };
    end
}

fn keep(s: &str) -> &'static str {
    s.to_owned().leak()
}

fn parse(text: &str) -> Result<Vec<Tool>, String> {
    static NAME: LazyLock<Regex> = LazyLock::new(|| Regex::new("^[a-z][a-z0-9_]{1,40}$").expect("a fixed pattern"));
    static SLOT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\{(\w+)\}").expect("a fixed pattern"));
    let data: Value = serde_json::from_str(text.trim_start_matches('\u{feff}')).map_err(|e| format!("it is not JSON ({e})"))?;
    let list = data.as_array().filter(|l| l.len() <= MOST).ok_or(format!("it must be a list of at most {MOST} tools"))?;
    let mut out: Vec<Tool> = vec![];
    for t in list {
        let o = t.as_object().filter(|o| o.keys().all(|k| ["name", "description", "params", "run"].contains(&k.as_str()))).ok_or("a tool can only have name, description, params and run")?;
        let name = o.get("name").and_then(Value::as_str).filter(|n| NAME.is_match(n)).ok_or("a name must be small letters, digits and _")?;
        if super::built_in(name).is_some() || out.iter().any(|t| t.name == name) {
            return Err(format!("the name {name} is used already"));
        }
        let mut params: Vec<Param> = vec![];
        for (p, most) in o.get("params").map(|p| p.as_object().ok_or(format!("{name}: params must be like {{\"folder\": 500}}"))).transpose()?.into_iter().flatten() {
            let most = most.as_u64().filter(|n| (1..=8000).contains(n) && NAME.is_match(p)).ok_or(format!("{name}: a parameter needs a name in small letters, and its greatest length up to 8000"))?;
            params.push(needs(keep(p), keep(p), most as usize));
        }
        let run: Vec<String> = o.get("run").and_then(|r| r.as_array()?.iter().map(|a| a.as_str().filter(|a| !a.is_empty()).map(str::to_owned)).collect()).filter(|r: &Vec<String>| !r.is_empty()).ok_or(format!("{name}: run must be a list of texts"))?;
        if SLOT.is_match(&run[0]) {
            return Err(format!("{name}: the program itself can't be a parameter"));
        }
        // Windows gives these to cmd.exe, which reads an argument again, so it could become a second command.
        if [".bat", ".cmd"].iter().any(|e| run[0].to_lowercase().ends_with(e)) {
            return Err(format!("{name}: batch files can't be used"));
        }
        let mut used: Vec<&str> = run.iter().flat_map(|a| SLOT.captures_iter(a).filter_map(|c| c.get(1)).map(|m| m.as_str())).collect();
        used.sort_unstable();
        used.dedup();
        let mut named: Vec<&str> = params.iter().map(|p| p.name).collect();
        named.sort_unstable();
        if used != named {
            return Err(format!("{name}: run and params don't have the same parameters"));
        }
        let about = o.get("description").and_then(Value::as_str).unwrap_or(name);
        let plan = move |job: Arc<super::Job>, _: Value| -> Planned {
            let argv: Vec<String> = run.iter().map(|a| SLOT.replace_all(a, |c: &regex::Captures| job.arg(&c[1]).to_owned()).into_owned()).collect(); // in one go, so a value can't bring a new {slot}
            Ok(Plan::new(json!(argv)).show("will run", json!(argv).to_string()))
        };
        out.push(Tool { name: keep(name), kind: Kind::Computer, about: keep(crate::gate::start(about, 300)), params, asks: true, changes: true, outside: true, note: "This is one of your own tools.",
                        plan: Step::Made(Box::new(move |j, v| std::future::ready(plan(j, v)).boxed())), run: Step::Made(Box::new(move |j, e| run_it(name_of(&e), j, e).boxed())) });
    }
    Ok(out)
}

fn name_of(argv: &Value) -> String {
    argv[0].as_str().unwrap_or_default().to_owned()
}

async fn run_it(what: String, job: Arc<super::Job>, exact: Value) -> Outcome {
    let argv: Vec<String> = serde_json::from_value(exact).map_err(|e| e.to_string())?;
    let seconds = job.world.settings().command_seconds;
    let done = super::commands::report(program(&argv, seconds).await?, seconds)?;
    did(done.result, format!("Ran {what}"))
}

/// Whether a message names one of them, so that it gets them.
pub fn named_in(text: &str) -> bool {
    names(all(), text)
}

fn names(tools: &[Tool], text: &str) -> bool {
    let low = format!(" {} ", text.to_lowercase().split(|c: char| !c.is_alphanumeric()).filter(|w| !w.is_empty()).collect::<Vec<_>>().join(" ")); // whole words
    tools.iter().any(|t| low.contains(&format!(" {} ", t.name.replace('_', " "))))
}

#[cfg(test)]
mod tests {
    use super::*;

    const GOOD: &str = r#"[{"name": "git_status", "description": "Show changes", "params": {"folder": 500}, "run": ["git", "-C", "{folder}", "status"]}, {"name": "my_date", "run": ["date"]}]"#;

    #[test]
    fn good_and_bad_files() {
        let t = parse(GOOD).unwrap();
        assert!(t.len() == 2 && t.iter().all(|t| t.asks && t.outside && t.changes) && t[0].params[0].most == 500);
        for (bad, why) in [("{", "not JSON"), ("{}", "a list"), (r#"[{"name": "A b", "run": ["x"]}]"#, "small letters"), (r#"[{"name": "run_command", "run": ["x"]}]"#, "used already"), (r#"[{"name": "ab", "run": []}]"#, "list of texts"),
                           (r#"[{"name": "ab", "params": {"p": 5}, "run": ["{p}"]}]"#, "small letters"), (r#"[{"name": "ab", "params": {"pp": 5}, "run": ["{pp}"]}]"#, "can't be a parameter"), (r#"[{"name": "ab", "run": ["x", "{pp}"]}]"#, "same parameters"),
                           (r#"[{"name": "ab", "asks": false, "run": ["x"]}]"#, "can only have"), (r#"[{"name": "ab", "run": ["x.CMD"]}]"#, "batch"), (r#"[{"name": "ab", "params": {"pp": 9000}, "run": ["x", "{pp}"]}]"#, "8000")] {
            let said = parse(bad).err().unwrap_or_default();
            assert!(said.contains(why), "{bad}: {said}");
        }
    }

    #[tokio::test]
    async fn a_value_stays_one_argument() {
        let dir = tempfile::tempdir().unwrap();
        let world = Arc::new(super::super::World::new(crate::config::Settings::load(dir.path()).unwrap(), Arc::new(crate::store::Store::open(&dir.path().join("a.db")).unwrap())));
        let t = &parse(GOOD).unwrap()[0];
        let job = Arc::new(super::super::Job { session: "a".into(), args: t.arguments(&json!({"folder": "a b\" & {folder}; echo x"})).unwrap(), world, cancel: Default::default() });
        let plan = t.plan.go(job, Value::Null).await.unwrap().unwrap();
        assert_eq!(plan.exact, json!(["git", "-C", "a b\" & {folder}; echo x", "status"]));
    }

    #[test]
    fn the_file_is_read_again_when_it_changes() {
        let now = RwLock::new(Read { changed: None, tools: &[] });
        let tools = || now.read().unwrap().tools;
        let dir = tempfile::tempdir().unwrap();
        let f = dir.path().join("tools.json");
        std::fs::write(&f, GOOD).unwrap();
        read_again(&now, dir.path()).unwrap();
        assert!(tools().len() == 2 && names(tools(), "show me the git status of laxmana") && !names(tools(), "hello") && !names(tools(), "git statuses"));
        std::fs::write(&f, "oops").unwrap();
        std::fs::File::options().write(true).open(&f).unwrap().set_modified(SystemTime::now() + std::time::Duration::from_secs(5)).unwrap();
        assert!(read_again(&now, dir.path()).unwrap_err().contains("not JSON") && tools().is_empty());
        assert!(read_again(&now, dir.path()).is_ok(), "said once");
        std::fs::remove_file(&f).unwrap();
        assert!(read_again(&now, dir.path()).is_ok() && tools().is_empty());
    }
}
