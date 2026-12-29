//! Volume, brightness, what is playing, the clipboard and a look at the screen.

use std::path::{Path, PathBuf};
use std::sync::{Arc, LazyLock};

use futures_util::FutureExt;
use regex::Regex;
use serde_json::{Value, json};

use super::commands::program;
use super::{Done, Job, Kind, Outcome, Plan, Planned, Step, Tool, as_given, did, needs};
use crate::gate::start;
use crate::services;

/// The longest side of a picture for the model. More costs time and shows it nothing new.
const SIDE: u32 = 1600;

pub fn tools() -> Vec<Tool> {
    let t = |name, about, params, changes, plan, run| Tool { name, kind: Kind::Computer, about, params, asks: true, changes, outside: false, note: "", plan, run };
    vec![
        t("set_level", "Set the volume or the brightness of the screen.", vec![needs("what", "volume or brightness", 20), needs("to", "0 to 100, up, down, mute or unmute", 20)], true,
          Step::Here(plan_level), Step::Waits(|j, e| set_level(j, e).boxed())),
        t("media_control", "Control the music or video that is playing now.", vec![needs("action", "play, pause, next, previous or stop", 20)], false, Step::Here(plan_media), Step::Waits(|j, e| media(j, e).boxed())),
        Tool { outside: true, ..t("read_clipboard", "Read the text that the user copied.", vec![], false, Step::Here(plan_read), Step::Waits(|j, e| read_clipboard(j, e).boxed())) },
        Tool { note: "Replaces what is on the clipboard now.", ..t("copy_to_clipboard", "Put a text on the clipboard, so that the user can paste it.", vec![needs("text", "the text", 20_000)], true, Step::Here(as_given), Step::Waits(|j, e| copy(j, e).boxed())) },
        Tool { kind: Kind::Reminders, ..t("notify", "Show a notification on the screen now. For later, use set_reminder.", vec![needs("title", "a few words", 100), needs("message", "the text", 500)], false, Step::Here(as_given),
          Step::Waits(|_, e| async move { notify(e["title"].as_str().unwrap_or_default(), e["message"].as_str().unwrap_or_default()).await?; did(json!({}), "Showed a notification") }.boxed())) },
        Tool { outside: true, ..t("look_at_screen", "Take a screenshot and look at it.", vec![], true, Step::Here(plan_look), Step::Waits(|j, e| look(j, e).boxed())) },
    ]
}

