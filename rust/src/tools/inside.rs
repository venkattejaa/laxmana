//! Works inside the windows of other programs: which are open, what is in one, using its buttons and fields, typing and keys.
//!
//! The exact window is found before the user is asked. If it closes or shows something else after the yes, nothing is done. Terminals, code
//! editors, password managers and Laxmana's own page are off limits: they could run commands without a question, or answer one.

use std::sync::LazyLock;
use std::time::Duration;

use regex::Regex;
use serde_json::{Map, Value, json};

use super::{Job, Kind, Outcome, Plan, Planned, Step, Tool, did, needs};

const WINDOW: &str = "a part of the title of the window, like Notepad";
const KEEP_OFF: &str = "Don't use the mouse and keyboard until it is done. If the window does not come to the front by itself, click it within ten seconds.";

pub fn tools() -> Vec<Tool> {
    let t = |name, about, params, changes, plan, run| Tool { name, kind: Kind::Apps, about, params, asks: true, changes, outside: true, note: "", plan, run };
    vec![
        t("list_windows", "List the titles of the open windows.", vec![], false, Step::Here(plan_list), Step::Here(list)),
        t("read_window", "Read the text, buttons and fields in an open window. Do this before use_window.", vec![needs("window", WINDOW, 200)], false, Step::Here(plan_read), Step::Here(read)),
        Tool { note: "Hold Esc to stop.", ..t("use_window", "Use buttons and fields in an open window, up to 10 steps. Copy type and name exactly from read_window.",
          vec![needs("window", WINDOW, 200), needs("steps", "one step on each line: action | type | name, like click | Button | Save. Actions: click, set_text, turn_on, turn_off, select, expand, collapse, show. For set_text: set_text | Edit | City | Hyderabad", 8000)],
          true, Step::Here(plan_use), Step::Here(use_it)) },
        Tool { note: KEEP_OFF, ..t("type_text", "Type text into an open window, where its cursor is. A line break presses Enter.", vec![needs("window", WINDOW, 200), needs("text", "the text", 3000)], true, Step::Here(plan_type), Step::Here(type_text)) },
        Tool { note: KEEP_OFF, ..t("press_key", "Press one key or shortcut in an open window.", vec![needs("window", WINDOW, 200), needs("keys", "like enter, ctrl+s or alt+f4", 30)], true, Step::Here(plan_key), Step::Here(press_key)) },
    ]
}

// ---------------------------------------------------------------- windows

#[derive(Clone, Debug, PartialEq)]
struct Window {
    id: i64,
    pid: u32,
    title: String,
    program: String,
}

fn off_limits(w: &Window) -> bool {
    static PROGRAMS: LazyLock<Regex> = LazyLock::new(|| Regex::new(concat!(
        r"^(windowsterminal|cmd|powershell|powershell_ise|pwsh|conhost|openconsole|wsl|wslhost|bash|mintty|alacritty|wezterm-gui|putty|[\w-]*terminal[\w-]*|konsole|yakuake|xterm|urxvt.*|rxvt.*|st|foot|",
        r"footclient|kitty|ghostty|tilix|terminator|terminology|guake|tilda|ptyxis.*|kgx|iterm.*|warp|sh|zsh|fish|dash|tmux.*|python[\w.]*|py|uv|claude|laxmana|1password|bitwarden|seahorse|kwalletmanager.*|",
        r"kwalletd.*|gcr-prompter|pinentry.*|polkit-.*|keychain access|passwords|securityagent|keepass|keepassxc|lastpass|dashlane|nordpass|protonpass|proton pass|credentialuibroker|consent|sechealthui|",
        r"securityhealth.*|code|code - insiders|code-insiders|code-oss|codium|zed|zed-editor|cursor|windsurf|vscodium|idea64|pycharm64|studio64|devenv)$")).expect("a fixed pattern"));
    let name = w.program.to_lowercase();
    let name = name.strip_suffix(".exe").unwrap_or(&name);
    name.is_empty() || PROGRAMS.is_match(name) || own_page(&w.title)
}

/// Every title of Laxmana's page begins like this.
fn own_page(title: &str) -> bool {
    static OWN: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)^\s*laxmana\b").expect("a fixed pattern"));
    OWN.is_match(title)
}

fn program_of(pid: u32) -> String {
    let pid = sysinfo::Pid::from_u32(pid);
    let mut sys = sysinfo::System::new();
    sys.refresh_processes_specifics(sysinfo::ProcessesToUpdate::Some(&[pid]), true, sysinfo::ProcessRefreshKind::nothing());
    sys.process(pid).map(|p| p.name().to_string_lossy().into_owned()).unwrap_or_default()
}

/// Exactly one, or why not. The reasons never tell the model the titles of other windows.
fn choose(wanted: &str, windows: Vec<Window>) -> Result<Window, String> {
    let want = wanted.trim().to_lowercase();
    if want.chars().count() < 3 {
        return Err("window must be at least 3 letters of the title".into());
    }
    let exact: Vec<&Window> = windows.iter().filter(|w| w.title.to_lowercase() == want).collect();
    let program = |w: &Window| w.program.to_lowercase().trim_end_matches(".exe") == want;
    let found = if exact.is_empty() { windows.iter().filter(|w| w.title.to_lowercase().contains(&want) || program(w)).collect() } else { exact };
    match found[..] {
        [] => Err("no open window has that title. Open the app first, or use list_windows".into()),
        [one] if off_limits(one) => Err("that window is off limits".into()),
        [one] => Ok(one.clone()),
        _ => Err(format!("{} windows fit; use more of the title", found.len())),
    }
}

fn plan_window(job: &Job, more: Value) -> Planned {
    let w = choose(job.arg("window"), system::windows()?)?;
    Ok(Plan::new(json!({"id": w.id, "pid": w.pid, "title": w.title, "more": more})).show("window", w.title).show("program", w.program))
}

/// The window that the user agreed to, unless it closed or shows something else now.
fn again(exact: &Value) -> Result<Window, String> {
    let w = system::describe(exact["id"].as_i64().unwrap_or_default());
    if exact["pid"] != w.pid || exact["title"] != w.title.as_str() || off_limits(&w) {
        return Err("the window changed after the user was asked, so nothing was done".into());
    }
    Ok(w)
}

fn plan_list(_: &Job, _: &Value) -> Planned {
    system::windows()?;
    Ok(Plan::new(json!({})).show("list", "the titles of all open windows"))
}

fn list(_: &Job, _: &Value) -> Outcome {
    let open: Vec<String> = system::windows()?.into_iter().filter(|w| !off_limits(w)).map(|w| format!("{} ({})", w.title, w.program)).collect();
    Ok(json!({"windows": open}).into())
}

// ---------------------------------------------------------------- buttons and fields

/// A name as it is listed: on one line, without the sign between the parts, and not too long. Steps are compared in the same form.
#[cfg(any(windows, test))]
fn as_listed(name: &str) -> String {
    let one = name.split_whitespace().collect::<Vec<_>>().join(" ").replace('|', "/");
    let short = crate::gate::start(&one, 200);
    if short.len() == one.len() { one } else { format!("{short}...") }
}

