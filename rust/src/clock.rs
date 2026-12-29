//! Shows reminders when they are due. It only shows them: no model, no tools.

use std::sync::Arc;
use std::time::Duration;

use serde_json::json;

use crate::store::now;
use crate::tools::little::in_words;
use crate::work::Assistant;

pub async fn run(a: Arc<Assistant>) {
    loop {
        match a.store.deliver_due(now(), in_words) { // now they are also in the main chat
            Ok(due) => for text in due {
                if let Err(e) = crate::tools::desktop::notify("Reminder", &text).await { // the window may be closed
                    eprintln!("a reminder could not be shown by the system: {e}");
                }
                a.bus.send(json!({"type": "notice", "alert": true, "detail": text}));
            },
            Err(e) => eprintln!("reminders could not be read: {e}"),
        }
        let next = a.store.reminders().unwrap_or_default().first().and_then(|r| r["due"].as_f64());
        // Never sleeps long: the computer may have been asleep, or its clock changed.
        let pause = next.map_or(30.0, |due| (due - now()).clamp(0.05, 30.0));
        let _ = tokio::time::timeout(Duration::from_secs_f64(pause), a.gate.world.reminder_added.notified()).await;
    }
}
