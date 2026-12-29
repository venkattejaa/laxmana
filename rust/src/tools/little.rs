//! Reminders, saved facts and the lock.

use std::sync::LazyLock;

use chrono::{Days, Local, NaiveDate, NaiveDateTime, NaiveTime, TimeDelta, TimeZone};
use regex::Regex;
use serde_json::{Value, json};

use super::{Job, Kind, Outcome, Plan, Planned, Step, Tool, as_given, did, needs};
use crate::safe::redact;

pub fn tools() -> Vec<Tool> {
    vec![
        Tool { name: "set_reminder", kind: Kind::Reminders, about: "Remind the user of something at a time, or after a while.",
               params: vec![needs("when", "like 10 minutes, 18:30, tomorrow 9:00 or 2026-12-31 18:30", 60), needs("message", "what to remind them of", 300)],
               asks: true, changes: true, outside: false, note: "", plan: Step::Here(plan_reminder), run: Step::Here(set_reminder) },
        Tool { name: "list_reminders", kind: Kind::Reminders, about: "List the reminders that are set.", params: vec![], asks: false, changes: false, outside: false, note: "",
               plan: Step::Here(as_given), run: Step::Here(list_reminders) },
        Tool { name: "cancel_reminder", kind: Kind::Reminders, about: "Cancel a reminder. Get its number from list_reminders.", params: vec![needs("id", "its number", 12)], asks: true, changes: true, outside: false,
               note: "", plan: Step::Here(plan_cancel), run: Step::Here(cancel) },
        Tool { name: "remember", kind: Kind::Memory, about: "Save one fact about the user for later chats, in their own words.", params: vec![needs("fact", "the fact", 500)], asks: false, changes: true, outside: false, note: "",
               plan: Step::Here(plan_remember), run: Step::Here(remember) },
        Tool { name: "recall", kind: Kind::Memory, about: "Search the facts that the user asked to remember.", params: vec![needs("query", "a word", 200)], asks: false, changes: false, outside: false, note: "",
               plan: Step::Here(as_given), run: Step::Here(recall) },
        Tool { name: "lock_screen", kind: Kind::Computer, about: "Lock the screen.", params: vec![], asks: true, changes: false, outside: false, note: "", plan: Step::Here(as_given), run: Step::Here(lock) },
    ]
}

// ---------------------------------------------------------------- time

static SPAN: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(\d{1,5}(?:\.\d{1,2})?|an?|one|half an?)\s*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h|days?|d|weeks?|w)\b").expect("a fixed pattern"));
static GLUED: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"([a-z])(\d)").expect("a fixed pattern"));
static CLOCK: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\b(\d{1,2})(?:[:.](\d{2})(?::\d{2})?)?\s*(am|pm|a\.m\.|p\.m\.)?(?:\s|$|,)").expect("a fixed pattern"));
static DATE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\b(\d{4})-(\d{1,2})-(\d{1,2})(?:t|\b)").expect("a fixed pattern"));

