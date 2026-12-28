//! Live events for the page and the phones.

use std::sync::Mutex;

use serde_json::Value;
use tokio::sync::mpsc::{Receiver, Sender, channel, error::TrySendError};

const ROOM: usize = 200;

#[derive(Default)]
pub struct Bus {
    /// Each listener, and whether it wants to see answers while they are written.
    to: Mutex<Vec<(Sender<Value>, bool)>>,
}

impl Bus {
    pub fn listen(&self, drafts: bool) -> Receiver<Value> {
        let (send, receive) = channel(ROOM);
        self.to.lock().unwrap_or_else(|e| e.into_inner()).push((send, drafts));
        receive
    }

    /// Ends every live connection.
    pub fn close(&self) {
        self.to.lock().unwrap_or_else(|e| e.into_inner()).clear();
    }

    pub fn send(&self, event: Value) {
        let draft = event["type"] == "draft";
        let unfinished = draft && event["content"].as_str().is_some_and(|c| !c.is_empty());
        self.to.lock().unwrap_or_else(|e| e.into_inner()).retain(|(to, drafts)| {
            // A slow page can do without some drafts, because the next one has the whole text again.
            if draft && (!drafts || (unfinished && ROOM - to.capacity() > 20)) {
                return !to.is_closed();
            }
            // One that is stuck is dropped. It loads everything again when it comes back.
            !matches!(to.try_send(event.clone()), Err(TrySendError::Full(_) | TrySendError::Closed(_)))
        });
    }
}
