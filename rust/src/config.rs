//! Settings, kept in config.json. The names are those of the Python version, so an old file works. No secret belongs in that file.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

use crate::voice::Speech;

/// A model that can answer: which service, which model and, for a server on this computer, its address.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Choice {
    pub provider: String,
    #[serde(default)]
    pub model: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub url: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(default)]
pub struct Settings {
    #[serde(skip)]
    pub data_dir: PathBuf,
    /// File tools work only inside these folders. The first is meant when a name comes without a folder.
    pub roots: Vec<PathBuf>,
    /// File tools never change anything here, even after a yes.
    pub protected: Vec<PathBuf>,
    /// What Laxmana calls the user.
    pub owner: String,
    /// Standing instructions. The user writes them on the page; no tool can.
    pub instructions: String,
    pub provider: String,
    pub model: String,
    pub local_url: String,
    pub local_model: String,
    pub builtin_model: String,
    pub own_models: BTreeMap<String, String>,
    pub backups: Vec<Choice>,
    pub keys: BTreeMap<String, Vec<String>>,
    pub services: BTreeMap<String, String>,
    /// Tools run without asking. Only the owner can turn this on, on the page of this computer.
    pub autonomous: bool,
    pub approval_seconds: u64,
    pub command_seconds: u64,
    pub model_seconds: u64,
    pub max_tokens: usize,
    pub context_tokens: usize,
    pub check_updates: bool,
    pub port: u16,
    pub lan_port: u16,
    /// Whether paired phones may connect, and at which address, if the user picked one.
    pub phone_access: bool,
    pub phone_address: String,
    /// Who turns speech into text, and who reads aloud.
    pub listen: Speech,
    pub speak: Speech,
    /// Settings that this version does not know. They stay in the file.
    #[serde(flatten)]
    pub others: Map<String, Value>,
}

impl Default for Settings {
    fn default() -> Self {
        Settings {
            data_dir: PathBuf::new(),
            roots: vec![documents()],
            protected: vec![],
            owner: std::env::var("USERNAME").or_else(|_| std::env::var("USER")).unwrap_or_else(|_| "the user".into()),
            instructions: String::new(),
            provider: "fake".into(),
            model: String::new(),
            local_url: "http://127.0.0.1:8000/v1".into(),
            local_model: "auto".into(),
            builtin_model: String::new(),
            own_models: BTreeMap::new(),
            backups: vec![],
            keys: BTreeMap::new(),
            services: BTreeMap::new(),
            autonomous: false,
            approval_seconds: 120,
            command_seconds: 120,
            model_seconds: 1200,
            max_tokens: 8192,
            context_tokens: 128_000,
            check_updates: true,
            port: 47810, // the Python version has 47800, and both can run until this one replaces it
            lan_port: 47811,
            phone_access: false,
            phone_address: String::new(),
            listen: Speech::default(),
            speak: Speech::default(),
            others: Map::new(),
        }
    }
}

pub fn home() -> PathBuf {
    std::env::home_dir().unwrap_or_else(|| PathBuf::from("."))
}

/// Windows often moves this folder into OneDrive. Linux can rename it, often in the user's language. Both record where it is.
pub fn documents() -> PathBuf {
    #[cfg(windows)]
    {
        let key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders";
        let found = winreg::RegKey::predef(winreg::enums::HKEY_CURRENT_USER).open_subkey(key).and_then(|k| k.get_value::<String, _>("Personal"));
        if let Ok(found) = found {
            let found = PathBuf::from(found.replace("%USERPROFILE%", &home().to_string_lossy()));
            if found.is_absolute() && !found.to_string_lossy().starts_with(r"\\") {
                return found; // never a network folder
            }
        }
    }
    if let Ok(text) = std::fs::read_to_string(home().join(".config/user-dirs.dirs")) {
        let named = text.lines().find_map(|l| l.strip_prefix("XDG_DOCUMENTS_DIR=\"$HOME/")?.strip_suffix('"').map(str::to_owned));
        if let Some(name) = named.filter(|n| !n.is_empty()) {
            return home().join(name);
        }
    }
    home().join("Documents")
}