/// A message of the system, also when Laxmana's window is closed.
#[cfg(windows)]
pub async fn notify(title: &str, message: &str) -> Result<(), String> {
    if std::env::var_os("LAXMANA_TEST_NO_OPEN").is_some() {
        return Ok(());
    }
    use windows::Data::Xml::Dom::XmlDocument;
    use windows::UI::Notifications::{ToastNotification, ToastNotificationManager};
    use windows::core::HSTRING;
    let safe = |t: &str| t.chars().filter(|c| !c.is_control() || *c == '\n').collect::<String>().replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;").replace('"', "&quot;");
    let xml = format!("<toast><visual><binding template=\"ToastGeneric\"><text>{}</text><text>{}</text></binding></visual></toast>", safe(title), safe(message));
    let show = || -> windows::core::Result<()> {
        let doc = XmlDocument::new()?;
        doc.LoadXml(&HSTRING::from(xml))?;
        // Windows shows them only for programs that it knows. This one is on every Windows.
        let app = HSTRING::from(r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe");
        ToastNotificationManager::CreateToastNotifierWithId(&app)?.Show(&ToastNotification::CreateToastNotification(&doc)?)
    };
    show().map_err(|e| format!("Windows did not show it ({})", e.message()))
}

#[cfg(not(windows))]
pub async fn notify(title: &str, message: &str) -> Result<(), String> {
    if std::env::var_os("LAXMANA_TEST_NO_OPEN").is_some() {
        return Ok(());
    }
    if cfg!(target_os = "macos") {
        // The word "show" ends osascript's own options, so a title like -e can't become AppleScript.
        must(&["osascript", "-e", "on run argv", "-e", "display notification (item 3 of argv) with title (item 2 of argv)", "-e", "end run", "show", title, message], 15).await
    } else {
        must(&["notify-send", "--", title, message], 15).await
    }.map(|_| ())
}

/// A program that has to work. Its output is the result.
async fn must(argv: &[&str], seconds: u64) -> Result<String, String> {
    let argv: Vec<String> = argv.iter().map(|s| (*s).to_owned()).collect();
    match program(&argv, seconds).await? {
        (Some(0), out, _) => Ok(out),
        (Some(n), out, err) => Err(format!("{} ended with code {n}. {}", argv[0], start(if err.is_empty() { &out } else { &err }, 300))),
        (None, ..) => Err(format!("{} did not end in {seconds} seconds", argv[0])),
    }
}

// ---------------------------------------------------------------- volume and brightness

#[derive(Clone, Copy, Debug, PartialEq)]
enum To {
    Set(i64),
    By(i64),
    Mute(bool),
}

fn level(text: &str) -> Option<To> {
    static NUMBER: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\d{1,3}").expect("a fixed pattern"));
    let text = text.trim().to_lowercase();
    let number = NUMBER.find(&text).and_then(|m| m.as_str().parse::<i64>().ok());
    let has = |words: &[&str]| words.iter().any(|w| text.split(|c: char| !c.is_alphanumeric()).any(|t| t == *w));
    if number.is_some_and(|n| n > 100) {
        return None;
    }
    // "10% louder" is a step, "down to 10" is not.
    let step = if text.contains(" to ") || text.starts_with("to ") { 10 } else { number.unwrap_or(10) };
    Some(match number {
        _ if has(&["unmute", "on"]) => To::Mute(false),
        _ if has(&["mute", "off", "silent", "silence"]) => To::Mute(true),
        Some(n) if text.contains(" to ") || text.starts_with("to ") => To::Set(n),
        _ if text.starts_with('+') || has(&["up", "louder", "higher", "increase", "raise", "more", "brighter"]) => To::By(step),
        _ if text.starts_with('-') || has(&["down", "quieter", "lower", "decrease", "reduce", "less", "dimmer", "darker"]) => To::By(-step),
        _ if has(&["max", "maximum", "full", "highest"]) => To::Set(100),
        _ if has(&["min", "minimum", "lowest"]) => To::Set(0),
        Some(n) => To::Set(n),
        None => return None,
    })
}

fn plan_level(job: &Job, _: &Value) -> Planned {
    let bright = job.arg("what").to_lowercase().contains("bright");
    let to = level(job.arg("to")).ok_or("to must be 0 to 100, up, down, mute or unmute")?;
    let words = match to {
        To::Mute(_) if bright => return Err("the brightness can be 0 to 100, up or down".into()),
        To::Mute(true) => "off".to_owned(),
        To::Mute(false) => "on again".to_owned(),
        To::Set(n) => format!("{n}%"),
        To::By(n) if n < 0 => format!("{}% less", -n),
        To::By(n) => format!("{n}% more"),
    };
    let (kind, n) = match to { To::Set(n) => ("set", n), To::By(n) => ("by", n), To::Mute(m) => ("mute", i64::from(m)) };
    Ok(Plan::new(json!({"bright": bright, "kind": kind, "n": n})).show(if bright { "brightness" } else { "volume" }, words))
}

async fn set_level(_: Arc<Job>, exact: Value) -> Outcome {
    let n = exact["n"].as_i64().unwrap_or(0);
    let to = match exact["kind"].as_str() { Some("set") => To::Set(n), Some("by") => To::By(n), _ => To::Mute(n == 1) };
    if exact["bright"] == true {
        let now = brightness(to).await?;
        return did(json!({"brightness": now}), format!("Set the brightness to {now}%"));
    }
    let (now, muted) = volume(to).await?;
    did(json!({"volume": now, "muted": muted}), if muted { "Turned the sound off".into() } else { format!("Set the volume to {now}%") })
}

#[cfg(windows)]
async fn volume(to: To) -> Result<(i64, bool), String> {
    tokio::task::spawn_blocking(move || windows_only::volume(to)).await.map_err(|e| e.to_string())?
}

#[cfg(target_os = "macos")]
async fn volume(to: To) -> Result<(i64, bool), String> {
    let now = "(output volume of (get volume settings))";
    let change = match to {
        To::Mute(m) => format!("{} output muted", if m { "with" } else { "without" }),
        To::Set(n) => format!("output volume {n}"),
        To::By(n) => format!("output volume ({now} + ({n}))"),
    };
    let out = must(&["osascript", "-e", &format!("set volume {change}"), "-e", "set s to get volume settings", "-e", "return \"\" & output volume of s & \" \" & output muted of s"], 20).await?;
    Ok((out.split(' ').next().and_then(|n| n.parse().ok()).unwrap_or(0), out.contains("true")))
}

#[cfg(all(unix, not(target_os = "macos")))]
async fn volume(to: To) -> Result<(i64, bool), String> {
    const SINK: &str = "@DEFAULT_AUDIO_SINK@";
    match to {
        To::Mute(m) => must(&["wpctl", "set-mute", SINK, if m { "1" } else { "0" }], 10).await?,
        To::Set(n) => must(&["wpctl", "set-volume", "-l", "1.0", SINK, &format!("{n}%")], 10).await?,
        To::By(n) => must(&["wpctl", "set-volume", "-l", "1.0", SINK, &format!("{}%{}", n.abs(), if n < 0 { "-" } else { "+" })], 10).await?,
    };
    let out = must(&["wpctl", "get-volume", SINK], 10).await?; // "Volume: 0.45 [MUTED]"
    let now = out.split(' ').nth(1).and_then(|n| n.parse::<f64>().ok()).unwrap_or(0.0);
    Ok(((now * 100.0).round() as i64, out.contains("MUTED")))
}

#[cfg(windows)]
async fn brightness(to: To) -> Result<i64, String> {
    let new = match to { To::By(n) => format!("$now + ({n})"), To::Set(n) => n.to_string(), To::Mute(_) => return Err("the brightness can't be muted".into()) };
    // Only the screen of a laptop has this. A monitor on a cable has buttons for it.
    let script = format!("$ErrorActionPreference='Stop'; $now = (Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | Select-Object -First 1).CurrentBrightness; \
        $new = [Math]::Max(0, [Math]::Min(100, {new})); Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | Select-Object -First 1 | \
        Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{{Timeout=[uint32]1; Brightness=[byte]$new}} | Out-Null; $new");
    let out = must(&["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", &script], 30).await.map_err(|_| "Windows can't change the brightness of this screen. A monitor on a cable has its own buttons")?;
    out.trim().parse().map_err(|_| "Windows did not say whether that worked".into())
}

#[cfg(target_os = "macos")]
async fn brightness(_: To) -> Result<i64, String> {
    Err("macOS does not let programs change the brightness. The keys with the sun do it".into())
}

#[cfg(all(unix, not(target_os = "macos")))]
async fn brightness(to: To) -> Result<i64, String> {
    let new = match to { To::By(n) => format!("{}%{}", n.abs(), if n < 0 { "-" } else { "+" }), To::Set(n) => format!("{n}%"), To::Mute(_) => return Err("the brightness can't be muted".into()) };
    let out = must(&["brightnessctl", "-m", "set", &new], 10).await?; // device,class,current,percent,max
    out.split(',').nth(3).and_then(|p| p.trim_end_matches('%').parse().ok()).ok_or("the brightness is not known".into())
}

// ---------------------------------------------------------------- what is playing

/// The name, and what it does in words.
fn action(text: &str) -> Option<(&'static str, &'static str)> {
    let text = text.trim().to_lowercase();
    Some(match text.split(|c: char| !c.is_alphanumeric()).find(|w| !w.is_empty())? {
        "play" | "pause" | "resume" | "continue" | "toggle" | "unpause" => ("play-pause", "Play or pause"),
        "next" | "skip" | "forward" => ("next", "Next"),
        "previous" | "prev" | "back" | "last" => ("previous", "Previous"),
        "stop" | "end" => ("stop", "Stop"),
        _ => return None,
    })
}

fn plan_media(job: &Job, _: &Value) -> Planned {
    let (name, words) = action(job.arg("action")).ok_or("action must be play, pause, next, previous or stop")?;
    Ok(Plan::new(json!(name)).show("press the media key", words))
}

async fn media(_: Arc<Job>, exact: Value) -> Outcome {
    let name = exact.as_str().unwrap_or_default().to_owned();
    #[cfg(windows)]
    windows_only::press(match name.as_str() { "next" => 0xb0, "previous" => 0xb1, "stop" => 0xb2, _ => 0xb3 })?;
    #[cfg(all(unix, not(target_os = "macos")))]
    must(&["playerctl", &name], 10).await?;
    #[cfg(target_os = "macos")]
    return Err(format!("macOS does not let programs press {name}. The media keys do it"));
    #[cfg(not(target_os = "macos"))]
    did(json!({"note": "The key was pressed. Whether something plays now is not known."}), format!("Pressed the media key: {name}"))
}

// ---------------------------------------------------------------- the clipboard

/// The installed ones, best first. Wayland's programs are often installed but fail in an X11 session.
#[cfg(all(unix, not(target_os = "macos")))]
async fn first_that_works(wayland: &[&[&str]], other: &[&[&str]]) -> Result<String, String> {
    let mut problem = "no program for this is installed".to_owned();
    for argv in wayland.iter().filter(|_| std::env::var_os("WAYLAND_DISPLAY").is_some()).chain(other) {
        match must(argv, 15).await {
            Ok(out) => return Ok(out),
            Err(why) => problem = why,
        }
    }
    Err(problem)
}

async fn clipboard() -> Result<String, String> {
    #[cfg(windows)]
    return tokio::task::spawn_blocking(windows_only::clipboard).await.map_err(|e| e.to_string())?;
    #[cfg(target_os = "macos")]
    return must(&["pbpaste"], 10).await;
    #[cfg(all(unix, not(target_os = "macos")))]
    first_that_works(&[&["wl-paste", "-n"]], &[&["xclip", "-selection", "clipboard", "-o"], &["xsel", "-b", "-o"]]).await
}

fn plan_read(job: &Job, _: &Value) -> Planned {
    Ok(Plan::new(json!({})).show("read", "the text on the clipboard").note(services::who_sees(&job.world.settings(), "What is on it")))
}

async fn read_clipboard(_: Arc<Job>, _: Value) -> Outcome {
    let text = clipboard().await?;
    if text.trim().is_empty() {
        return Ok(json!({"text": "", "note": "There is no text on the clipboard."}).into());
    }
    Ok(json!({"text": start(&text, 20_000)}).into())
}

async fn copy(_: Arc<Job>, exact: Value) -> Outcome {
    let text = exact["text"].as_str().unwrap_or_default().to_owned();
    let n = text.chars().count();
    #[cfg(windows)]
    tokio::task::spawn_blocking(move || windows_only::set_clipboard(&text)).await.map_err(|e| e.to_string())??;
    #[cfg(target_os = "macos")]
    feed(&["pbcopy"], &text).await?;
    #[cfg(all(unix, not(target_os = "macos")))]
    if std::env::var_os("WAYLAND_DISPLAY").is_none() || feed(&["wl-copy"], &text).await.is_err() {
        feed(&["xclip", "-selection", "clipboard"], &text).await?;
    }
    did(json!({}), format!("Copied {n} characters to the clipboard"))
}

/// Gives the text to a program. On Linux it stays running to own the clipboard, so its output can't be waited for.
#[cfg(unix)]
async fn feed(argv: &[&str], text: &str) -> Result<(), String> {
    use std::process::Stdio;
    use tokio::io::AsyncWriteExt;
    let missing = |_| format!("{} is not installed on this computer", argv[0]);
    let mut child = tokio::process::Command::new(argv[0]).args(&argv[1..]).stdin(Stdio::piped()).stdout(Stdio::null()).stderr(Stdio::null()).spawn().map_err(missing)?;
    let mut to = child.stdin.take().ok_or("the clipboard did not take the text")?;
    to.write_all(text.as_bytes()).await.map_err(|e| e.to_string())?;
    drop(to);
    match tokio::time::timeout(std::time::Duration::from_secs(10), child.wait()).await {
        Ok(Ok(s)) if s.success() => Ok(()),
        _ => Err("the clipboard did not take the text".into()),
    }
}

// ---------------------------------------------------------------- the screen

/// A picture that tests use instead of the real screen.
fn test_screen() -> Option<PathBuf> {
    std::env::var_os("LAXMANA_TEST_SCREEN").map(PathBuf::from)
}

fn plan_look(job: &Job, _: &Value) -> Planned {
    let folder = test_screen().and_then(|p| Some(p.parent()?.join("taken"))).unwrap_or_else(|| crate::config::home().join("Pictures").join("Laxmana"));
    let to = folder.join(chrono::Local::now().format("Screenshot %Y-%m-%d %H.%M.%S.png").to_string());
    let who = services::who_sees(&job.world.settings(), "The picture of everything on your screen");
    Ok(Plan::new(json!(to)).show("take a picture of", "the whole screen").show("saved as", to.display().to_string()).note(who))
}

async fn look(_: Arc<Job>, exact: Value) -> Outcome {
    let path = PathBuf::from(exact.as_str().unwrap_or_default());
    std::fs::create_dir_all(path.parent().unwrap_or(Path::new("."))).map_err(|e| format!("the folder for the picture could not be made: {e}"))?;
    match test_screen() {
        Some(ready) => { std::fs::copy(ready, &path).map_err(|e| e.to_string())?; }
        None => take(&path).await?,
    }
    let (p, saved) = (path.clone(), path.display().to_string());
    let picture = tokio::task::spawn_blocking(move || smaller(&p, SIDE)).await.map_err(|e| e.to_string())??;
    Ok(Done {
        result: json!({"saved_as": saved, "note": "The picture is in the next message. If you can't see it, tell the user that this model can't look at pictures."}),
        did: Some(format!("Took a screenshot: {saved}")),
        picture: Some(picture),
    })
}

#[cfg(windows)]
async fn take(path: &Path) -> Result<(), String> {
    let path = path.to_owned();
    tokio::task::spawn_blocking(move || {
        let (w, h, rgb) = windows_only::screen()?;
        std::fs::write(&path, encode(w, h, &rgb)?).map_err(|e| format!("the picture could not be saved: {e}"))
    }).await.map_err(|e| e.to_string())?
}

#[cfg(target_os = "macos")]
async fn take(path: &Path) -> Result<(), String> {
    must(&["screencapture", "-x", &path.display().to_string()], 20).await.map(|_| ()).map_err(|e| format!("{e}. Allow Laxmana in System Settings, Privacy & Security, Screen Recording"))
}

#[cfg(all(unix, not(target_os = "macos")))]
async fn take(path: &Path) -> Result<(), String> {
    let p = path.display().to_string();
    // grim is refused by GNOME and KDE, so the others are tried after it.
    first_that_works(&[&["grim", &p]], &[&["gnome-screenshot", "-f", &p], &["spectacle", "-b", "-n", "-o", &p], &["scrot", &p]]).await?;
    if path.exists() { Ok(()) } else { Err("the screenshot was not saved".into()) }
}

pub fn encode(w: u32, h: u32, rgb: &[u8]) -> Result<Vec<u8>, String> {
    let mut out = vec![];
    let mut e = png::Encoder::new(&mut out, w, h);
    e.set_color(png::ColorType::Rgb);
    e.set_compression(png::Compression::Fast);
    e.write_header().and_then(|mut w| w.write_image_data(rgb)).map_err(|e| format!("the picture could not be made: {e}"))?;
    Ok(out)
}

/// The same picture with at most this many pixels on its longest side.
fn smaller(path: &Path, side: u32) -> Result<Vec<u8>, String> {
    let bad = |e: String| format!("the picture could not be read: {e}");
    let data = std::fs::read(path).map_err(|e| bad(e.to_string()))?;
    let mut d = png::Decoder::new(std::io::Cursor::new(&data));
    d.set_transformations(png::Transformations::normalize_to_color8());
    let mut r = d.read_info().map_err(|e| bad(e.to_string()))?;
    let mut pixels = vec![0; r.output_buffer_size().ok_or_else(|| bad("too large".into()))?];
    let about = r.next_frame(&mut pixels).map_err(|e| bad(e.to_string()))?;
    let (w, h, parts) = (about.width as usize, about.height as usize, about.color_type.samples());
    let times = (w.max(h) as f64 / f64::from(side)).max(1.0);
    let (nw, nh) = (((w as f64 / times) as usize).max(1), ((h as f64 / times) as usize).max(1));
    let mut rgb = Vec::with_capacity(nw * nh * 3);
    for y in 0..nh {
        let (y0, y1) = (y * h / nh, ((y + 1) * h / nh).max(y * h / nh + 1));
        for x in 0..nw {
            let (x0, x1) = (x * w / nw, ((x + 1) * w / nw).max(x * w / nw + 1));
            let mut sum = [0u32; 3];
            for line in y0..y1 {
                for at in x0..x1 {
                    let p = line * about.line_size + at * parts;
                    for (c, s) in sum.iter_mut().enumerate() {
                        *s += u32::from(pixels[p + if parts >= 3 { c } else { 0 }]);
                    }
                }
            }
            let n = ((y1 - y0) * (x1 - x0)) as u32;
            rgb.extend(sum.map(|s| (s / n) as u8));
        }
    }
    encode(nw as u32, nh as u32, &rgb)
}

#[cfg(windows)]
mod windows_only {
    use windows::Win32::Foundation::{GlobalFree, HANDLE, HGLOBAL};
    use windows::Win32::Graphics::Gdi::{BI_RGB, BITMAPINFO, BITMAPINFOHEADER, BitBlt, CAPTUREBLT, CreateCompatibleBitmap, CreateCompatibleDC, DIB_RGB_COLORS, DeleteDC, DeleteObject, GetDC, GetDIBits, ReleaseDC, SRCCOPY, SelectObject};
    use windows::Win32::Media::Audio::Endpoints::IAudioEndpointVolume;
    use windows::Win32::Media::Audio::{IMMDeviceEnumerator, MMDeviceEnumerator, eConsole, eRender};
    use windows::Win32::System::Com::{CLSCTX_ALL, COINIT_MULTITHREADED, CoCreateInstance, CoInitializeEx, CoUninitialize};
    use windows::Win32::System::DataExchange::{CloseClipboard, EmptyClipboard, GetClipboardData, OpenClipboard, SetClipboardData};
    use windows::Win32::System::Memory::{GMEM_MOVEABLE, GlobalAlloc, GlobalLock, GlobalSize, GlobalUnlock};
    use windows::Win32::UI::HiDpi::{DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, SetThreadDpiAwarenessContext};
    use windows::Win32::UI::Input::KeyboardAndMouse::{INPUT, INPUT_0, INPUT_KEYBOARD, KEYBD_EVENT_FLAGS, KEYBDINPUT, KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, SendInput, VIRTUAL_KEY};
    use windows::Win32::UI::WindowsAndMessaging::{GetSystemMetrics, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN, SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN};

    use super::To;

    const TEXT: u32 = 13; // CF_UNICODETEXT

    pub fn volume(to: To) -> Result<(i64, bool), String> {
        // A thread of its own, because COM belongs to a thread.
        std::thread::spawn(move || unsafe {
            let ok = CoInitializeEx(None, COINIT_MULTITHREADED).is_ok();
            let r = change(to).map_err(|e| format!("Windows did not change the volume ({}). Is a speaker or a headphone connected?", e.message()));
            if ok {
                CoUninitialize();
            }
            r
        }).join().map_err(|_| "the volume could not be changed".to_owned())?
    }

    unsafe fn change(to: To) -> windows::core::Result<(i64, bool)> {
        let all: IMMDeviceEnumerator = CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL)?;
        let v: IAudioEndpointVolume = all.GetDefaultAudioEndpoint(eRender, eConsole)?.Activate(CLSCTX_ALL, None)?;
        let none = std::ptr::null();
        let set = |n: i64| v.SetMasterVolumeLevelScalar(n.clamp(0, 100) as f32 / 100.0, none);
        let now = || v.GetMasterVolumeLevelScalar().map(|l| (l * 100.0).round() as i64);
        match to {
            To::Mute(m) => v.SetMute(m, none)?,
            To::Set(n) => set(n)?,
            To::By(n) => {
                set(now()? + n)?;
                if n > 0 {
                    v.SetMute(false, none)?;
                }
            }
        }
        Ok((now()?, v.GetMute()?.as_bool()))
    }

    pub fn press(key: u16) -> Result<(), String> {
        let one = |up: KEYBD_EVENT_FLAGS| INPUT { r#type: INPUT_KEYBOARD, Anonymous: INPUT_0 { ki: KEYBDINPUT { wVk: VIRTUAL_KEY(key), dwFlags: KEYEVENTF_EXTENDEDKEY | up, ..Default::default() } } };
        let both = [one(KEYBD_EVENT_FLAGS(0)), one(KEYEVENTF_KEYUP)];
        if unsafe { SendInput(&both, size_of::<INPUT>() as i32) } == 2 { Ok(()) } else { Err("Windows refused the key".into()) }
    }

    /// Open until it is dropped. Another program may have it for a moment.
    struct Clipboard;

    impl Clipboard {
        fn open() -> Result<Clipboard, String> {
            for _ in 0..25 {
                if unsafe { OpenClipboard(None) }.is_ok() {
                    return Ok(Clipboard);
                }
                std::thread::sleep(std::time::Duration::from_millis(20));
            }
            Err("another program is using the clipboard. Try again".into())
        }
    }

    impl Drop for Clipboard {
        fn drop(&mut self) {
            let _ = unsafe { CloseClipboard() };
        }
    }

    pub fn clipboard() -> Result<String, String> {
        let _open = Clipboard::open()?;
        unsafe {
            let Ok(h) = GetClipboardData(TEXT) else { return Ok(String::new()) }; // nothing, or not a text
            let h = HGLOBAL(h.0);
            let at = GlobalLock(h).cast::<u16>();
            if at.is_null() {
                return Err("the clipboard could not be read".into());
            }
            let all = std::slice::from_raw_parts(at, GlobalSize(h) / 2);
            let text = String::from_utf16_lossy(all.split(|c| *c == 0).next().unwrap_or_default());
            let _ = GlobalUnlock(h);
            Ok(text)
        }
    }

    pub fn set_clipboard(text: &str) -> Result<(), String> {
        let units: Vec<u16> = text.replace("\r\n", "\n").replace('\n', "\r\n").encode_utf16().chain([0]).collect();
        let bad = |e: windows::core::Error| format!("the clipboard did not take the text ({})", e.message());
        let _open = Clipboard::open()?;
        unsafe {
            let h = GlobalAlloc(GMEM_MOVEABLE, units.len() * 2).map_err(bad)?;
            let at = GlobalLock(h).cast::<u16>();
            if at.is_null() {
                let _ = GlobalFree(Some(h));
                return Err("there is not enough memory".into());
            }
            std::ptr::copy_nonoverlapping(units.as_ptr(), at, units.len());
            let _ = GlobalUnlock(h);
            EmptyClipboard().map_err(bad)?;
            if let Err(e) = SetClipboardData(TEXT, Some(HANDLE(h.0))) {
                let _ = GlobalFree(Some(h));
                return Err(bad(e));
            }
        }
        Ok(()) // the memory belongs to Windows now
    }

    /// All screens as one picture: width, height, and red, green and blue of each pixel.
    pub fn screen() -> Result<(u32, u32, Vec<u8>), String> {
        unsafe {
            let before = SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2); // or Windows gives a small, blurred one
            let r = shot();
            SetThreadDpiAwarenessContext(before);
            r.ok_or_else(|| "Windows did not give a picture of the screen. Is it locked?".to_owned())
        }
    }

    unsafe fn shot() -> Option<(u32, u32, Vec<u8>)> {
        let (x, y, w, h) = (GetSystemMetrics(SM_XVIRTUALSCREEN), GetSystemMetrics(SM_YVIRTUALSCREEN), GetSystemMetrics(SM_CXVIRTUALSCREEN), GetSystemMetrics(SM_CYVIRTUALSCREEN));
        if w <= 0 || h <= 0 {
            return None;
        }
        let from = GetDC(None);
        let (to, picture) = (CreateCompatibleDC(Some(from)), CreateCompatibleBitmap(from, w, h));
        let old = SelectObject(to, picture.into());
        let copied = BitBlt(to, 0, 0, w, h, Some(from), x, y, SRCCOPY | CAPTUREBLT).is_ok();
        SelectObject(to, old);
        let mut about = BITMAPINFO { bmiHeader: BITMAPINFOHEADER { biSize: size_of::<BITMAPINFOHEADER>() as u32, biWidth: w, biHeight: -h, biPlanes: 1, biBitCount: 32, biCompression: BI_RGB.0, ..Default::default() }, ..Default::default() };
        let mut data = vec![0u8; w as usize * h as usize * 4];
        let lines = GetDIBits(to, picture, 0, h as u32, Some(data.as_mut_ptr().cast()), &mut about, DIB_RGB_COLORS);
        let _ = DeleteObject(picture.into());
        let _ = DeleteDC(to);
        ReleaseDC(None, from);
        (copied && lines == h).then(|| (w as u32, h as u32, data.as_chunks::<4>().0.iter().flat_map(|p| [p[2], p[1], p[0]]).collect()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    #[ignore = "shows a notification"]
    async fn a_real_notification() {
        notify("Laxmana test", "A <test> & \"nothing\" else").await.unwrap();
    }

    #[test]
    fn levels_as_people_and_models_write_them() {
        for (said, want) in [("50", To::Set(50)), ("50%", To::Set(50)), (" 0 ", To::Set(0)), ("up", To::By(10)), ("louder", To::By(10)), ("+20", To::By(20)), ("-5", To::By(-5)), ("up by 15", To::By(15)), ("down", To::By(-10)),
                             ("down to 10", To::Set(10)), ("increase to 80%", To::Set(80)), ("a bit less", To::By(-10)), ("max", To::Set(100)), ("mute", To::Mute(true)), ("unmute", To::Mute(false)), ("off", To::Mute(true))] {
            assert_eq!(level(said), Some(want), "{said}");
        }
        for bad in ["", "101", "300%", "nice"] {
            assert_eq!(level(bad), None, "{bad}");
        }
        assert_eq!((action("Pause the song").unwrap().0, action("skip").unwrap().0, action("explode")), ("play-pause", "next", None));
    }

    #[test]
    fn pictures_get_smaller() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("a.png");
        let rgb: Vec<u8> = (0..40).flat_map(|y| (0..80).flat_map(move |x| if (x < 40) == (y < 20) { [200, 0, 0] } else { [0, 0, 100] })).collect();
        std::fs::write(&path, encode(80, 40, &rgb).unwrap()).unwrap();
        let small = smaller(&path, 8).unwrap();
        assert_eq!(crate::pictures::check(&small).unwrap().0, "image/png");
        let mut r = png::Decoder::new(std::io::Cursor::new(&small)).read_info().unwrap();
        let mut out = vec![0; r.output_buffer_size().unwrap()];
        let about = r.next_frame(&mut out).unwrap();
        assert_eq!((about.width, about.height), (8, 4));
        assert_eq!((&out[..3], &out[7 * 3..8 * 3]), (&[200, 0, 0][..], &[0, 0, 100][..]));
        assert_eq!(smaller(&path, 500).unwrap().len(), encode(80, 40, &rgb).unwrap().len(), "a small one stays as it is");
        std::fs::write(&path, b"nonsense").unwrap();
        assert!(smaller(&path, 8).is_err());
    }

    /// For the test computers of GitHub: it replaces the clipboard and takes a picture of the screen.
    #[tokio::test]
    #[ignore = "uses the real clipboard and the real screen"]
    async fn the_real_desktop() {
        let text = "Laxmana test\nతెలుగు 😀";
        #[cfg(windows)]
        windows_only::set_clipboard(text).unwrap();
        #[cfg(unix)]
        feed(&["pbcopy"], text).await.unwrap();
        assert_eq!(clipboard().await.unwrap().replace("\r\n", "\n"), text);
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("screen.png");
        take(&path).await.unwrap();
        let small = smaller(&path, SIDE).unwrap();
        println!("{} KB, {} KB for the model", std::fs::metadata(&path).unwrap().len() / 1024, small.len() / 1024);
        assert!(crate::pictures::check(&small).unwrap().1 > 300);
        println!("volume: {:?}", volume(To::Set(30)).await); // these computers have no speaker
    }
}