/// "10 minutes", "in 1 hour 30 min", "18:30", "tomorrow at 9 am", "2026-12-31 18:30". A bare number is refused: a small model wrote 10 for
/// 10 minutes. The card shows the time that was understood.
pub fn when(text: &str, now: NaiveDateTime) -> Result<NaiveDateTime, String> {
    let help = || "when must be like 10 minutes, 18:30, tomorrow 9:00 or 2026-12-31 18:30".to_owned();
    let text = GLUED.replace_all(&text.trim().to_lowercase(), "${1} ${2}").into_owned(); // 1h30m
    let mut seconds = 0.0f64;
    let rest = SPAN.replace_all(&text, |m: &regex::Captures| {
        let n = match &m[1] {
            "a" | "an" | "one" => 1.0,
            half if half.starts_with("half") => 0.5,
            n => n.parse().unwrap_or(0.0),
        };
        seconds += n * match m[2].as_bytes()[0] { b's' => 1.0, b'm' => 60.0, b'h' => 3600.0, b'd' => 86_400.0, _ => 604_800.0 };
        ""
    });
    if seconds > 0.0 && rest.split(|c: char| !c.is_alphanumeric()).all(|w| ["", "in", "and", "after", "from", "now"].contains(&w)) {
        return if (1.0..=366.0 * 86_400.0).contains(&seconds) { Ok(now + TimeDelta::seconds(seconds.round() as i64)) } else { Err("a reminder can be at most one year ahead".into()) };
    }
    let (mut day, mut text) = (None, text.replace(" at ", " "));
    if let Some(m) = DATE.captures(&text.clone()) {
        let n = |i: usize| m[i].parse::<u32>().unwrap_or(0);
        day = Some(NaiveDate::from_ymd_opt(n(1) as i32, n(2), n(3)).ok_or_else(help)?);
        text = text.replace(m.get(0).map_or("", |x| x.as_str()), " ");
    } else if text.contains("tomorrow") {
        day = now.date().checked_add_days(Days::new(1));
        text = text.replace("tomorrow", " ");
    } else if text.contains("today") || text.contains("tonight") {
        day = Some(now.date());
        text = text.replace("today", " ").replace("tonight", " ");
    }
    let text = text.trim().trim_end_matches("z");
    let m = CLOCK.captures(text).ok_or_else(help)?;
    let (mut hour, minute) = (m[1].parse::<u32>().unwrap_or(99), m.get(2).map_or(0, |x| x.as_str().parse().unwrap_or(99)));
    let half = m.get(3).map(|x| x.as_str().as_bytes()[0]);
    if m.get(2).is_none() && half.is_none() {
        return Err(help()); // a bare number
    }
    match half {
        Some(_) if !(1..=12).contains(&hour) => return Err(help()),
        Some(b'p') if hour < 12 => hour += 12,
        Some(b'a') if hour == 12 => hour = 0,
        _ => {}
    }
    let time = NaiveTime::from_hms_opt(hour, minute, 0).ok_or_else(help)?;
    let at = day.unwrap_or(now.date()).and_time(time);
    match day {
        None if at <= now => Ok(at + TimeDelta::days(1)), // "9:00" in the evening means tomorrow
        _ if at <= now => Err(format!("this time is over. It is {} now", now.format("%Y-%m-%d %H:%M"))),
        _ if at > now + TimeDelta::days(366) => Err("a reminder can be at most one year ahead".into()),
        _ => Ok(at),
    }
}

pub fn in_words(at: f64) -> String {
    Local.timestamp_opt(at as i64, 0).single().map_or("?".into(), |t| t.format("%A, %-d %B, %H:%M").to_string())
}

fn plan_reminder(job: &Job, _: &Value) -> Planned {
    let at = when(job.arg("when"), Local::now().naive_local())?;
    let due = Local.from_local_datetime(&at).earliest().ok_or("this time does not exist, because the clocks change then")?.timestamp();
    let message = job.arg("message").trim();
    if message.is_empty() {
        return Err("message is empty".into());
    }
    Ok(Plan::new(json!({"due": due, "message": message})).show("remind you", in_words(due as f64)).show("message", message))
}

fn set_reminder(job: &Job, exact: &Value) -> Outcome {
    let (due, message) = (exact["due"].as_f64().unwrap_or(0.0), exact["message"].as_str().unwrap_or_default());
    job.world.store.add_reminder(due, message).map_err(|e| e.to_string())?;
    job.world.reminder_added.notify_one();
    did(json!({"when": in_words(due), "note": "it is shown if Laxmana is running then, or when it next starts"}), format!("Set a reminder for {}", in_words(due)))
}

fn list_reminders(job: &Job, _: &Value) -> Outcome {
    let all = job.world.store.reminders().map_err(|e| e.to_string())?;
    let list: Vec<Value> = all.iter().map(|r| json!({"id": r["id"], "when": in_words(r["due"].as_f64().unwrap_or(0.0)), "message": r["message"]})).collect();
    Ok(json!({"reminders": list}).into())
}

