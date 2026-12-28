//! How the computer is doing, measured. The reasons are found here, because a small model gets such numbers wrong.

use std::collections::HashMap;
use std::time::Duration;

use serde_json::{Value, json};
use sysinfo::{Disks, ProcessesToUpdate, System};

use super::{Job, Kind, Outcome, Step, Tool, as_given};

const GB: f64 = 1024.0 * 1024.0 * 1024.0;
/// Parts of a computer that nobody can close, in words that people and small models understand.
const PARTS: &[(&str, &str)] = &[
    ("llama-server", "the AI model on this computer"), ("svchost", "Windows services"), ("MsMpEng", "Windows virus scanner"), ("MemCompression", "Windows memory compression"), ("dwm", "Windows desktop"),
    ("explorer", "Windows desktop"), ("SearchHost", "Windows search"), ("SearchIndexer", "Windows search"), ("vmmem", "Linux on Windows (WSL)"), ("vmmemWSL", "Linux on Windows (WSL)"),
];

pub fn tools() -> Vec<Tool> {
    vec![Tool { name: "system_info", kind: Kind::Computer, about: "Measure this computer: processor, memory, disk, battery, the biggest programs, and why it is slow.", params: vec![],
                asks: false, changes: false, outside: false, note: "", plan: Step::Here(as_given), run: Step::Here(|_: &Job, _: &Value| -> Outcome { Ok(measure().into()) }) }]
}

fn one(x: f64) -> f64 {
    (x * 10.0).round() / 10.0
}

/// The six names with the most.
fn most(amounts: impl Iterator<Item = (String, f64)>) -> Vec<(String, f64, usize)> {
    let mut total: HashMap<String, (f64, usize)> = HashMap::new();
    for (name, x) in amounts {
        let t = total.entry(name).or_default();
        *t = (t.0 + x, t.1 + 1);
    }
    let mut all: Vec<(String, f64, usize)> = total.into_iter().map(|(n, (x, c))| (n, x, c)).collect();
    all.sort_by(|a, b| b.1.total_cmp(&a.1));
    all.truncate(6);
    all
}

fn disk_free() -> f64 {
    let home = crate::config::home();
    let disks = Disks::new_with_refreshed_list();
    disks.iter().filter(|d| home.starts_with(d.mount_point())).max_by_key(|d| d.mount_point().as_os_str().len()).map_or(0.0, |d| d.available_space() as f64 / GB)
}

