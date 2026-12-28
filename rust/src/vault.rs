//! Keys, in the password store of the system. They are never written to a file, shown or logged.

const SERVICE: &str = "laxmana";

fn entry(name: &str) -> Result<keyring::Entry, String> {
    keyring::Entry::new(SERVICE, name).map_err(|e| e.to_string())
}

/// From the environment first, which is for tests and servers, then from the store.
pub fn read(name: &str) -> Option<String> {
    let found = std::env::var(name).ok().or_else(|| entry(name).ok()?.get_password().ok())?;
    let found = found.trim().to_owned();
    (!found.is_empty()).then_some(found)
}

pub fn save(name: &str, key: &str) -> Result<(), String> {
    entry(name)?.set_password(key).map_err(|e| format!("the system's password store did not take the key: {e}"))
}

pub fn forget(name: &str) {
    if let Ok(e) = entry(name) {
        let _ = e.delete_credential();
    }
}
