//! What tools may touch, and what the model may see: the allowed folders, secrets, and characters that nobody can see.

use std::path::{Component, Path, PathBuf};
use std::sync::LazyLock;

use regex::{Captures, Regex};

use crate::config::{Settings, home};

const SECRET_NAMES: &[&str] = &[
    ".env*", "*.env", "*sudo_pass*", "*password*", "*passwd*", "*credential*", "*secret*", "*.pem", "*.key", "*.pfx", "*.p12", "*.kdbx", "*.jks",
    "*.keystore", "*.ppk", "id_rsa*", "id_ed25519*", "id_ecdsa*", ".netrc", ".npmrc", ".pypirc", ".git-credentials", ".ssh", ".aws", ".gnupg",
    ".azure", ".kube", "login data*", "cookies*", "token.*", "tokens.*",
];
/// Programs run or trust these by themselves, so a change here could act later, without any question.
const RUN_BY_THEMSELVES: &[&str] = &[
    ".git", ".hg", ".svn", ".vscode", ".idea", ".envrc", "windowspowershell", "*profile.ps1", "desktop.ini", "autorun.inf", "*.lnk", "*.url", "*.scf",
    "*.library-ms", "*.search-ms", "*.desktop", "*.webloc", "*.command",
];

/// Off limits. The message is safe to show to the model.
#[derive(Debug, PartialEq)]
pub struct Blocked(pub String);

impl std::fmt::Display for Blocked {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}
impl std::error::Error for Blocked {}

fn no<T>(why: impl Into<String>) -> Result<T, Blocked> {
    Err(Blocked(why.into()))
}

/// * is any number of characters and ? is one.
pub fn fits(name: &str, pattern: &str) -> bool {
    let (n, p): (Vec<char>, Vec<char>) = (name.chars().collect(), pattern.chars().collect());
    let (mut i, mut j, mut star) = (0, 0, None);
    while i < n.len() {
        if j < p.len() && p[j] == '*' {
            star = Some((j, i));
            j += 1;
        } else if j < p.len() && (p[j] == '?' || p[j] == n[i]) {
            i += 1;
            j += 1;
        } else if let Some((sj, si)) = star {
            star = Some((sj, si + 1));
            (i, j) = (si + 1, sj + 1);
        } else {
            return false;
        }
    }
    p[j..].iter().all(|c| *c == '*')
}

fn any_part(path: &Path, patterns: &[&str]) -> bool {
    path.components().any(|c| {
        let part = c.as_os_str().to_string_lossy().to_lowercase();
        patterns.iter().any(|p| fits(&part, p))
    })
}

pub fn is_secret(path: &Path) -> bool {
    any_part(path, SECRET_NAMES)
}

fn runs_by_itself(path: &Path, s: &Settings) -> bool {
    // PowerShell loads its profile and modules from here. Deeper down, a folder with this name is an ordinary one.
    any_part(path, RUN_BY_THEMSELVES) || s.roots.iter().any(|r| inside(path, &real(r).join("PowerShell")))
}

/// Windows and macOS treat Notes.txt and notes.TXT as the same file; Linux does not.
fn fold(path: &Path) -> String {
    let text = path.to_string_lossy();
    if cfg!(any(windows, target_os = "macos")) { text.to_lowercase() } else { text.into_owned() }
}

pub fn inside(path: &Path, folder: &Path) -> bool {
    let (p, f) = (fold(path), fold(folder));
    let f = f.trim_end_matches(['\\', '/']);
    p == f || p.strip_prefix(f).is_some_and(|rest| rest.starts_with(['\\', '/']))
}

fn real(path: &Path) -> PathBuf {
    dunce::canonicalize(path).unwrap_or_else(|_| path.to_owned())
}