#[derive(Clone, Debug, PartialEq)]
struct Do {
    what: &'static str,
    kind: String,
    name: String,
    id: Option<String>,
    text: String,
}

/// The name of an action, and how the card says it.
const ACTIONS: &[(&str, &str)] = &[("click", "Click"), ("set_text", "Replace the text in"), ("turn_on", "Turn on"), ("turn_off", "Turn off"), ("select", "Select"), ("expand", "Open"), ("collapse", "Close"), ("show", "Point at")];

/// Lines like "click | Button | Save", or the same as a list of objects. A field that starts with id= is the id of the control.
fn steps(text: &str) -> Result<Vec<Do>, String> {
    let from_json = |o: &Map<String, Value>| -> Vec<String> {
        let get = |names: &[&str]| names.iter().find_map(|n| o.get(*n)?.as_str()).unwrap_or_default().to_owned();
        let mut parts = vec![get(&["do", "action"]), get(&["type"]), get(&["name"])];
        parts.extend(Some(get(&["id"])).filter(|i| !i.is_empty()).map(|i| format!("id={i}")));
        parts.extend(Some(get(&["text", "value"])).filter(|t| !t.is_empty()));
        parts
    };
    let rows: Vec<Vec<String>> = match serde_json::from_str::<Value>(text.trim()) {
        Ok(Value::Array(a)) if a.iter().all(Value::is_object) => a.iter().filter_map(Value::as_object).map(from_json).collect(),
        Ok(Value::Object(o)) => vec![from_json(&o)],
        _ => text.lines().map(str::trim).filter(|l| !l.is_empty()).map(|l| l.splitn(6, '|').map(|p| p.trim().to_owned()).collect()).collect(),
    };
    if !(1..=10).contains(&rows.len()) {
        return Err("steps must be 1 to 10 lines".into());
    }
    rows.into_iter().enumerate().map(|(i, mut row)| {
        let n = i + 1;
        let id = row.iter().skip(2).position(|p| p.starts_with("id=")).map(|at| row.remove(at + 2)["id=".len()..].trim_matches('"').to_owned()).filter(|i| !i.is_empty());
        let mut parts = row.into_iter();
        let mut next = || parts.next().unwrap_or_default();
        let (action, kind, name) = (next().to_lowercase().replace(' ', "_"), next(), next().trim_matches('"').to_owned());
        let text = parts.collect::<Vec<_>>().join(" | ");
        let what = ACTIONS.iter().find(|a| a.0 == action).ok_or_else(|| format!("line {n}: it must be action | type | name, like click | Button | Save. The actions are {}", ACTIONS.iter().map(|a| a.0).collect::<Vec<_>>().join(", ")))?.0;
        if kind.is_empty() || (name.is_empty() && id.is_none()) {
            return Err(format!("line {n}: the type or the name is missing. It must be action | type | name, like click | Button | Save"));
        }
        if !text.is_empty() && what != "set_text" {
            return Err(format!("line {n}: only set_text has a text after the name"));
        }
        if what == "click" && kind.eq_ignore_ascii_case("checkbox") {
            return Err(format!("line {n}: use turn_on or turn_off for a CheckBox, because a click could switch it the wrong way"));
        }
        Ok(Do { what, kind, name, id, text })
    }).collect()
}

/// What the user reads, made from the same steps that run.
fn in_words(steps: &[Do]) -> String {
    let quote = |t: &str| json!(t).to_string();
    steps.iter().enumerate().map(|(i, s)| {
        let action = ACTIONS.iter().find(|a| a.0 == s.what).map_or("", |a| a.1);
        let id = s.id.as_ref().map_or(String::new(), |i| format!(" (id {})", quote(i)));
        let text = if s.what == "set_text" { format!(" with {}", quote(&s.text)) } else { String::new() };
        format!("{}. {action} {} {}{id}{text}", i + 1, s.kind, quote(&s.name))
    }).collect::<Vec<_>>().join("\n")
}

fn plan_read(job: &Job, _: &Value) -> Planned {
    controls_here()?;
    plan_window(job, Value::Null)
}

fn plan_use(job: &Job, _: &Value) -> Planned {
    controls_here()?;
    let words = in_words(&steps(job.arg("steps"))?);
    Ok(plan_window(job, json!(job.arg("steps")))?.show("will do", words))
}

fn controls_here() -> Result<(), String> {
    if cfg!(windows) { Ok(()) } else { Err("reading and using what is inside other apps works only on Windows for now".into()) }
}

fn read(job: &Job, exact: &Value) -> Outcome {
    let w = again(exact)?;
    let r = system::work_in(&w, vec![], &job.cancel)?;
    Ok(json!({"window": w.title, "controls": r.controls?}).into())
}

struct Worked {
    done: usize,
    trouble: Option<String>,
    note: Option<String>,
    /// What is in the window afterwards.
    controls: Result<String, String>,
}

fn use_it(job: &Job, exact: &Value) -> Outcome {
    let steps = steps(exact["more"].as_str().unwrap_or_default())?;
    let w = again(exact)?;
    let before: Vec<i64> = system::windows()?.iter().map(|w| w.id).collect();
    let (many, r) = (steps.len(), system::work_in(&w, steps, &job.cancel)?);
    let new: Vec<String> = system::windows()?.into_iter().filter(|n| n.pid == w.pid && !before.contains(&n.id) && !off_limits(n)).map(|n| n.title).collect();
    let after = r.controls.unwrap_or_else(|why| why);
    if let Some(why) = r.trouble {
        let so_far = if r.done == 0 { "Nothing was done".to_owned() } else { format!("{} of {many} steps were done", r.done) };
        return Err(format!("stopped at step {}: {why}. {so_far}. In the window now:\n{after}", r.done + 1));
    }
    let mut out = json!({"steps_done": r.done, "controls_now": after});
    if let Some(note) = r.note {
        out["note"] = json!(note);
    }
    if !new.is_empty() {
        out["new_windows"] = json!(new);
    }
    did(out, format!("Used {} ({} step{})", w.title, r.done, if r.done == 1 { "" } else { "s" }))
}

// ---------------------------------------------------------------- the keyboard

const KEYS: &[(&str, u16, &str)] = &[
    ("enter", 0x0D, "Return"), ("tab", 0x09, "Tab"), ("esc", 0x1B, "Escape"), ("space", 0x20, "space"), ("backspace", 0x08, "BackSpace"), ("delete", 0x2E, "Delete"), ("home", 0x24, "Home"), ("end", 0x23, "End"),
    ("pageup", 0x21, "Prior"), ("pagedown", 0x22, "Next"), ("left", 0x25, "Left"), ("up", 0x26, "Up"), ("right", 0x27, "Right"), ("down", 0x28, "Down"),
];
const HELD: &[(&str, u16)] = &[("ctrl", 0x11), ("alt", 0x12), ("shift", 0x10)];

