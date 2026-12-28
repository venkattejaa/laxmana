//! Programs: open one by its name, close one. The app is found before the user is asked, so the card names the real one.

use std::collections::BTreeMap;
use std::sync::Mutex;
use std::time::{Duration, Instant};

use serde_json::{Value, json};

use super::{Job, Kind, Outcome, Plan, Planned, Step, Tool, did, nearest, needs};

pub fn tools() -> Vec<Tool> {
    vec![
        Tool { name: "open_app", kind: Kind::Apps, about: "Open an app that is installed on this computer.", params: vec![needs("name", "the name of the app, like Notepad", 100)],
               asks: true, changes: false, outside: false, note: "", plan: Step::Here(plan_open), run: Step::Here(open) },
        Tool { name: "close_app", kind: Kind::Apps, about: "Close a program. It may ask the user to save first.", params: vec![needs("name", "the name of the program, like Notepad", 100)],
               asks: true, changes: false, outside: false, note: "The program is asked to close, not forced. Look at it: it may ask you to save something.", plan: Step::Here(plan_close), run: Step::Here(close) },
    ]
}

#[derive(Clone, Debug, PartialEq)]
pub struct App {
    pub name: String,
    /// How the system starts it. Never from the model.
    pub id: String,
}

fn installed() -> Result<Vec<App>, String> {
    static LAST: Mutex<Option<(Instant, Vec<App>)>> = Mutex::new(None);
    let mut last = LAST.lock().unwrap_or_else(|e| e.into_inner());
    if let Some((_, apps)) = last.as_ref().filter(|(at, _)| at.elapsed() < Duration::from_secs(60)) {
        return Ok(apps.clone());
    }
    let mut apps = system::installed()?;
    apps.sort_by_key(|a| a.name.to_lowercase());
    *last = Some((Instant::now(), apps.clone()));
    Ok(apps)
}

const FILLER: &[&str] = &["app", "application", "program", "windows", "microsoft", "the", "my", "a", "an", "please", "for", "desktop"];

fn plain(name: &str) -> String {
    let words: Vec<String> = name.to_lowercase().trim_end_matches(".exe").split(|c: char| c.is_whitespace() || "_-\"'.,!".contains(c)).filter(|w| !w.is_empty() && !FILLER.contains(w)).map(str::to_owned).collect();
    if words.is_empty() { name.trim().to_lowercase() } else { words.join(" ") }
}

/// The one app that is meant, or a sentence that helps.
fn choose<'a>(wanted: &str, apps: &'a [App]) -> Result<&'a App, String> {
    let want = plain(wanted);
    let tests: [&dyn Fn(&str) -> bool; 4] = [&|n| n == want, &|n| n.starts_with(&format!("{want} ")), &|n| format!(" {n} ").contains(&format!(" {want} ")), &|n| n.replace(' ', "").contains(&want.replace(' ', ""))];
    for test in tests {
        let hits: Vec<&App> = apps.iter().filter(|a| test(&plain(&a.name))).collect();
        match hits.len() {
            0 => {}
            1 => return Ok(hits[0]),
            _ => {
                // "Uninstall X" and "X Help" stand next to X in many Start menus.
                let real: Vec<&&App> = hits.iter().filter(|a| !["uninstall", "help", "readme", "website", "documentation"].iter().any(|w| a.name.to_lowercase().contains(w))).collect();
                if let [one] = real[..] {
                    return Ok(one);
                }
                if hits.iter().all(|a| a.name == hits[0].name) {
                    return Ok(hits[0]);
                }
                return Err(format!("several apps fit: {}. Which one?", hits.iter().take(6).map(|a| a.name.as_str()).collect::<Vec<_>>().join(", ")));
            }
        }
    }
    let near = nearest(&want, apps.iter().map(|a| a.name.as_str()), 5);
    Err(if near.is_empty() { format!("{wanted} is not installed on this computer") } else { format!("{wanted} is not installed on this computer. Installed and close to it: {}", near.join(", ")) })
}

fn plan_open(job: &Job, _: &Value) -> Planned {
    let apps = installed()?;
    let app = choose(job.arg("name"), &apps)?;
    Ok(Plan::new(json!({"name": app.name, "id": app.id})).show("name", app.name.clone()))
}