fn windows_tricks(text: &str) -> Result<(), Blocked> {
    // Network and device paths are refused before touching them: opening one can already send the login hash.
    if text.replace('/', "\\").starts_with("\\\\") {
        return no("network and device paths are not allowed");
    }
    let bytes = text.as_bytes();
    let tail = if bytes.len() > 1 && bytes[1] == b':' && bytes[0].is_ascii_alphabetic() { &text[2..] } else { text };
    if tail.contains(':') {
        return no("alternate data streams are not allowed");
    }
    for part in tail.split(['\\', '/']) {
        if part != "." && part != ".." && part.ends_with(['.', ' ']) {
            return no("names ending in a dot or space are not allowed");
        }
        let stem = part.split('.').next().unwrap_or("").trim_end().to_lowercase();
        let numbered = |s: &str| ["com", "lpt"].iter().any(|d| s.strip_prefix(d).is_some_and(|n| n.chars().count() == 1 && "0123456789¹²³".contains(n)));
        if ["con", "prn", "aux", "nul", "conin$", "conout$"].contains(&stem.as_str()) || numbered(&stem) {
            return no("this name belongs to a device of Windows");
        }
    }
    Ok(())
}

/// The folders that file tools may use, for the model and the user. The home folder is shortened to ~.
pub fn allowed(s: &Settings) -> String {
    let home = home();
    let names: Vec<String> = s.roots.iter().map(|r| match r.strip_prefix(&home) {
        Ok(rest) if !rest.as_os_str().is_empty() => Path::new("~").join(rest).display().to_string(),
        _ => r.display().to_string(),
    }).collect();
    names.join(", ")
}

/// "Documents/x" means the allowed folder called Documents, unless the first allowed folder has a Documents in it.
fn from_a_root(text: &str, s: &Settings) -> PathBuf {
    let path = Path::new(text);
    let mut parts = path.components();
    let first = parts.next().map(|c| c.as_os_str().to_string_lossy().into_owned()).unwrap_or_else(|| ".".into());
    if s.roots[0].join(&first).symlink_metadata().is_err() {
        for root in &s.roots {
            if root.file_name().is_some_and(|n| n.to_string_lossy().to_lowercase() == first.to_lowercase()) {
                return root.join(parts.as_path());
            }
        }
    }
    s.roots[0].join(path)
}

/// The real place behind a path, following links, also when the end of it does not exist yet.
fn follow(path: &Path) -> Result<PathBuf, Blocked> {
    let mut now = PathBuf::new();
    for part in path.components() {
        match part {
            Component::Prefix(_) | Component::RootDir => now.push(part),
            Component::CurDir => {}
            Component::ParentDir => {
                now.pop();
            }
            Component::Normal(name) => {
                now.push(name);
                if now.symlink_metadata().is_ok() {
                    now = dunce::canonicalize(&now).map_err(|_| Blocked("this link leads nowhere".into()))?;
                }
            }
        }
    }
    Ok(now)
}

/// The real path for a tool, or why it may not use it.
pub fn resolve(raw: &str, s: &Settings, write: bool) -> Result<PathBuf, Blocked> {
    let raw = raw.trim().trim_matches('"');
    if raw.is_empty() || raw.contains('\0') {
        return no("empty or invalid path");
    }
    let text = match raw.strip_prefix('~') {
        Some(rest) if rest.is_empty() || rest.starts_with(['/', '\\']) => format!("{}{rest}", home().display()),
        _ => raw.to_owned(),
    };
    if cfg!(windows) {
        windows_tricks(&text)?;
    }
    let given = Path::new(&text);
    // On Windows, "\x" and "C:x" are neither whole nor relative paths. join() puts them onto the drive, and the check below decides.
    let whole = if given.is_absolute() { given.to_owned() } else { from_a_root(&text, s) };
    let path = follow(&whole)?;

    if !s.roots.iter().any(|r| inside(&path, &real(r))) {
        let name = text.trim_end_matches(['\\', '/']).rsplit(['\\', '/']).next().unwrap_or("").to_owned();
        let hint = if write && !name.trim_matches(['~', '.']).is_empty() { format!(". To put it into the first of these, give the path as: {name}") } else { String::new() };
        return no(format!("outside the folders Laxmana may use, which are: {}{hint}", allowed(s)));
    }
    if is_secret(&path) || is_secret(&whole) {
        return no("this looks like a secrets file");
    }
    if inside(&path, &real(&s.data_dir)) {
        return no("this is Laxmana's private data");
    }
    if write {
        if s.protected.iter().any(|p| inside(&path, &real(p))) {
            return no("this folder is protected from changes");
        }
        if runs_by_itself(&path, s) || runs_by_itself(&whole, s) {
            return no("programs run or trust this file by themselves, so the user has to change it");
        }
        if s.roots.iter().chain(&s.protected).chain([&s.data_dir]).any(|p| inside(&real(p), &path)) {
            return no("this folder contains protected folders");
        }
    }
    Ok(path)
}