/// Where the settings and chats are when nobody says otherwise.
pub fn usual_data_dir() -> PathBuf {
    let base = if cfg!(windows) {
        std::env::var_os("LOCALAPPDATA").map(PathBuf::from)
    } else if cfg!(target_os = "macos") {
        Some(home().join("Library/Application Support"))
    } else {
        std::env::var_os("XDG_DATA_HOME").map(PathBuf::from).or_else(|| Some(home().join(".local/share")))
    };
    base.unwrap_or_else(home).join("LaxmanaNext") // its own folder until it replaces the Python version
}

impl Settings {
    pub fn load(data_dir: &Path) -> Result<Settings> {
        std::fs::create_dir_all(data_dir).with_context(|| format!("could not create {}", data_dir.display()))?;
        private(data_dir)?;
        let path = data_dir.join("config.json");
        let mut s: Settings = match std::fs::read_to_string(&path) {
            Ok(text) => serde_json::from_str(text.trim_start_matches('\u{feff}')).with_context(|| format!("{} can't be read", path.display()))?,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Settings::default(),
            Err(e) => return Err(e).with_context(|| format!("{} can't be read", path.display())),
        };
        s.data_dir = dunce::canonicalize(data_dir)?;
        if s.roots.is_empty() {
            s.roots = vec![documents()];
        }
        if s.model.is_empty() && let Some(service) = crate::services::find(&s, &s.provider) {
            s.model = service.asks.into(); // the Python version did not write its usual model down
        }
        Ok(s)
    }

    /// Changes these values in config.json and keeps the rest of the file as it is.
    pub fn save(&self, names: &[&str]) -> Result<()> {
        let path = self.data_dir.join("config.json");
        let mut file: Map<String, Value> = match std::fs::read_to_string(&path) {
            Ok(text) => serde_json::from_str(text.trim_start_matches('\u{feff}'))?,
            Err(_) => Map::new(),
        };
        let now = serde_json::to_value(self)?;
        for name in names {
            file.insert(name.to_string(), now[*name].clone());
        }
        let new = path.with_extension("json.new"); // a crash half-way must not leave half a file
        std::fs::write(&new, serde_json::to_string_pretty(&file)?)?;
        std::fs::rename(&new, &path)?;
        Ok(())
    }

    pub fn choice(&self) -> Choice {
        match self.provider.as_str() {
            "fake" => Choice { provider: "fake".into(), ..Default::default() },
            "builtin" => Choice { provider: "builtin".into(), model: self.builtin_model.clone(), url: String::new() },
            "local" => Choice { provider: "local".into(), model: self.local_model.clone(), url: self.local_url.clone() },
            other => Choice { provider: other.into(), model: self.model.clone(), url: String::new() },
        }
    }
}

/// Only for this user. Windows folders in the user's profile already are.
fn private(_dir: &Path) -> Result<()> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(_dir, std::fs::Permissions::from_mode(0o700))?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_old_file_works_and_keeps_what_this_version_does_not_know() {
        let dir = tempfile::tempdir().unwrap();
        std::fs::write(dir.path().join("config.json"), r#"{"provider": "builtin", "builtin_model": "own-x", "speak": {"provider": "local"}, "phone_access": true}"#).unwrap();
        let mut s = Settings::load(dir.path()).unwrap();
        assert_eq!((s.provider.as_str(), s.choice().model.as_str(), s.approval_seconds), ("builtin", "own-x", 120));
        s.instructions = "short answers".into();
        s.save(&["instructions"]).unwrap();
        let file: Value = serde_json::from_str(&std::fs::read_to_string(dir.path().join("config.json")).unwrap()).unwrap();
        assert_eq!(file["speak"]["provider"], "local");
        assert_eq!(file["instructions"], "short answers");
        assert!(file.get("roots").is_none(), "a default must not become a fixed choice");
    }
}