fn open(_: &Job, exact: &Value) -> Outcome {
    let (name, id) = (exact["name"].as_str().unwrap_or_default(), exact["id"].as_str().unwrap_or_default());
    system::start(id)?;
    did(json!({"name": name, "note": "it is opening; you can't see it"}), format!("Opened {name}"))
}

/// A web address that was checked before.
pub fn open_link(url: &str) -> Result<(), String> {
    if !(url.starts_with("https://") || url.starts_with("http://")) {
        return Err("only web addresses can be opened".into());
    }
    if std::env::var_os("LAXMANA_TEST_NO_OPEN").is_some() {
        return Ok(());
    }
    system::start(url)
}

// ---------------------------------------------------------------- closing

/// Closing these could stop the desktop, somebody's running work or Laxmana itself.
const NEVER_CLOSE: &[&str] = &[
    "python", "pwsh", "powershell", "cmd", "bash", "zsh", "sh", "fish", "uv", "conhost", "windowsterminal", "explorer", "csrss", "wininit", "winlogon", "lsass", "svchost", "services", "dwm", "system",
    "registry", "smss", "init", "systemd", "launchd", "loginwindow", "windowserver", "systemuiserver", "controlcenter", "finder", "dock", "gnome-shell", "plasmashell", "kwin_x11", "kwin_wayland",
    "xorg", "xwayland", "sway", "hyprland", "dbus-daemon", "pipewire", "pulseaudio", "llama-server", "laxmana",
];

fn plan_close(job: &Job, _: &Value) -> Planned {
    let want = plain(job.arg("name"));
    let sys = sysinfo::System::new_with_specifics(sysinfo::RefreshKind::nothing().with_processes(sysinfo::ProcessRefreshKind::nothing()));
    let mut running: BTreeMap<String, Vec<u32>> = BTreeMap::new();
    for p in sys.processes().values().filter(|p| p.thread_kind().is_none()) {
        let name = p.name().to_string_lossy();
        running.entry(name.strip_suffix(".exe").unwrap_or(&name).to_owned()).or_default().push(p.pid().as_u32());
    }
    let squeezed = |s: &str| s.to_lowercase().replace([' ', '-', '_'], "");
    let hits: Vec<&String> = running.keys().filter(|n| squeezed(n) == squeezed(&want)).collect();
    let hits = if hits.is_empty() { running.keys().filter(|n| squeezed(n).starts_with(&squeezed(&want)) || (squeezed(n).len() > 4 && squeezed(&want).ends_with(&squeezed(n)))).collect() } else { hits };
    let name = match &hits[..] {
        [one] => *one,
        [] => return Err(format!("no program called {} is running", job.arg("name"))),
        many => return Err(format!("several programs fit: {}. Which one?", many.iter().map(|s| s.as_str()).collect::<Vec<_>>().join(", "))),
    };
    if NEVER_CLOSE.iter().any(|n| name.to_lowercase() == *n || name.to_lowercase().starts_with("python")) {
        return Err(format!("{name} is needed by the computer or by other work, so Laxmana does not close it"));
    }
    Ok(Plan::new(json!({"name": name, "ids": running[name]})).show("name", name.clone()))
}

fn close(_: &Job, exact: &Value) -> Outcome {
    let name = exact["name"].as_str().unwrap_or_default();
    let ids: Vec<u32> = serde_json::from_value(exact["ids"].clone()).map_err(|e| e.to_string())?;
    let running = |ids: &[u32]| {
        let sys = sysinfo::System::new_with_specifics(sysinfo::RefreshKind::nothing().with_processes(sysinfo::ProcessRefreshKind::nothing()));
        // By name too, because a number can belong to another program by now.
        ids.iter().filter(|id| sys.process(sysinfo::Pid::from_u32(**id)).is_some_and(|p| p.name().to_string_lossy().trim_end_matches(".exe") == name)).count()
    };
    if running(&ids) == 0 {
        return Err(format!("{name} is not running any more"));
    }
    system::ask_to_close(&ids)?;
    for _ in 0..20 {
        std::thread::sleep(Duration::from_millis(250));
        if running(&ids) == 0 {
            return did(json!({"note": "it is closed"}), format!("Closed {name}"));
        }
    }
    Err(format!("{name} was asked to close and is still open. It may be asking the user to save something"))
}

// ---------------------------------------------------------------- each system