// ---------------------------------------------------------------- secrets in text

fn re(pattern: &str) -> Regex {
    Regex::new(pattern).expect("a fixed pattern")
}

static KEYS: LazyLock<Vec<(Regex, &str)>> = LazyLock::new(|| {
    vec![
        (re(r"\b(?:nvapi-|sk-|sk_|tvly-|gsk_|csk-|gh[opsur]_|github_pat_|glpat-|npm_|pypi-|hf_|xox[abeprs]-|xapp-|AIza|AKIA|ASIA)[A-Za-z0-9_\-]{12,}"), "[REDACTED]"),
        (re(r"\b(?:SG|ya29)\.[A-Za-z0-9_\-.]{20,}"), "[REDACTED]"),
        (re(r"(^|[^A-Za-z0-9_\-])eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]+"), "${1}[REDACTED]"),
        (re(r"laxmana://pair\S*"), "[REDACTED]"),
        (re(r#"(://)[^\s/:@"'<>]{0,64}:[^\s/@"'<>]{1,200}@"#), "${1}[REDACTED]@"), // https://name:password@host
        (re(r"(?i)\bbearer\s{1,5}[A-Za-z0-9+/_\-.=~]{16,}"), "[REDACTED]"),
        (re(r#"(?i)\bauthorization["']?\s{0,5}[:=]\s{0,5}["']?(?:basic|bearer|token|digest)\s{1,5}[^\s"']{6,}"#), "[REDACTED]"),
    ]
});
static PRIVATE_KEY: LazyLock<Regex> = LazyLock::new(|| re(r"(?s)-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----.*?(?:-----END [A-Z ]{0,40}PRIVATE KEY-----|\z)"));
/// After a name like these comes a secret: up to the closing quote, or one word.
static ASSIGN: LazyLock<Regex> = LazyLock::new(|| {
    let names = r"(?:password|passwd|passphrase|sudo_pass|(?:api|private)[_-]?key|secret|(?:access|auth|session|refresh|bot)[_-]?token)[\w\-]{0,64}";
    let short = r"[_-]pass(?:[\d_\-][\w\-]{0,63})?|(?:^|[^A-Za-z])pwd[\w\-]{0,64}";
    re(&format!(r#"(?im)((?:{names}|{short})(?:["']?\s{{0,9}}[:=]\s{{0,9}}|>))(?:(["'])[^"'\n]{{1,500}}(["'])|(["']?)[^\s"',;<]+)"#))
});
static TOLD: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)\b((?:password|passphrase|passcode) is:? )(\S+)"));
const NOT_A_PASSWORD: &str = " not required wrong incorrect correct invalid set empty too an a the in at only also now needed optional stored saved hidden missing expired weak strong never always ";

/// Takes passwords and keys out of a text. Line breaks stay, so line numbers stay right.
pub fn redact(text: &str) -> String {
    let mut text = PRIVATE_KEY.replace_all(text, |m: &Captures| format!("[REDACTED]{}", "\n".repeat(m[0].matches('\n').count()))).into_owned();
    for (pattern, with) in KEYS.iter() {
        if pattern.is_match(&text) {
            text = pattern.replace_all(&text, *with).into_owned();
        }
    }
    let get = |m: &Captures, i: usize| m.get(i).map_or("", |x| x.as_str()).to_owned();
    let text = ASSIGN.replace_all(&text, |m: &Captures| format!("{}{}{}[REDACTED]{}", &m[1], get(m, 2), get(m, 4), get(m, 3)));
    TOLD.replace_all(&text, |m: &Captures| {
        let word: String = m[2].chars().take_while(|c| c.is_alphabetic()).collect::<String>().to_lowercase();
        if !word.is_empty() && NOT_A_PASSWORD.contains(&format!(" {word} ")) { m[0].to_owned() } else { format!("{}[REDACTED]", &m[1]) }
    }).into_owned()
}

static UNSEEN: LazyLock<Regex> = LazyLock::new(|| {
    // By Unicode, the second line has letters and symbols, but nobody can see them. U+FE0E and U+FE0F stay: normal emoji have them.
    re(r"[\p{Cc}\p{Cf}\p{Co}\p{Cn}\p{Zl}\p{Zp}--[\n\t]]|[\x{034F}\x{115F}\x{1160}\x{17B4}\x{17B5}\x{2800}\x{3164}\x{FFA0}\x{180B}-\x{180F}\x{FE00}-\x{FE0D}\x{E0100}-\x{E01EF}]")
});
static MANY_EMPTY: LazyLock<Regex> = LazyLock::new(|| re(r"\n(?:[^\S\n]*\n){5,}"));

/// Shows hidden and direction-changing characters, so that a card can't mislead. Many empty lines, which could push the rest out of
/// sight, become a note that counts them.
pub fn visible(text: &str) -> String {
    let text = UNSEEN.replace_all(text, |m: &Captures| m[0].chars().map(|c| format!("<U+{:04X}>", c as u32)).collect::<String>());
    MANY_EMPTY.replace_all(&text, |m: &Captures| format!("\n<{} empty lines>\n", m[0].matches('\n').count() - 1)).into_owned()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn place() -> (tempfile::TempDir, Settings) {
        let dir = tempfile::tempdir().unwrap();
        let base = dunce::canonicalize(dir.path()).unwrap();
        for d in ["Documents/sub", "Documents/Own/data", "Documents/LEO", "outside"] {
            std::fs::create_dir_all(base.join(d)).unwrap();
        }
        std::fs::write(base.join("outside/x.txt"), "x").unwrap();
        let s = Settings { roots: vec![base.join("Documents")], protected: vec![base.join("Documents/LEO")], data_dir: base.join("Documents/Own/data"), ..Default::default() };
        (dir, s)
    }

    #[test]
    fn only_the_allowed_folders() {
        let (_dir, s) = place();
        assert_eq!(resolve("notes.txt", &s, true).unwrap(), s.roots[0].join("notes.txt"));
        assert_eq!(resolve("Documents/a/b.txt", &s, true).unwrap(), s.roots[0].join("a").join("b.txt"));
        assert_eq!(resolve("sub/../new.txt", &s, false).unwrap(), s.roots[0].join("new.txt"));
        for bad in ["../outside/x.txt", "sub/../../outside/x.txt", "nothing/../../outside/x.txt", "~", "/", ""] {
            assert!(resolve(bad, &s, false).is_err(), "{bad}");
        }
        let far = s.roots[0].parent().unwrap().join("Documents-2/x.txt");
        assert!(resolve(&far.to_string_lossy(), &s, false).is_err(), "a folder whose name only starts the same");
        assert!(resolve("../outside/x.txt", &s, true).unwrap_err().0.ends_with("give the path as: x.txt"));
    }

    #[test]
    fn secrets_private_data_and_protected_folders() {
        let (_dir, s) = place();
        for bad in [".env", "sub/.env.local", "my passwords.txt", "sub/id_rsa", "server.pem", ".ssh/config", "Own/data/laxmana.db", "sudo_pass.txt"] {
            assert!(resolve(bad, &s, false).is_err(), "{bad}");
        }
        assert!(resolve("LEO/x.py", &s, false).is_ok());
        for bad in ["LEO/x.py", "LEO", ".", "Own", ".git/hooks/pre-commit", ".vscode/tasks.json", "a.lnk", "PowerShell/profile.ps1", "sub/Microsoft.PowerShell_profile.ps1"] {
            assert!(resolve(bad, &s, true).is_err(), "{bad}");
        }
        assert!(resolve("sub/PowerShell/notes.txt", &s, true).is_ok());
    }

    #[cfg(windows)]
    #[test]
    fn windows_has_its_own_tricks() {
        let (_dir, s) = place();
        for bad in [r"\\server\share\x", "//server/share", r"\\?\C:\Windows\win.ini", r"\\.\pipe\x", "a.txt:hidden", "a.txt.", "sub /a.txt", "nul", "CON.txt", "sub/com1.log",
                    "lpt\u{b9}.txt", "conin$", r"C:\Windows\win.ini", r"C:x.txt", r"\Windows\win.ini", "SUB/../../OUTSIDE/x.txt"] {
            assert!(resolve(bad, &s, false).is_err(), "{bad}");
        }
        assert!(resolve("console.txt", &s, true).is_ok());
        assert!(resolve(&s.roots[0].join("Notes.txt").to_string_lossy().to_uppercase(), &s, true).is_ok());
    }

    #[cfg(unix)]
    #[test]
    fn links_are_followed_before_the_check() {
        let (_dir, s) = place();
        let out = s.roots[0].parent().unwrap().join("outside");
        std::os::unix::fs::symlink(&out, s.roots[0].join("way")).unwrap();
        std::os::unix::fs::symlink(out.join("gone"), s.roots[0].join("nowhere")).unwrap();
        for bad in ["way/x.txt", "way/new.txt", "nowhere", "nowhere/x"] {
            assert!(resolve(bad, &s, true).is_err(), "{bad}");
        }
    }

    #[test]
    fn keys_and_passwords_leave_the_text() {
        let fake = |start: &str| format!("{start}{}", "Ab3".repeat(9));
        for (text, gone) in [
            (fake("key nvapi-"), "Ab3Ab3"), (fake("x tvly-dev-"), "Ab3Ab3"), (fake("ghp_"), "Ab3Ab3"), ("DB_PASSWORD=hunter22".into(), "hunter22"),
            (r#"{"password": "a b c", "x": 1}"#.into(), "a b c"), ("https://me:pa55@host/x".into(), "pa55"), ("PGPASS_pass: zzz9".into(), "zzz9"),
            ("the password is Tiger7!".into(), "Tiger7"), ("Authorization: Basic dXNlcjpwYXNz".into(), "dXNlcjpwYXNz"), ("<password>q1w2</password>".into(), "q1w2"),
            ("pwd=letmein".into(), "letmein"), ("laxmana://pair?u=x&c=ABC".into(), "ABC"),
        ] {
            let out = redact(&text);
            assert!(!out.contains(gone) && out.contains("[REDACTED]"), "{text} -> {out}");
        }
        for same in ["the password is required", "the password is not set.", "bypass = 3", "tokenizer: x", "my pass is late", "compass: north", "see https://a.b/c:d@e"] {
            assert_eq!(redact(same), same);
        }
        let key = "a\n-----BEGIN PRIVATE KEY-----\nabc\ndef\n-----END PRIVATE KEY-----\nb";
        assert_eq!(redact(key), "a\n[REDACTED]\n\n\n\nb");
        assert_eq!(redact(r#"{"password": "a b c", "x": 1}"#), r#"{"password": "[REDACTED]", "x": 1}"#);
    }

    #[test]
    fn redacting_much_text_stays_fast() {
        let start = std::time::Instant::now();
        redact(&"a_pass-".repeat(300_000));
        redact(&"://aaaa".repeat(200_000));
        assert!(start.elapsed().as_secs() < 20, "{:?}", start.elapsed());
    }

    #[test]
    fn nothing_hides_on_a_card() {
        assert_eq!(visible("a\u{202e}b\u{200b}c\u{3164}"), "a<U+202E>b<U+200B>c<U+3164>");
        assert_eq!(visible("తెలుగు ❤\u{fe0f}\n\tok"), "తెలుగు ❤\u{fe0f}\n\tok");
        assert_eq!(visible("a\n\n\n\n\n\n\n\nb"), "a\n<7 empty lines>\nb");
        assert_eq!(visible("a\r\u{1b}[31m"), "a<U+000D><U+001B>[31m");
    }

    #[test]
    fn stars_and_question_marks() {
        assert!(fits("report 2026.pdf", "*2026*.pdf") && fits("a.txt", "?.txt") && fits("", "*") && !fits("ab.txt", "?.txt") && fits("aab", "*ab"));
    }
}