pub fn measure() -> Value {
    let mut sys = System::new_all();
    std::thread::sleep(sysinfo::MINIMUM_CPU_UPDATE_INTERVAL.max(Duration::from_millis(400)));
    sys.refresh_cpu_usage();
    sys.refresh_processes(ProcessesToUpdate::All, true);
    let cores = sys.cpus().len().max(1) as f64;
    let (total, free, cpu, disk) = (sys.total_memory() as f64 / GB, sys.available_memory() as f64 / GB, f64::from(sys.global_cpu_usage()), disk_free());
    let programs: Vec<(String, f64, f64)> = sys.processes().values().filter(|p| p.pid().as_u32() > 4 && p.thread_kind().is_none()).map(|p| {
        // Whoever made the program chose this name, so only plain letters of it.
        let raw = p.name().to_string_lossy();
        let name: String = raw.trim_end_matches(".exe").split(" Helper").next().unwrap_or("").chars().filter(|c| c.is_alphanumeric() || " .+-_".contains(*c)).take(30).collect();
        let name = PARTS.iter().find(|(n, _)| n.eq_ignore_ascii_case(&name)).map_or(name, |(_, words)| words.to_string());
        // On Windows, what a program asked for: what does not fit is on the disk, and that is what makes a computer slow.
        let bytes = if cfg!(windows) { p.virtual_memory() } else { p.memory() };
        (name, bytes as f64 / GB, f64::from(p.cpu_usage()) / cores)
    }).collect();
    let big: Vec<String> = most(programs.iter().map(|p| (p.0.clone(), p.1))).into_iter().map(|(n, x, c)| format!("{n}: {x:.1} GB{}", if c > 1 { format!(" in {c} processes") } else { String::new() })).collect();
    let asked: f64 = if cfg!(windows) { programs.iter().map(|p| p.1).sum() } else { 0.0 };
    let (mut why, mut busy) = (vec![], vec![]);
    if asked > total * 1.2 {
        why.push(format!("Memory is short: the open programs have asked for {asked:.0} GB, and this computer has {total:.0} GB. So it keeps moving memory to the disk and back. Closing the biggest programs helps most."));
    } else if free < total * 0.08 {
        why.push(format!("Memory is short: only {free:.1} of {total:.0} GB are free. Closing the biggest programs helps most."));
    }
    if cpu > 60.0 {
        busy = most(programs.iter().map(|p| (p.0.clone(), p.2))).into_iter().filter(|x| x.1 >= 3.0).map(|(n, x, _)| format!("{n}: {x:.0} %")).collect();
        why.push(format!("The processor is busy at {cpu:.0} %."));
    }
    if disk > 0.0 && disk < 5.0 {
        why.push(format!("The disk is almost full: {disk:.1} GB are free."));
    }
    if why.is_empty() {
        why.push("Nothing stands out right now.".into());
    }
    let mut out = json!({
        "processor": sys.cpus().first().map_or("", |c| c.brand()).split_whitespace().collect::<Vec<_>>().join(" "), "hours_since_start": one(System::uptime() as f64 / 3600.0),
        "cpu_percent": one(cpu), "ram_free_gb": one(free), "ram_total_gb": one(total), "disk_free_gb": one(disk),
    });
    if let Some((percent, plugged)) = battery() {
        out["battery_percent"] = json!(percent);
        out["plugged_in"] = json!(plugged);
    }
    out["why_slow"] = json!(why);
    out["most_memory"] = json!(big);
    if !busy.is_empty() {
        out["most_processor"] = json!(busy);
    }
    out
}

/// For the page: percent of memory in use, and free GB on the disk.
pub fn figures() -> Value {
    let mut sys = System::new();
    sys.refresh_memory();
    let used = 100.0 * (1.0 - sys.available_memory() as f64 / sys.total_memory().max(1) as f64);
    json!({"memory": used.round() as i64, "disk": disk_free().round() as i64})
}

#[cfg(windows)]
fn battery() -> Option<(u8, bool)> {
    let mut s = windows::Win32::System::Power::SYSTEM_POWER_STATUS::default();
    unsafe { windows::Win32::System::Power::GetSystemPowerStatus(&mut s) }.ok()?;
    (s.BatteryLifePercent <= 100 && s.BatteryFlag & 128 == 0).then_some((s.BatteryLifePercent, s.ACLineStatus == 1))
}

#[cfg(target_os = "linux")]
fn battery() -> Option<(u8, bool)> {
    let dir = std::fs::read_dir("/sys/class/power_supply").ok()?.flatten().map(|e| e.path()).find(|p| p.join("capacity").is_file() && p.file_name().is_some_and(|n| n.to_string_lossy().starts_with("BAT")))?;
    let read = |f: &str| std::fs::read_to_string(dir.join(f)).ok().map(|s| s.trim().to_owned());
    Some((read("capacity")?.parse().ok()?, read("status").is_some_and(|s| s != "Discharging")))
}

#[cfg(target_os = "macos")]
fn battery() -> Option<(u8, bool)> {
    let out = std::process::Command::new("/usr/bin/pmset").args(["-g", "batt"]).output().ok()?;
    let text = String::from_utf8_lossy(&out.stdout).into_owned();
    let percent = text.split('%').next()?.rsplit(|c: char| !c.is_ascii_digit()).next()?.parse().ok()?;
    Some((percent, text.contains("AC Power")))
}

#[cfg(test)]
mod tests {
    #[test]
    fn real_numbers() {
        let m = super::measure();
        assert!(m["ram_total_gb"].as_f64().unwrap() > 0.5 && m["disk_free_gb"].as_f64().unwrap() > 0.0, "{m}");
        assert!(!m["why_slow"].as_array().unwrap().is_empty() && !m["most_memory"].as_array().unwrap().is_empty());
        assert!(super::figures()["memory"].as_i64().unwrap() > 0);
    }
}