#[cfg(windows)]
mod system {
    use windows::Win32::Foundation::HWND;
    use windows::Win32::System::Com::{COINIT_APARTMENTTHREADED, CoInitializeEx, CoTaskMemFree, CoUninitialize};
    use windows::Win32::UI::Shell::{BHID_EnumItems, FOLDERID_AppsFolder, IEnumShellItems, IShellItem, KF_FLAG_DEFAULT, SHGetKnownFolderItem, SIGDN, SIGDN_NORMALDISPLAY, SIGDN_PARENTRELATIVEPARSING, ShellExecuteW};
    use windows::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;
    use windows::core::{HSTRING, PCWSTR, Result, w};

    use super::App;

    /// COM wants its own thread.
    fn with_com<T: Send + 'static>(f: impl FnOnce() -> T + Send + 'static) -> std::result::Result<T, String> {
        std::thread::spawn(move || unsafe {
            let ok = CoInitializeEx(None, COINIT_APARTMENTTHREADED).is_ok();
            let out = f();
            if ok {
                CoUninitialize();
            }
            out
        }).join().map_err(|_| "Windows did not answer".to_owned())
    }

    /// What the Start menu knows: ordinary programs and those from the Store.
    pub fn installed() -> std::result::Result<Vec<App>, String> {
        with_com(|| unsafe { list() })?.map_err(|e| format!("Windows did not say which apps there are ({})", e.message()))
    }

    unsafe fn list() -> Result<Vec<App>> {
        let folder: IShellItem = SHGetKnownFolderItem(&FOLDERID_AppsFolder, KF_FLAG_DEFAULT, None)?;
        let items: IEnumShellItems = folder.BindToHandler(None, &BHID_EnumItems)?;
        let mut apps = vec![];
        loop {
            let mut one = [None];
            let mut n = 0;
            if items.Next(&mut one, Some(&mut n)).is_err() || n == 0 {
                return Ok(apps);
            }
            let Some(item) = one[0].take() else { return Ok(apps) };
            if let (Ok(name), Ok(id)) = (text(&item, SIGDN_NORMALDISPLAY), text(&item, SIGDN_PARENTRELATIVEPARSING)) {
                apps.push(App { name, id: format!(r"shell:AppsFolder\{id}") });
            }
        }
    }

    unsafe fn text(item: &IShellItem, what: SIGDN) -> Result<String> {
        let p = item.GetDisplayName(what)?;
        let s = String::from_utf16_lossy(p.as_wide());
        CoTaskMemFree(Some(p.0 as *const _));
        Ok(s)
    }

    pub fn start(what: &str) -> std::result::Result<(), String> {
        let what = HSTRING::from(what);
        let code = with_com(move || unsafe { ShellExecuteW(Some(HWND::default()), w!("open"), &what, PCWSTR::null(), PCWSTR::null(), SW_SHOWNORMAL).0 as usize })?;
        if code > 32 { Ok(()) } else { Err(format!("Windows could not open it (code {code})")) }
    }

    pub fn ask_to_close(ids: &[u32]) -> std::result::Result<(), String> {
        use std::os::windows::process::CommandExt;
        let mut c = std::process::Command::new("taskkill"); // without /F it only asks
        for id in ids {
            c.arg("/PID").arg(id.to_string());
        }
        c.creation_flags(0x0800_0000).output().map(|_| ()).map_err(|e| e.to_string())
    }
}

#[cfg(target_os = "macos")]
mod system {
    use super::App;

    pub fn installed() -> Result<Vec<App>, String> {
        let home = crate::config::home().join("Applications");
        let mut apps = vec![];
        for dir in ["/Applications".into(), "/Applications/Utilities".into(), "/System/Applications".into(), "/System/Applications/Utilities".into(), home] {
            for e in std::fs::read_dir::<std::path::PathBuf>(dir).into_iter().flatten().flatten() {
                if let Some(name) = e.file_name().to_string_lossy().strip_suffix(".app") {
                    apps.push(App { name: name.to_owned(), id: e.path().display().to_string() });
                }
            }
        }
        Ok(apps)
    }

    pub fn start(what: &str) -> Result<(), String> {
        let r = std::process::Command::new("/usr/bin/open").arg("--").arg(what).output().map_err(|e| e.to_string())?;
        if r.status.success() { Ok(()) } else { Err(format!("macOS could not open it: {}", String::from_utf8_lossy(&r.stderr).trim())) }
    }

