//! Keys, in the password store of the system. They are never written to a file, shown or logged.

const SERVICE: &str = "Laxmana";

fn entry(service: &str, name: &str) -> Result<keyring::Entry, String> {
    keyring::Entry::new(service, name).map_err(|e| e.to_string())
}

/// Where the Python version put a key on Windows. The newest one has the name of the app alone, so whose it is has to be looked at.
#[cfg(windows)]
fn older(service: &str, name: &str) -> Vec<keyring::Entry> {
    let all = [service.to_owned(), format!("{name}@{service}")];
    all.iter().filter_map(|target| keyring::Entry::new_with_target(target, service, name).ok()).filter(|e| e.get_attributes().is_ok_and(|a| a.get("username").is_some_and(|u| u == name))).collect()
}

/// On the other systems both versions use the same place.
#[cfg(not(windows))]
fn older(_: &str, _: &str) -> Vec<keyring::Entry> {
    vec![]
}

fn read_from(service: &str, name: &str) -> Option<String> {
    entry(service, name).ok().and_then(|e| e.get_password().ok()).or_else(|| older(service, name).iter().find_map(|e| e.get_password().ok()))
}

fn forget_from(service: &str, name: &str) {
    for e in entry(service, name).into_iter().chain(older(service, name)) {
        let _ = e.delete_credential();
    }
}

/// From the environment first, which is for tests and servers, then from the store.
pub fn read(name: &str) -> Option<String> {
    let closed = std::env::var_os("LAXMANA_TEST_NO_KEYS").is_some();
    let found = std::env::var(name).ok().or_else(|| if closed { None } else { read_from(SERVICE, name) })?;
    let found = found.trim().to_owned();
    (!found.is_empty()).then_some(found)
}

pub fn save(name: &str, key: &str) -> Result<(), String> {
    entry(SERVICE, name)?.set_password(key).map_err(|e| format!("the system's password store did not take the key: {e}"))
}

pub fn forget(name: &str) {
    forget_from(SERVICE, name);
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Run by hand, with the Python keyring: LAXMANA_TEST_PYTHON is the python.exe. The entries are made for this test only.
    #[test]
    #[ignore = "writes to the password store"]
    fn keys_of_the_python_version_are_found() {
        let python = std::env::var("LAXMANA_TEST_PYTHON").unwrap();
        let service = "LaxmanaTestOnly";
        let code = format!("import keyring; keyring.set_password('{service}', 'A_KEY', 'first'); keyring.set_password('{service}', 'B_KEY', 'second')");
        assert!(std::process::Command::new(&python).args(["-I", "-c", &code]).status().unwrap().success());
        assert_eq!((read_from(service, "A_KEY").as_deref(), read_from(service, "B_KEY").as_deref(), read_from(service, "C_KEY")), (Some("first"), Some("second"), None));
        entry(service, "A_KEY").unwrap().set_password("newer").unwrap();
        assert_eq!(read_from(service, "A_KEY").as_deref(), Some("newer"));
        for name in ["A_KEY", "B_KEY"] {
            forget_from(service, name);
            assert_eq!(read_from(service, name), None);
        }
    }
}