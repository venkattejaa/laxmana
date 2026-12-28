//! Commands. Always approved one by one, without secrets in their environment, and ended with everything they started.

use std::process::Stdio;
use std::sync::Arc;
use std::time::Duration;

use futures_util::FutureExt;
use serde_json::{Value, json};
use tokio::io::{AsyncRead, AsyncReadExt};
use tokio::process::Command;

use super::{Job, Kind, Outcome, Step, Tool, as_given, did, needs};

pub const SHELL: &str = if cfg!(windows) { "Windows PowerShell 5.1" } else { "POSIX sh" };
const KEEP: usize = 400_000; // bytes from the start, and as many from the end

pub fn tools() -> Vec<Tool> {
    let about = if cfg!(windows) { "Run a Windows PowerShell command. Use it only when no other tool fits." } else { "Run a shell command. Use it only when no other tool fits." };
    let admin = if cfg!(windows) { "Run a Windows PowerShell command as administrator. Use it only when it is not possible without." } else { "Run a shell command as administrator. Use it only when it is not possible without." };
    vec![
        Tool { name: "run_command", kind: Kind::Computer, about, params: vec![needs("command", "the command", 8000)], asks: true, changes: true, outside: true, note: "",
               plan: Step::Here(as_given), run: Step::Waits(|j, e| run(j, e).boxed()) },
        Tool { name: "run_admin", kind: Kind::Computer, about: admin, params: vec![needs("command", "the command", 4000)], asks: true, changes: true, outside: true,
               note: "This runs with full rights over the computer. The system asks you once more.", plan: Step::Here(as_given), run: Step::Waits(|j, e| run_admin(j, e).boxed()) },
    ]
}

fn encoded(script: &str) -> String {
    use base64::Engine;
    let bytes: Vec<u8> = script.encode_utf16().flat_map(u16::to_le_bytes).collect();
    base64::engine::general_purpose::STANDARD.encode(bytes)
}

fn shell(command: &str) -> Vec<String> {
    if cfg!(windows) {
        let setup = "$ProgressPreference='SilentlyContinue';[Console]::OutputEncoding=[Text.Encoding]::UTF8;";
        let words = ["powershell.exe", "-NoProfile", "-NonInteractive", "-OutputFormat", "Text", "-EncodedCommand"];
        words.iter().map(|s| s.to_string()).chain([encoded(&format!("{setup}{command}"))]).collect()
    } else {
        vec!["/bin/sh".into(), "-c".into(), command.into()]
    }
}

/// The system shows its own question. No password is stored or passed on.
fn admin(command: &str) -> Vec<String> {
    if cfg!(windows) {
        shell(&format!("$p = Start-Process powershell.exe -Verb RunAs -Wait -PassThru -ArgumentList '-NoProfile','-EncodedCommand','{}'; exit $p.ExitCode", encoded(command)))
    } else if cfg!(target_os = "macos") {
        // The word "run" ends osascript's own options, so a command that starts with -e can't become AppleScript.
        ["osascript", "-e", "on run argv", "-e", "do shell script (item 2 of argv) with administrator privileges", "-e", "end run", "run", command].map(str::to_owned).to_vec()
    } else {
        ["pkexec", "/bin/sh", "-c", command].map(str::to_owned).to_vec()
    }
}

fn is_secret_name(name: &str) -> bool {
    let name = name.to_uppercase();
    ["KEY", "TOKEN", "SECRET", "PASS", "CREDENTIAL"].iter().any(|w| name.contains(w))
}

/// Ends a program and everything it started, also when nobody waits for it any more.
struct Tree(Option<u32>);

impl Drop for Tree {
    fn drop(&mut self) {
        let Some(id) = self.0 else { return };
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            let _ = std::process::Command::new("taskkill").args(["/PID", &id.to_string(), "/T", "/F"]).creation_flags(0x0800_0000).output();
        }
        #[cfg(unix)]
        let _ = std::process::Command::new("kill").args(["-KILL", "--", &format!("-{id}")]).stderr(Stdio::null()).status(); // it leads its own group
    }
}

/// The start and the end of what is printed, so endless output can't fill the memory.
async fn collect(from: Option<impl AsyncRead + Unpin>) -> String {
    let Some(mut from) = from else { return String::new() };
    let (mut first, mut last, mut lost, mut part) = (vec![], vec![], 0usize, vec![0u8; 65536]);
    while let Ok(n) = from.read(&mut part).await {
        if n == 0 {
            break;
        }
        let room = (KEEP - first.len()).min(n);
        first.extend_from_slice(&part[..room]);
        last.extend_from_slice(&part[room..n]);
        if last.len() > 2 * KEEP {
            lost += last.len() - KEEP;
            last.drain(..last.len() - KEEP);
        }
    }
    let gap = if lost > 0 { format!("\n[... {lost} bytes left out ...]\n") } else { String::new() };
    format!("{}{gap}{}", String::from_utf8_lossy(&first), String::from_utf8_lossy(&last)).trim().to_owned()
}