    pub fn ask_to_close(ids: &[u32]) -> Result<(), String> {
        std::process::Command::new("/bin/kill").args(ids.iter().map(u32::to_string)).output().map(|_| ()).map_err(|e| e.to_string())
    }
}

#[cfg(not(any(windows, target_os = "macos")))]
mod system {
    use super::App;

    pub fn installed() -> Result<Vec<App>, String> {
        let dirs = std::env::var("XDG_DATA_DIRS").unwrap_or_else(|_| "/usr/local/share:/usr/share:/var/lib/flatpak/exports/share:/var/lib/snapd/desktop".into());
        let own = crate::config::home().join(".local/share");
        let mut apps: Vec<App> = vec![];
        for dir in std::iter::once(own).chain(dirs.split(':').map(Into::into)) {
            for e in std::fs::read_dir(dir.join("applications")).into_iter().flatten().flatten() {
                let Ok(text) = std::fs::read_to_string(e.path()) else { continue };
                let entry = text.split("[Desktop Entry]").nth(1).and_then(|t| t.split("\n[").next()).unwrap_or("");
                let get = |k: &str| entry.lines().find_map(|l| l.strip_prefix(k)?.strip_prefix('='));
                let id = e.file_name().to_string_lossy().into_owned();
                if let Some(name) = get("Name").filter(|_| get("NoDisplay") != Some("true") && get("Type") == Some("Application") && id.ends_with(".desktop") && !apps.iter().any(|a| a.id == id)) {
                    apps.push(App { name: name.to_owned(), id });
                }
            }
        }
        Ok(apps)
    }

    pub fn start(what: &str) -> Result<(), String> {
        use std::process::{Command, Stdio};
        let program = if what.ends_with(".desktop") { "gtk-launch" } else { "xdg-open" };
        let mut child = Command::new(program).arg(what).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).spawn().map_err(|_| format!("{program} is not installed on this computer"))?;
        for _ in 0..20 {
            std::thread::sleep(std::time::Duration::from_millis(100));
            if let Ok(Some(code)) = child.try_wait() {
                return if code.success() { Ok(()) } else { Err(format!("{program} could not open it")) };
            }
        }
        std::thread::spawn(move || child.wait()); // it became the app
        Ok(())
    }

    pub fn ask_to_close(ids: &[u32]) -> Result<(), String> {
        std::process::Command::new("kill").args(ids.iter().map(u32::to_string)).output().map(|_| ()).map_err(|e| e.to_string())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn apps() -> Vec<App> {
        ["Notepad", "Paint", "Google Chrome", "Uninstall VLC", "VLC media player", "Visual Studio Code", "Visual Studio 2022", "Word", "Windows Security", "Python 3.12"].iter().map(|n| App { name: n.to_string(), id: n.to_string() }).collect()
    }

    #[test]
    fn the_app_that_is_meant() {
        let apps = apps();
        for (said, meant) in [("Notepad", "Notepad"), ("notepad app", "Notepad"), ("windows notepad", "Notepad"), ("the Notepad application", "Notepad"), ("notepad.exe", "Notepad"), ("chrome", "Google Chrome"),
                              ("vlc", "VLC media player"), ("Microsoft Word", "Word"), ("visual studio code", "Visual Studio Code"), ("windows security", "Windows Security"), ("VisualStudioCode", "Visual Studio Code")] {
            assert_eq!(choose(said, &apps).unwrap().name, meant, "{said}");
        }
        assert_eq!(choose("Notepad++", &apps).unwrap_err(), "Notepad++ is not installed on this computer. Installed and close to it: Notepad");
        assert!(choose("visual studio", &apps).unwrap_err().contains("several apps fit: Visual Studio Code, Visual Studio 2022"));
        assert_eq!(choose("Blender", &apps).unwrap_err(), "Blender is not installed on this computer");
    }

    #[cfg(windows)]
    #[test]
    fn windows_says_which_apps_there_are() {
        let apps = installed().unwrap();
        assert!(apps.len() > 5, "{}", apps.len());
        assert!(apps.iter().all(|a| a.id.starts_with(r"shell:AppsFolder\") && !a.name.is_empty()));
    }
}