fn plan_cancel(job: &Job, _: &Value) -> Planned {
    let all = job.world.store.reminders().map_err(|e| e.to_string())?;
    let id: i64 = job.arg("id").trim().parse().map_err(|_| "id must be a number")?;
    let r = all.iter().find(|r| r["id"] == id).ok_or("there is no reminder with this number. list_reminders shows them")?;
    Ok(Plan::new(json!({"id": r["id"], "message": r["message"]})).show("cancel", format!("{} ({})", r["message"].as_str().unwrap_or_default(), in_words(r["due"].as_f64().unwrap_or(0.0)))))
}

fn cancel(job: &Job, exact: &Value) -> Outcome {
    job.world.store.delete_reminder(exact["id"].as_i64().unwrap_or(-1)).map_err(|e| e.to_string())?;
    did(json!({}), format!("Cancelled the reminder: {}", exact["message"].as_str().unwrap_or_default()))
}

// ---------------------------------------------------------------- facts

fn plan_remember(job: &Job, _: &Value) -> Planned {
    let fact = redact(job.arg("fact")).split_whitespace().collect::<Vec<_>>().join(" ");
    if fact.is_empty() {
        return Err("there is nothing to save".into());
    }
    Ok(Plan::new(json!(fact)).show("fact", fact))
}

fn remember(job: &Job, exact: &Value) -> Outcome {
    let fact = exact.as_str().unwrap_or_default();
    let (_, new) = job.world.store.remember(fact).map_err(|e| e.to_string())?;
    did(json!({"new": new}), if new { format!("Saved to memory: {fact}") } else { format!("Already in memory: {fact}") })
}

fn recall(job: &Job, _: &Value) -> Outcome {
    Ok(json!({"facts": job.world.store.recall(job.arg("query"), 10).map_err(|e| e.to_string())?}).into())
}

// ---------------------------------------------------------------- lock

fn lock(_: &Job, _: &Value) -> Outcome {
    let (program, args): (&str, &[&str]) = if cfg!(windows) { ("rundll32.exe", &["user32.dll,LockWorkStation"]) } else if cfg!(target_os = "macos") { ("pmset", &["displaysleepnow"]) } else { ("loginctl", &["lock-session"]) };
    match std::process::Command::new(program).args(args).stdin(std::process::Stdio::null()).status() {
        Ok(s) if s.success() => did(json!({}), "Locked the screen"),
        _ => Err("the screen could not be locked".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn times_as_people_and_models_write_them() {
        let now = NaiveDate::from_ymd_opt(2026, 12, 28).unwrap().and_hms_opt(20, 15, 0).unwrap();
        let ok = |t: &str| when(t, now).unwrap_or_else(|e| panic!("{t}: {e}")).format("%m-%d %H:%M:%S").to_string();
        for (said, meant) in [("10 minutes", "12-28 20:25:00"), ("in 10 minutes", "12-28 20:25:00"), ("1 hour 30 min", "12-28 21:45:00"), ("1h30m", "12-28 21:45:00"), ("half an hour", "12-28 20:45:00"), ("an hour from now", "12-28 21:15:00"),
                              ("45s", "12-28 20:15:45"), ("2 days", "12-30 20:15:00"), ("21:30", "12-28 21:30:00"), ("9:00", "12-29 09:00:00"), ("9 pm", "12-28 21:00:00"), ("tomorrow 9:00", "12-29 09:00:00"),
                              ("tomorrow at 9 am", "12-29 09:00:00"), ("today 23:00", "12-28 23:00:00"), ("at 9pm", "12-28 21:00:00"), ("2026-12-31 18:30", "12-31 18:30:00"), ("2026-12-31T18:30:00", "12-31 18:30:00"), ("12:05 am", "12-29 00:05:00")] {
            assert_eq!(ok(said), meant, "{said}");
        }
        for bad in ["10", "", "later", "25:00", "13 pm", "2026-12-01 10:00", "today 9:00", "2029-01-01 10:00", "2026-02-31 10:00", "0 minutes", "999 days", "10 apples 5 minutes"] {
            assert!(when(bad, now).is_err(), "{bad}");
        }
    }
}