/// One key with ctrl, alt or shift before it, as Windows and as xdotool know them.
fn keys(text: &str) -> Result<(Vec<u16>, String), String> {
    let low = text.to_lowercase().replace(' ', "").replace("control", "ctrl").replace("escape", "esc").replace("return", "enter");
    let mut parts: Vec<&str> = low.split('+').collect();
    let last = parts.pop().unwrap_or_default();
    let (code, name) = match KEYS.iter().find(|k| k.0 == last) {
        Some(k) => (k.1, k.2.to_owned()),
        None if last.len() == 1 && last.as_bytes()[0].is_ascii_alphanumeric() => (u16::from(last.as_bytes()[0].to_ascii_uppercase()), last.to_owned()),
        None => match last.strip_prefix('f').and_then(|n| n.parse::<u16>().ok()).filter(|n| (1..=12).contains(n)) {
            Some(n) => (0x6F + n, format!("F{n}")),
            None => return Err("keys must be one key, with ctrl, alt or shift before it if needed, like ctrl+s".into()),
        },
    };
    let mut codes = vec![];
    for p in &parts {
        let held = HELD.iter().find(|h| h.0 == *p).filter(|h| !codes.contains(&h.1)).ok_or("only ctrl, alt and shift can be held, each once, like ctrl+shift+s")?;
        codes.push(held.1);
    }
    codes.push(code);
    Ok((codes, parts.into_iter().map(str::to_owned).chain([name]).collect::<Vec<_>>().join("+")))
}

fn plan_type(job: &Job, _: &Value) -> Planned {
    if job.arg("text").is_empty() {
        return Err("text is empty".into());
    }
    let text = job.arg("text").replace("\r\n", "\n").replace('\r', "\n");
    if text.chars().any(|c| c.is_control() && c != '\n' && c != '\t') {
        return Err("the text has invisible control characters. Use press_key for keys like esc".into());
    }
    let plan = plan_window(job, json!(text))?.show("text", text.clone());
    let keys = also_presses(&text);
    Ok(if keys.is_empty() { plan } else { plan.show("also presses", keys) })
}

/// The card must show all of what will happen.
fn also_presses(text: &str) -> String {
    let count = |c, name: &str| match text.matches(c).count() { 0 => None, 1 => Some(name.to_owned()), n => Some(format!("{name} ({n} times)")) };
    let keys: Vec<String> = [count('\n', "Enter"), count('\t', "Tab")].into_iter().flatten().collect();
    keys.join(" and ") + if text.contains('\n') { ". In a chat or a form, Enter can send what is there." } else { "" }
}

fn plan_key(job: &Job, _: &Value) -> Planned {
    keys(job.arg("keys"))?;
    Ok(plan_window(job, json!(job.arg("keys")))?.show("keys", job.arg("keys")))
}

/// In a browser the same window can switch to another tab, so there the title must stay the same too.
fn still(now: &Window, w: &Window) -> bool {
    static BROWSERS: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^(google[- ])?(chrome|msedge|microsoft[- ]edge|firefox|brave|opera|vivaldi|arc|chromium|librewolf|safari|epiphany|zen)(\.exe|[- ]browser|-stable|-esr|-bin)?$").expect("a fixed pattern"));
    now.id == w.id && now.pid == w.pid && !off_limits(now) && (now.title == w.title || !BROWSERS.is_match(&now.program.to_lowercase()))
}

fn in_front(w: &Window) -> bool {
    system::front().is_some_and(|f| still(&f, w))
}