/// Exit code, output and errors. None as the code: it was stopped after this time.
pub async fn program(argv: &[String], seconds: u64) -> Result<(Option<i32>, String, String), String> {
    let mut c = Command::new(&argv[0]);
    c.args(&argv[1..]).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped()).current_dir(crate::config::home()).kill_on_drop(true);
    c.env_clear().envs(std::env::vars_os().filter(|(k, _)| !is_secret_name(&k.to_string_lossy()))).env("PYTHONUNBUFFERED", "1");
    #[cfg(windows)]
    c.creation_flags(0x0800_0000); // no window
    #[cfg(unix)]
    c.process_group(0);
    let mut child = c.spawn().map_err(|_| format!("{} is not installed on this computer", argv[0]))?;
    let mut tree = Tree(child.id());
    let (out, err) = (tokio::spawn(collect(child.stdout.take())), tokio::spawn(collect(child.stderr.take())));
    let code = match tokio::time::timeout(Duration::from_secs(seconds), child.wait()).await {
        Ok(status) => Some(status.map_err(|e| e.to_string())?.code().unwrap_or(-1)),
        Err(_) => None,
    };
    if code.is_none() {
        tokio::task::spawn_blocking(move || drop(tree)).await.ok();
    } else {
        tree.0 = None; // it ended by itself. What it left running on purpose may go on
    }
    // Something in the background may keep the output open for ever.
    let read = |t: tokio::task::JoinHandle<String>| async { tokio::time::timeout(Duration::from_secs(3), t).await.ok().and_then(Result::ok).unwrap_or_default() };
    Ok((code, read(out).await, read(err).await))
}

fn report(code: Option<i32>, out: String, err: String, seconds: u64) -> Outcome {
    match code {
        Some(0) => did(json!({"exit_code": 0, "stdout": out, "stderr": err}), "Ran a command"),
        Some(n) => Err(format!("the command ended with code {n}. {}", crate::gate::end(if err.is_empty() { &out } else { &err }, 2000))),
        None => Err(format!("the command was stopped after {seconds} seconds. {}", crate::gate::end(&out, 1500))),
    }
}

async fn run(job: Arc<Job>, exact: Value) -> Outcome {
    let seconds = job.world.settings().command_seconds;
    let (code, out, err) = program(&shell(exact["command"].as_str().unwrap_or_default()), seconds).await?;
    report(code, out, err, seconds)
}

async fn run_admin(job: Arc<Job>, exact: Value) -> Outcome {
    let seconds = job.world.settings().command_seconds;
    let (code, out, err) = program(&admin(exact["command"].as_str().unwrap_or_default()), seconds).await?;
    if code.is_none() {
        // Waiting can stop, but an ordinary program can't end one of an administrator.
        return Err("Laxmana stopped waiting. The admin command may still be running, so check it yourself".into());
    }
    let mut done = report(code, out, err, seconds)?;
    if cfg!(windows) {
        done.result["note"] = json!("it ran in a window of its own, so what it printed is not known");
    }
    done.did = Some("Ran a command as administrator".into());
    Ok(done)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn commands_run_and_say_what_went_wrong() {
        let (code, out, _) = program(&shell("echo తెలుగు"), 30).await.unwrap();
        assert_eq!((code, out.as_str()), (Some(0), "తెలుగు"));
        let (code, ..) = program(&shell("exit 3"), 30).await.unwrap();
        assert_eq!(code, Some(3));
        let start = std::time::Instant::now();
        let (code, ..) = program(&shell(if cfg!(windows) { "Start-Sleep 30" } else { "sleep 30" }), 2).await.unwrap();
        assert!(code.is_none() && start.elapsed().as_secs() < 15);
        assert!(program(&["no-such-program-x".into()], 5).await.unwrap_err().contains("not installed"));
    }

    #[test]
    fn secrets_stay_out_of_the_environment() {
        assert!(is_secret_name("NVIDIA_API_KEY") && is_secret_name("github_token") && is_secret_name("SUDO_PASS") && !is_secret_name("PATH") && !is_secret_name("HOME"));
    }
}