/// After a yes, Laxmana's own window is in front. Windows does not always let another one take its place.
fn bring(job: &Job, w: &Window) -> Result<(), String> {
    system::no_page_of_ours(w)?;
    for i in 0..100 {
        if in_front(w) {
            std::thread::sleep(Duration::from_millis(150));
            return Ok(());
        }
        if job.cancel.is_set() {
            return Err("stopped".into());
        }
        if i % 10 == 0 {
            system::to_front(w.id);
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    Err("the window did not come to the front, so nothing was typed. The user can click it and try again".into())
}

/// Line breaks and tabs alone, because Enter can close the window or open another one, and the rest must not land there.
fn pieces(text: &str) -> Vec<String> {
    let mut out: Vec<String> = vec![];
    for c in text.chars() {
        let alone = |s: &str| s == "\n" || s == "\t";
        match out.last_mut() {
            Some(last) if c != '\n' && c != '\t' && !alone(last) && last.chars().count() < 20 => last.push(c),
            _ => out.push(c.into()),
        }
    }
    out
}

fn type_text(job: &Job, exact: &Value) -> Outcome {
    let w = again(exact)?;
    bring(job, &w)?;
    let mut done = 0;
    for piece in pieces(exact["more"].as_str().unwrap_or_default()) {
        if job.cancel.is_set() || !in_front(&w) { // looked at again for every few letters
            return Err(format!("stopped after {done} characters, because {}", if job.cancel.is_set() { "the user stopped it" } else { "another window came to the front" }));
        }
        let sent = match piece.as_str() {
            "\n" => system::press(&keys("enter")?),
            "\t" => system::press(&keys("tab")?),
            text => system::letters(text),
        };
        sent.map_err(|e| format!("stopped after {done} characters: {e}"))?;
        done += piece.chars().count();
        std::thread::sleep(Duration::from_millis(if piece == "\n" { 150 } else { 30 }));
    }
    did(json!({"typed": done, "note": "it was typed; read_window shows what is there now"}), format!("Typed {done} characters into {}", w.title))
}

fn press_key(job: &Job, exact: &Value) -> Outcome {
    let w = again(exact)?;
    let said = exact["more"].as_str().unwrap_or_default();
    let keys = keys(said)?;
    bring(job, &w)?;
    system::press(&keys)?;
    did(json!({"note": "it was pressed; read_window shows what is there now"}), format!("Pressed {said} in {}", w.title))
}

// ---------------------------------------------------------------- each system

#[cfg(windows)]
mod system {
    use std::sync::Arc;
    use std::sync::atomic::{AtomicU8, Ordering::SeqCst};
    use std::sync::mpsc::{RecvTimeoutError, channel};
    use std::time::{Duration, Instant};

    use serde_json::json;
    use windows::Win32::Foundation::{COLORREF, HWND, LPARAM, LRESULT, POINT, RECT, WPARAM};
    use windows::Win32::Graphics::Gdi::CreateSolidBrush;
    use windows::Win32::System::Com::{CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED, CoCreateInstance, CoInitializeEx, CoUninitialize};
    use windows::Win32::UI::Accessibility::*;
    use windows::Win32::UI::HiDpi::{DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, SetThreadDpiAwarenessContext};
    use windows::Win32::UI::Input::KeyboardAndMouse::{GetAsyncKeyState, INPUT, INPUT_0, INPUT_KEYBOARD, KEYBD_EVENT_FLAGS, KEYBDINPUT, KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE, SendInput, VIRTUAL_KEY};
    use windows::Win32::UI::WindowsAndMessaging::*;
    use windows::core::{BOOL, BSTR, w};

    use super::{Do, Window, Worked, as_listed, own_page, program_of};
    use crate::tools::Cancel;

    const OFF_LIMITS: &str = "the window shows something off limits";
    const TYPES: &[&str] = &["Button", "Calendar", "CheckBox", "ComboBox", "Edit", "Hyperlink", "Image", "ListItem", "List", "Menu", "MenuBar", "MenuItem", "ProgressBar", "RadioButton", "ScrollBar", "Slider", "Spinner",
        "StatusBar", "Tab", "TabItem", "Text", "ToolBar", "ToolTip", "Tree", "TreeItem", "Custom", "Group", "Thumb", "DataGrid", "DataItem", "Document", "SplitButton", "Window", "Pane", "Header", "HeaderItem", "Table",
        "TitleBar", "Separator", "SemanticZoom", "AppBar"]; // numbered from 50000
    const SHOWN: &[&str] = &["Button", "CheckBox", "ComboBox", "Edit", "Hyperlink", "ListItem", "MenuItem", "RadioButton", "Slider", "Spinner", "SplitButton", "TabItem", "TreeItem", "Document", "DataItem", "Text", "HeaderItem"];

    fn handle(id: i64) -> HWND {
        HWND(id as isize as *mut _)
    }

    fn pid_of(h: HWND) -> u32 {
        let mut pid = 0;
        unsafe { GetWindowThreadProcessId(h, Some(&mut pid)) };
        pid
    }

    fn title_of(h: HWND) -> String {
        let mut text = [0u16; 512];
        let n = unsafe { GetWindowTextW(h, &mut text) };
        String::from_utf16_lossy(&text[..n.max(0) as usize])
    }

    fn class_of(h: HWND) -> String {
        let mut text = [0u16; 128];
        let n = unsafe { GetClassNameW(h, &mut text) };
        String::from_utf16_lossy(&text[..n.max(0) as usize])
    }

    unsafe extern "system" fn collect(h: HWND, to: LPARAM) -> BOOL {
        (*(to.0 as *mut Vec<HWND>)).push(h);
        true.into()
    }

    pub fn describe(id: i64) -> Window {
        let h = handle(id);
        let pid = pid_of(h);
        let mut program = program_of(pid);
        if program.eq_ignore_ascii_case("applicationframehost.exe") { // Settings, Calculator and others sit inside a shared frame
            let mut children: Vec<HWND> = vec![];
            unsafe { let _ = EnumChildWindows(Some(h), Some(collect), LPARAM(&raw mut children as isize)); }
            program = children.into_iter().find(|c| class_of(*c) == "Windows.UI.Core.CoreWindow").map(|c| program_of(pid_of(c))).unwrap_or_default();
        }
        Window { id, pid, title: title_of(h), program }
    }

    pub fn windows() -> Result<Vec<Window>, String> {
        let mut all: Vec<HWND> = vec![];
        unsafe { EnumWindows(Some(collect), LPARAM(&raw mut all as isize)) }.map_err(|e| e.message())?;
        Ok(all.into_iter().filter(|h| unsafe { IsWindowVisible(*h).as_bool() && GetWindowTextLengthW(*h) > 0 }).map(|h| describe(h.0 as isize as i64)).filter(|w| !w.title.is_empty()).collect())
    }

    pub fn front() -> Option<Window> {
        let h = unsafe { GetForegroundWindow() };
        (!h.is_invalid()).then(|| describe(h.0 as isize as i64))
    }

    pub fn to_front(id: i64) {
        unsafe {
            if IsIconic(handle(id)).as_bool() {
                let _ = ShowWindow(handle(id), SW_RESTORE);
            }
            let _ = SetForegroundWindow(handle(id));
        }
    }

    fn send(events: &[(u16, u16, KEYBD_EVENT_FLAGS)]) -> Result<(), String> {
        let all: Vec<INPUT> = events.iter().map(|(key, scan, flags)| INPUT { r#type: INPUT_KEYBOARD, Anonymous: INPUT_0 { ki: KEYBDINPUT { wVk: VIRTUAL_KEY(*key), wScan: *scan, dwFlags: *flags, time: 0, dwExtraInfo: 0 } } }).collect();
        if unsafe { SendInput(&all, size_of::<INPUT>() as i32) } as usize == all.len() { Ok(()) } else { Err("Windows refused the keys. It may be a window of an administrator".into()) }
    }

    pub fn letters(text: &str) -> Result<(), String> {
        send(&text.encode_utf16().flat_map(|u| [(0, u, KEYEVENTF_UNICODE), (0, u, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)]).collect::<Vec<_>>())
    }

    pub fn press(keys: &(Vec<u16>, String)) -> Result<(), String> {
        let extended = |c: &u16| if (0x21..=0x2E).contains(c) { KEYEVENTF_EXTENDEDKEY } else { KEYBD_EVENT_FLAGS(0) };
        let down = keys.0.iter().map(|c| (*c, 0, extended(c)));
        let up = keys.0.iter().rev().map(|c| (*c, 0, extended(c) | KEYEVENTF_KEYUP));
        send(&down.chain(up).collect::<Vec<_>>())
    }

    // ------------------------------------------------ controls, through the interface that screen readers use

    type Res<T> = windows::core::Result<T>;

    fn in_com<T>(f: impl FnOnce() -> T) -> T {
        unsafe {
            let ok = CoInitializeEx(None, COINIT_MULTITHREADED).is_ok();
            SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
            let out = f();
            if ok {
                CoUninitialize();
            }
            out
        }
    }

    /// In a thread of its own with a limit, because an app that hangs never answers.
    fn timed<T: Send + 'static>(limit: Duration, f: impl FnOnce() -> T + Send + 'static) -> Result<T, RecvTimeoutError> {
        let (say, hear) = channel();
        std::thread::spawn(move || say.send(in_com(f)));
        hear.recv_timeout(limit)
    }

    struct Item {
        e: IUIAutomationElement,
        kind: &'static str,
        name: String,
        id: String,
        enabled: bool,
        away: bool,
        password: bool,
        value: String,
        toggle: Option<i32>,
        selected: bool,
        expanded: Option<i32>,
    }

    unsafe fn items(ui: &IUIAutomation, root: &IUIAutomationElement) -> Res<Vec<Item>> {
        let ask = ui.CreateCacheRequest()?;
        for p in [UIA_NamePropertyId, UIA_ControlTypePropertyId, UIA_AutomationIdPropertyId, UIA_IsEnabledPropertyId, UIA_IsOffscreenPropertyId, UIA_IsPasswordPropertyId, UIA_ValueValuePropertyId,
                  UIA_ToggleToggleStatePropertyId, UIA_SelectionItemIsSelectedPropertyId, UIA_ExpandCollapseExpandCollapseStatePropertyId] {
            ask.AddProperty(p)?;
        }
        let all = root.FindAllBuildCache(TreeScope_Descendants, &ui.ControlViewCondition()?, &ask)?;
        let mut out = vec![];
        for i in 0..all.Length()?.min(5000) {
            let e = all.GetElement(i)?;
            let get = |p| e.GetCachedPropertyValueEx(p, true).ok(); // what the app does not say is not of the right type, and so None
            let text = |p| get(p).and_then(|v| BSTR::try_from(&v).ok()).map(|b| b.to_string()).unwrap_or_default();
            let yes = |p| get(p).and_then(|v| bool::try_from(&v).ok());
            let number = |p| get(p).and_then(|v| i32::try_from(&v).ok());
            let kind = number(UIA_ControlTypePropertyId).and_then(|n| TYPES.get(usize::try_from(n - 50000).ok()?).copied()).unwrap_or("Custom");
            let secret = yes(UIA_IsPasswordPropertyId);
            let password = secret == Some(true) || (kind == "Edit" && secret.is_none()); // a field that does not say counts as one
            out.push(Item {
                kind, password, name: text(UIA_NamePropertyId), id: text(UIA_AutomationIdPropertyId), enabled: yes(UIA_IsEnabledPropertyId) == Some(true), away: yes(UIA_IsOffscreenPropertyId) == Some(true),
                value: if password { String::new() } else { text(UIA_ValueValuePropertyId) }, toggle: number(UIA_ToggleToggleStatePropertyId), selected: yes(UIA_SelectionItemIsSelectedPropertyId) == Some(true),
                expanded: number(UIA_ExpandCollapseExpandCollapseStatePropertyId), e,
            });
        }
        Ok(out)
    }

    /// A browser can show two pages side by side and names its window after one of them, so each page counts. The button that says yes counts too.
    fn shows_blocked(items: &[Item]) -> bool {
        items.iter().any(|i| (i.kind == "Document" && own_page(&i.name)) || (i.kind == "Button" && i.name.trim().eq_ignore_ascii_case("allow once")))
    }

    fn cut(s: &str, n: usize) -> String {
        let short = crate::gate::start(s, n);
        if short.len() == s.len() { s.to_owned() } else { format!("{short}...") }
    }

    unsafe fn lines(h: HWND) -> Result<String, String> {
        let odd = |e: windows::core::Error| format!("the window could not be read ({})", e.message());
        let ui: IUIAutomation = CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER).map_err(odd)?;
        let root = ui.ElementFromHandle(h).map_err(odd)?;
        let mut all = items(&ui, &root).map_err(odd)?;
        let browser = class_of(h).starts_with("Chrome_WidgetWin") || class_of(h).starts_with("Mozilla");
        // Some windows make this only when somebody asks, and a browser first shows its own buttons and the page a moment later.
        for _ in 0..5 {
            if all.len() >= 8 && (!browser || all.iter().any(|i| i.kind == "Document")) {
                break;
            }
            std::thread::sleep(Duration::from_millis(if browser { 400 } else { 200 }));
            all = items(&ui, &root).map_err(odd)?;
        }
        if shows_blocked(&all) {
            return Err(OFF_LIMITS.into());
        }
        let mut out = vec![];
        for i in all.iter().filter(|i| SHOWN.contains(&i.kind) && !(i.name.is_empty() && i.id.is_empty())) {
            if out.len() == 200 {
                out.push("(there are more)".to_owned());
                break;
            }
            let mut s = format!("{} | {}", i.kind, as_listed(&i.name));
            if !i.id.is_empty() {
                s += &format!(" | id={}", i.id);
            }
            for (yes, what) in [(i.password, "password box, hidden"), (i.toggle == Some(1), "on"), (i.toggle == Some(0), "off"), (i.toggle == Some(2), "partly on"), (i.selected, "selected"), (i.expanded == Some(1), "expanded"),
                                (i.expanded == Some(0), "collapsed"), (!i.enabled, "disabled"), (i.away, "scrolled away or hidden")] {
                if yes {
                    s += &format!(" [{what}]");
                }
            }
            let most = if i.kind == "Document" { 3000 } else { 300 };
            let mut value = i.value.clone();
            if i.kind == "Document" && !i.password && let Ok(t) = i.e.GetCurrentPatternAs::<IUIAutomationTextPattern>(UIA_TextPatternId) {
                value = t.DocumentRange().and_then(|r| r.GetText(3000)).map(|b| b.to_string()).unwrap_or(value);
            }
            if !value.is_empty() && value != i.name {
                s += &format!(" = {}", json!(cut(&value, most)));
            }
            out.push(s);
        }
        Ok(if out.is_empty() { "this app does not say what is in its window".into() } else { out.join("\n") })
    }

    unsafe fn act(h: HWND, s: &Do, i: &Item) -> Result<(), String> {
        let odd = |e: windows::core::Error| if e.message().is_empty() { "the app did not do it".to_owned() } else { e.message() };
        if s.what == "show" {
            return point_at(h, i.e.CurrentBoundingRectangle().map_err(odd)?);
        }
        if !i.enabled {
            return Err("it is disabled".into());
        }
        match s.what {
            "set_text" => {
                if i.password {
                    return Err("it is a password box".into());
                }
                let v: IUIAutomationValuePattern = i.e.GetCurrentPatternAs(UIA_ValuePatternId).map_err(|_| "its text can't be set this way. Try type_text")?;
                if v.CurrentIsReadOnly().map_err(odd)?.as_bool() {
                    return Err("its text can't be changed".into());
                }
                v.SetValue(&BSTR::from(&s.text)).map_err(odd)
            }
            "turn_on" | "turn_off" => {
                let t: IUIAutomationTogglePattern = i.e.GetCurrentPatternAs(UIA_TogglePatternId).map_err(|_| "it is not a switch")?;
                let want = if s.what == "turn_on" { ToggleState_On } else { ToggleState_Off };
                for _ in 0..2 { // some have three states
                    if t.CurrentToggleState().map_err(odd)? == want {
                        break;
                    }
                    t.Toggle().map_err(odd)?;
                }
                if t.CurrentToggleState().map_err(odd)? == want { Ok(()) } else { Err("it did not change".into()) }
            }
            "expand" | "collapse" => {
                let x: IUIAutomationExpandCollapsePattern = i.e.GetCurrentPatternAs(UIA_ExpandCollapsePatternId).map_err(|_| "it does not open or close")?;
                if s.what == "expand" { x.Expand() } else { x.Collapse() }.map_err(odd)
            }
            what => {
                let select = i.e.GetCurrentPatternAs::<IUIAutomationSelectionItemPattern>(UIA_SelectionItemPatternId);
                if what == "select" {
                    return select.map_err(|_| "it can't be selected")?.Select().map_err(odd);
                }
                if let Ok(b) = i.e.GetCurrentPatternAs::<IUIAutomationInvokePattern>(UIA_InvokePatternId) {
                    return b.Invoke().map_err(odd);
                }
                select.map_err(|_| "it can't be clicked this way")?.Select().map_err(odd)
            }
        }
    }

    unsafe extern "system" fn plain(h: HWND, m: u32, a: WPARAM, b: LPARAM) -> LRESULT {
        DefWindowProcW(h, m, a, b)
    }

    /// An orange frame for four seconds. Clicks go through it, and it never takes the keyboard.
    unsafe fn point_at(target: HWND, r: RECT) -> Result<(), String> {
        if r.right - r.left < 1 || r.bottom - r.top < 1 {
            return Err("it is not visible on the screen".into());
        }
        if GetWindowLongW(target, GWL_EXSTYLE) as u32 & WS_EX_TOPMOST.0 == 0 { // above the others, without the keyboard
            for after in [HWND_TOPMOST, HWND_NOTOPMOST] {
                let _ = SetWindowPos(target, Some(after), 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
            }
            std::thread::sleep(Duration::from_millis(200));
        }
        let top = GetAncestor(WindowFromPoint(POINT { x: (r.left + r.right) / 2, y: (r.top + r.bottom) / 2 }), GA_ROOT);
        if top != target && pid_of(top) != pid_of(target) {
            return Err("another window covers it".into()); // never point at whatever is in front
        }
        let class = WNDCLASSW { lpfnWndProc: Some(plain), hbrBackground: CreateSolidBrush(COLORREF(0x0045FF)), lpszClassName: w!("LaxmanaFrame"), ..Default::default() };
        RegisterClassW(&class); // the second time it is there already
        let (x, y, wide, high, t) = (r.left - 8, r.top - 8, r.right - r.left + 16, r.bottom - r.top + 16, 5);
        let mut sides = vec![];
        for (x, y, wide, high) in [(x, y, wide, t), (x, y + high - t, wide, t), (x, y, t, high), (x + wide - t, y, t, high)] {
            let style = WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT | WS_EX_LAYERED;
            if let Ok(h) = CreateWindowExW(style, w!("LaxmanaFrame"), w!(""), WS_POPUP, x, y, wide, high, None, None, None, None) {
                let _ = SetLayeredWindowAttributes(h, COLORREF(0), 255, LWA_ALPHA);
                let _ = ShowWindow(h, SW_SHOWNOACTIVATE);
                sides.push(h);
            }
        }
        let end = Instant::now() + Duration::from_secs(4);
        let mut m = MSG::default();
        while Instant::now() < end {
            while PeekMessageW(&mut m, None, 0, 0, PM_REMOVE).as_bool() {
                DispatchMessageW(&m);
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        for h in sides {
            let _ = DestroyWindow(h);
        }
        Ok(())
    }

    const LOOKS: u8 = 0;
    const ACTS: u8 = 1;
    const GIVEN_UP: u8 = 2;

    /// Finds the one control and does the step, unless nobody waits for it any more.
    unsafe fn one(h: HWND, s: &Do, state: &AtomicU8) -> Result<(), String> {
        let odd = |e: windows::core::Error| format!("the window could not be read ({})", e.message());
        let ui: IUIAutomation = CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER).map_err(odd)?;
        let mut found = vec![];
        for i in 0..10 { // the last step may still be changing the window
            if i > 0 {
                std::thread::sleep(Duration::from_millis(300));
            }
            let all = items(&ui, &ui.ElementFromHandle(h).map_err(odd)?).map_err(odd)?;
            if shows_blocked(&all) {
                return Err(OFF_LIMITS.into());
            }
            found = all.into_iter().filter(|i| i.kind.eq_ignore_ascii_case(&s.kind) && as_listed(&i.name) == as_listed(&s.name) && s.id.as_ref().is_none_or(|id| i.id == *id)).collect();
            if !found.is_empty() {
                break;
            }
        }
        match &found[..] {
            [] => Err(format!("there is no {} called {}", s.kind, json!(s.name))),
            [i] if state.compare_exchange(LOOKS, ACTS, SeqCst, SeqCst).is_ok() => act(h, s, i),
            [_] => Err("it took too long".into()),
            many => Err(format!("{} controls fit; add the id, like {} | {} | {} | id=...", many.len(), s.what, s.kind, s.name)),
        }
    }

    enum Step {
        Done(Result<(), String>),
        /// Pressing a button that opens a dialog can wait until the dialog closes.
        Busy,
    }

    fn step(id: i64, s: Do, cancel: &Cancel) -> Step {
        let state = Arc::new(AtomicU8::new(LOOKS));
        let (say, hear) = channel();
        let theirs = state.clone();
        std::thread::spawn(move || {
            let _ = say.send(in_com(|| unsafe { one(handle(id), &s, &theirs) }));
        });
        let (began, mut acts) = (Instant::now(), None);
        loop {
            match hear.recv_timeout(Duration::from_millis(100)) {
                Ok(r) => return Step::Done(r),
                Err(RecvTimeoutError::Disconnected) => return Step::Done(Err("this step crashed".into())),
                Err(RecvTimeoutError::Timeout) => {}
            }
            if state.load(SeqCst) == ACTS {
                if acts.get_or_insert_with(Instant::now).elapsed() > Duration::from_secs(6) {
                    return Step::Busy;
                }
            } else if (cancel.is_set() || began.elapsed() > Duration::from_secs(25)) && state.compare_exchange(LOOKS, GIVEN_UP, SeqCst, SeqCst).is_ok() {
                return Step::Done(Err(if cancel.is_set() { "the user stopped it" } else { "the app took too long to say what is in its window" }.into()));
            }
        }
    }

    /// A browser that shows two pages side by side is named after one of them. The other could be Laxmana's own.
    pub fn no_page_of_ours(w: &Window) -> Result<(), String> {
        let id = w.id;
        let shows = timed(Duration::from_secs(10), move || unsafe {
            let ui: IUIAutomation = CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER)?;
            Ok::<_, windows::core::Error>(shows_blocked(&items(&ui, &ui.ElementFromHandle(handle(id))?)?))
        });
        match shows {
            Ok(Ok(false)) => Ok(()),
            Ok(Ok(true)) => Err(OFF_LIMITS.into()),
            _ => Err("the app did not say what is in its window, so nothing was typed".into()),
        }
    }

    fn wrong(w: &Window) -> Option<&'static str> {
        let h = handle(w.id);
        if !unsafe { IsWindow(Some(h)).as_bool() } || pid_of(h) != w.pid {
            return Some("the window was closed");
        }
        own_page(&title_of(h)).then_some(OFF_LIMITS)
    }

    pub fn work_in(w: &Window, steps: Vec<Do>, cancel: &Cancel) -> Result<Worked, String> {
        let id = w.id;
        let mut out = Worked { done: 0, trouble: None, note: None, controls: Err(String::new()) };
        unsafe { GetAsyncKeyState(0x1B) }; // forgets an Esc from before
        for s in steps {
            let stop = if cancel.is_set() || unsafe { GetAsyncKeyState(0x1B) } != 0 { Some("the user stopped it") } else { wrong(w) };
            if let Some(why) = stop {
                out.trouble = Some(why.into());
                break;
            }
            match step(id, s, cancel) {
                Step::Done(Ok(())) => out.done += 1,
                Step::Done(Err(why)) => {
                    out.trouble = Some(why);
                    break;
                }
                Step::Busy => {
                    out.done += 1;
                    out.note = Some("the last step was started, but the app is still busy. It may have opened a dialog".into());
                    break;
                }
            }
            std::thread::sleep(Duration::from_millis(150));
        }
        out.controls = match wrong(w) {
            Some(why) => Err(why.into()),
            None => timed(Duration::from_secs(20), move || unsafe { lines(handle(id)) }).unwrap_or_else(|_| Err("the app is busy and could not be read".into())),
        };
        Ok(out)
    }
}

#[cfg(not(windows))]
mod system {
    use std::process::{Command, Stdio};

    use super::{Do, Window, Worked, program_of};
    use crate::tools::Cancel;

    fn xdotool(args: &[&str]) -> Result<String, String> {
        if cfg!(target_os = "macos") {
            return Err("working inside other apps is not possible on a Mac yet".into());
        }
        let r = Command::new("xdotool").args(args).stdin(Stdio::null()).output().map_err(|_| "xdotool is not installed. It needs X11, not Wayland")?;
        if r.status.success() { Ok(String::from_utf8_lossy(&r.stdout).trim().to_owned()) } else { Err("the system refused it".into()) }
    }

    pub fn describe(id: i64) -> Window {
        let ask = |what: &str| xdotool(&[what, &id.to_string()]).unwrap_or_default();
        let pid = ask("getwindowpid").parse().unwrap_or(0);
        Window { id, pid, title: ask("getwindowname"), program: if pid == 0 { String::new() } else { program_of(pid) } }
    }

    pub fn windows() -> Result<Vec<Window>, String> {
        xdotool(&["version"])?;
        let all = xdotool(&["search", "--onlyvisible", "--name", "."]).unwrap_or_default(); // none is an error for it
        Ok(all.lines().filter_map(|l| l.parse().ok()).map(describe).filter(|w| !w.title.is_empty()).collect())
    }

    pub fn front() -> Option<Window> {
        xdotool(&["getactivewindow"]).ok()?.parse().ok().map(describe)
    }

    pub fn to_front(id: i64) {
        let _ = xdotool(&["windowactivate", &id.to_string()]);
    }

    pub fn no_page_of_ours(_: &Window) -> Result<(), String> {
        Ok(()) // xdotool can't look inside
    }

    pub fn letters(text: &str) -> Result<(), String> {
        xdotool(&["type", "--delay", "10", "--", text]).map(|_| ())
    }

    pub fn press(keys: &(Vec<u16>, String)) -> Result<(), String> {
        xdotool(&["key", &keys.1]).map(|_| ())
    }

    pub fn work_in(_: &Window, _: Vec<Do>, _: &Cancel) -> Result<Worked, String> {
        super::controls_here()?;
        Ok(Worked { done: 0, trouble: None, note: None, controls: Err(String::new()) })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn w(title: &str, program: &str) -> Window {
        Window { id: 1, pid: 1, title: title.into(), program: program.into() }
    }

    #[test]
    fn exactly_one_window_and_never_a_dangerous_one() {
        let open = || vec![w("notes.txt - Notepad", "Notepad.exe"), w("Bank - Chrome", "chrome.exe"), w("Mail - Chrome", "chrome.exe"), w("Admin", "WindowsTerminal.exe"), w("Laxmana", "x.exe"), w("Secret", "")];
        assert_eq!(choose("notepad", open()).unwrap().title, "notes.txt - Notepad");
        assert_eq!(choose("Mail - chrome", open()).unwrap().title, "Mail - Chrome");
        assert!(choose("chrome", open()).unwrap_err().starts_with("2 windows fit"));
        for (said, why) in [("Admin", "off limits"), ("laxmana", "off limits"), ("Secret", "off limits"), ("no", "at least 3"), ("Paint", "no open window")] {
            assert!(choose(said, open()).unwrap_err().contains(why), "{said}");
        }
        for p in ["cmd.exe", "pwsh.exe", "Code.exe", "KeePassXC.exe", "gnome-terminal-server", "python3.12", "Claude.exe", "Laxmana.exe", "consent.exe"] {
            assert!(off_limits(&w("x", p)), "{p}");
        }
        assert!(!off_limits(&w("x", "excel.exe")) && !off_limits(&w("About Laxmana", "excel.exe")) && off_limits(&w("Laxmana: Main", "chrome.exe")));
    }

    #[test]
    fn steps_as_lines_or_as_a_list() {
        let a = steps("click | Button | Save\nset_text | Edit | City | Hyderabad | 5\nturn on | CheckBox | Wi-Fi | id=wifi").unwrap();
        assert_eq!(in_words(&a), "1. Click Button \"Save\"\n2. Replace the text in Edit \"City\" with \"Hyderabad | 5\"\n3. Turn on CheckBox \"Wi-Fi\" (id \"wifi\")");
        let b = steps(r#"[{"do": "click", "type": "Button", "name": "Save"}, {"do": "set_text", "type": "Edit", "name": "City", "text": "Hyderabad | 5"}, {"action": "turn_on", "type": "CheckBox", "name": "Wi-Fi", "id": "wifi"}]"#).unwrap();
        assert_eq!(a, b);
        for (bad, why) in [("", "1 to 10"), ("press | Button | Save", "line 1"), ("click | Button", "missing"), ("click | CheckBox | Wi-Fi", "turn_on"), ("click | Button | Save | now", "only set_text"), (&"show | Text | a\n".repeat(11), "1 to 10")] {
            assert!(steps(bad).unwrap_err().contains(why), "{bad}");
        }
    }

    #[test]
    fn typing_stays_in_the_window_that_was_agreed() {
        let (editor, tab) = (w("a.txt - Notepad", "Notepad.exe"), w("Mail - Chrome", "chrome.exe"));
        assert!(still(&editor, &editor) && still(&w("*a.txt - Notepad", "Notepad.exe"), &editor), "a star in the title is no other window");
        assert!(still(&tab, &tab) && !still(&w("Bank - Chrome", "chrome.exe"), &tab) && !still(&w("Laxmana", "Notepad.exe"), &editor));
        for p in ["msedge.exe", "firefox", "Google Chrome", "brave-browser"] {
            assert!(!still(&w("b", p), &w("a", p)), "{p}");
        }
        assert_eq!(also_presses("a"), "");
        assert_eq!(also_presses("a\tb\nc\n"), "Enter (2 times) and Tab. In a chat or a form, Enter can send what is there.");
        assert_eq!(as_listed("Save |\r\n  all"), "Save / all");
        assert_eq!(as_listed(&as_listed(&"x".repeat(300))), as_listed(&"x".repeat(300)).chars().take(200).collect::<String>() + "...");
    }

    #[test]
    fn keys_and_pieces() {
        assert_eq!(keys("Ctrl + S").unwrap(), (vec![0x11, 0x53], "ctrl+s".into()));
        assert_eq!(keys("alt+f4").unwrap(), (vec![0x12, 0x73], "alt+F4".into()));
        assert_eq!(keys("enter").unwrap(), (vec![0x0D], "Return".into()));
        for bad in ["", "win+r", "ctrl+ctrl+s", "ctrl", "f13", "hello", "ctrl+é"] {
            assert!(keys(bad).is_err(), "{bad}");
        }
        assert_eq!(pieces("ab\n\ncd\té"), ["ab", "\n", "\n", "cd", "\t", "é"]);
        assert_eq!(pieces(&"x".repeat(45)).iter().map(String::len).collect::<Vec<_>>(), [20, 20, 5]);
    }

    /// A small window of its own, in the top left corner, that never takes the keyboard.
    #[cfg(windows)]
    mod real {
        use std::sync::mpsc::channel;

        use windows::Win32::UI::WindowsAndMessaging::*;
        use windows::core::{HSTRING, PCWSTR, w};

        use super::super::*;
        use crate::tools::Cancel;

        fn window(title: &'static str) -> i64 {
            made(title, false)
        }

        fn made(title: &'static str, takes_keys: bool) -> i64 {
            let (say, hear) = channel();
            std::thread::spawn(move || unsafe {
                let make = |class: PCWSTR, text: &str, style: WINDOW_STYLE, ex, y, parent| CreateWindowExW(ex, class, &HSTRING::from(text), style, 10, y, 260, if y == 0 { 220 } else { 28 }, parent, None, None, None).unwrap();
                let top = make(w!("#32770"), title, WS_POPUP | WS_CAPTION | WS_VISIBLE, if takes_keys { WS_EX_TOOLWINDOW } else { WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW }, 0, None);
                let child = WS_CHILD | WS_VISIBLE;
                make(w!("BUTTON"), "Wi-Fi", child | WINDOW_STYLE(BS_AUTOCHECKBOX as u32), WINDOW_EX_STYLE(0), 10, Some(top));
                make(w!("STATIC"), "City", child, WINDOW_EX_STYLE(0), 45, Some(top));
                let field = make(w!("EDIT"), "Delhi", child | WS_BORDER, WINDOW_EX_STYLE(0), 80, Some(top));
                if takes_keys {
                    let _ = SetForegroundWindow(top);
                    let _ = windows::Win32::UI::Input::KeyboardAndMouse::SetFocus(Some(field));
                }
                make(w!("STATIC"), "Secret", child, WINDOW_EX_STYLE(0), 180, Some(top));
                make(w!("EDIT"), "hunter2", child | WS_BORDER | WINDOW_STYLE(ES_PASSWORD as u32), WINDOW_EX_STYLE(0), 115, Some(top));
                say.send(top.0 as isize as i64).unwrap();
                let mut m = MSG::default();
                while GetMessageW(&mut m, None, 0, 0).as_bool() {
                    let _ = TranslateMessage(&m);
                    DispatchMessageW(&m);
                }
            });
            hear.recv().unwrap()
        }

        #[test]
        fn reads_and_uses_a_real_window() {
            let id = window("Test of Rekha 42");
            let me = choose("rekha 42", system::windows().unwrap()).unwrap();
            assert_eq!((me.id, me.pid), (id, std::process::id()));
            let r = system::work_in(&me, vec![], &Cancel::default()).unwrap();
            let text = r.controls.unwrap();
            assert!(text.contains("CheckBox | Wi-Fi") && text.contains("[off]") && text.contains("= \"Delhi\"") && text.contains("password box") && !text.contains("hunter2"), "{text}");
            let r = system::work_in(&me, steps("turn_on | CheckBox | Wi-Fi\nset_text | Edit | City | Hyderabad").unwrap(), &Cancel::default()).unwrap();
            let after = r.controls.unwrap();
            assert!(r.done == 2 && r.trouble.is_none() && after.contains("[on]") && after.contains("= \"Hyderabad\""), "{:?} {after}", r.trouble);
            let r = system::work_in(&me, steps("set_text | Edit | Secret | x").unwrap(), &Cancel::default()).unwrap();
            assert!(r.done == 0 && r.trouble.unwrap().contains("password box"));
            system::no_page_of_ours(&me).unwrap();
            let r = system::work_in(&me, steps("click | Button | Nothing").unwrap(), &Cancel::default()).unwrap();
            assert!(r.done == 0 && r.trouble.unwrap().contains("there is no Button"));
            let stopped = Cancel::default();
            stopped.set();
            assert_eq!(system::work_in(&me, steps("turn_off | CheckBox | Wi-Fi").unwrap(), &stopped).unwrap().done, 0);
        }

        #[test]
        #[ignore = "takes the keyboard for a moment"]
        fn real_typing() {
            use std::sync::Arc;
            let me = system::describe(made("Test of Kadambari 44", true));
            std::thread::sleep(Duration::from_millis(500));
            let dir = tempfile::tempdir().unwrap();
            let world = Arc::new(crate::tools::World::new(crate::config::Settings::load(dir.path()).unwrap(), Arc::new(crate::store::Store::open(&dir.path().join("a.db")).unwrap())));
            let job = Job { session: "a".into(), args: Default::default(), world, cancel: Cancel::default() };
            let exact = |more: &str| json!({"id": me.id, "pid": me.pid, "title": me.title, "more": more});
            let text = || system::work_in(&me, vec![], &Cancel::default()).unwrap().controls.unwrap();
            press_key(&job, &exact("home")).map(|_| ()).unwrap();
            type_text(&job, &exact("New తెలుగు ")).map(|_| ()).unwrap();
            std::thread::sleep(Duration::from_millis(300));
            assert!(text().contains("New తెలుగు Delhi"), "{}", text());
            press_key(&job, &exact("shift+end")).map(|_| ()).unwrap();
            press_key(&job, &exact("delete")).map(|_| ()).unwrap();
            std::thread::sleep(Duration::from_millis(300));
            assert!(!text().contains("Delhi"), "{}", text());
            made("Test of another window", true);
            std::thread::sleep(Duration::from_millis(500));
            let stopped = Job { session: "a".into(), args: Default::default(), world: job.world.clone(), cancel: Cancel::default() };
            stopped.cancel.set();
            assert!(type_text(&stopped, &exact("x")).is_err());
        }

        #[test]
        fn a_window_that_changed_is_left_alone() {
            let id = window("Test of Setu 43");
            let me = system::describe(id);
            let exact = |title: &str| json!({"id": id, "pid": me.pid, "title": title});
            assert!(again(&exact("Test of Setu 43")).is_ok());
            assert!(again(&exact("Something else")).is_err());
            let own = system::describe(window("Laxmana test"));
            assert!(off_limits(&own));
            assert!(system::work_in(&own, vec![], &Cancel::default()).unwrap().controls.unwrap_err().contains("off limits"));
        }
    }
}
