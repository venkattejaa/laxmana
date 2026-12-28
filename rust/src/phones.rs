//! Phone access: an encrypted door on this computer's own network. Off until the user opens it, and closed again at any time.
//!
//! The phone trusts one certificate, whose fingerprint is in the QR code, and gets in only with a token from pairing.

use std::io::ErrorKind;
use std::net::{IpAddr, Ipv4Addr, SocketAddr, TcpListener, UdpSocket};
use std::path::Path;
use std::sync::{Arc, Mutex, Weak};
use std::time::Duration;

use axum::Router;
use axum::extract::ConnectInfo;
use hyper::service::Service;
use hyper_util::rt::{TokioIo, TokioTimer};
use hyper_util::service::TowerToHyperService;
use rustls::pki_types::pem::PemObject;
use rustls::pki_types::{CertificateDer, PrivateKeyDer};
use serde_json::json;
use tokio::task::{JoinHandle, JoinSet};
use tokio::time::{sleep, timeout};
use tokio_rustls::TlsAcceptor;

use crate::server::{Lan, Laxmana, router};
use crate::store::sha256;

/// Between two looks at this computer's address.
const LOOK_EVERY: Duration = Duration::from_secs(20);
/// Strangers on the same network can connect too, so connections are few, and each has to say what it wants soon.
const AT_ONCE: usize = 100;
const HANDSHAKE: Duration = Duration::from_secs(10);
const HEAD: Duration = Duration::from_secs(30);

/// This computer's address on its main network. Connecting a UDP socket sends nothing.
fn main_address() -> Option<Ipv4Addr> {
    let s = UdpSocket::bind("0.0.0.0:0").ok()?;
    s.connect("192.0.2.1:9").ok()?;
    match s.local_addr().ok()?.ip() {
        IpAddr::V4(ip) => private(ip).then_some(ip),
        IpAddr::V6(_) => None,
    }
}

/// Addresses of a home or office network, and those of Tailscale.
fn private(ip: Ipv4Addr) -> bool {
    let o = ip.octets();
    ip.is_private() || (o[0] == 100 && o[1] & 0xc0 == 64)
}

/// The name this computer has on its own network. The phone tries it when the address has changed.
fn local_name() -> String {
    let name = sysinfo::System::host_name().unwrap_or_default().split('.').next().unwrap_or_default().to_lowercase();
    let good = (1..=63).contains(&name.len()) && !name.starts_with('-') && !name.ends_with('-') && name.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-');
    if good { name + ".local" } else { String::new() }
}

/// Whether this computer has this address now.
fn is_here(ip: Ipv4Addr) -> bool {
    TcpListener::bind((ip, 0)).is_ok()
}

/// Creates the certificate once, because the phones know its fingerprint. The files are those of the Python version.
fn certificate(folder: &Path) -> Result<(CertificateDer<'static>, PrivateKeyDer<'static>, String), String> {
    let (crt, key) = (folder.join("tls.crt"), folder.join("tls.key"));
    if !(crt.exists() && key.exists()) {
        make_certificate(&crt, &key).map_err(|e| format!("the certificate for phones could not be made: {e}"))?;
    }
    let broken = |e: rustls::pki_types::pem::Error| format!("the certificate for phones can't be read ({e}). Delete tls.crt and tls.key in {}, and pair your phones again", folder.display());
    let (c, k) = (CertificateDer::from_pem_file(&crt).map_err(broken)?, PrivateKeyDer::from_pem_file(&key).map_err(broken)?);
    let fingerprint = sha256(&c);
    Ok((c, k, fingerprint))
}

fn make_certificate(crt: &Path, key: &Path) -> anyhow::Result<()> {
    use std::io::Write;
    let pair = rcgen::KeyPair::generate_for(&rcgen::PKCS_ECDSA_P256_SHA256)?;
    let mut about = rcgen::CertificateParams::new(vec![])?;
    about.distinguished_name = rcgen::DistinguishedName::new();
    about.distinguished_name.push(rcgen::DnType::CommonName, "Laxmana");
    let year = chrono::Datelike::year(&chrono::Local::now());
    (about.not_before, about.not_after) = (rcgen::date_time_ymd(year - 1, 1, 1), rcgen::date_time_ymd(year + 10, 1, 1));
    let cert = about.self_signed(&pair)?;
    let mut file = std::fs::OpenOptions::new();
    file.write(true).create(true).truncate(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut file, 0o600);
    file.open(key)?.write_all(pair.serialize_pem().as_bytes())?;
    std::fs::write(crt, cert.pem())?;
    Ok(())
}

struct Door {
    address: Ipv4Addr,
    task: JoinHandle<()>,
}

#[derive(Default)]
struct State {
    door: Option<Door>,
    /// An address the user picked instead of the likely one. Never swapped for another network.
    fixed: Option<Ipv4Addr>,
}

#[derive(Default)]
pub struct Phones {
    state: tokio::sync::Mutex<State>,
    following: Mutex<Option<JoinHandle<()>>>,
    /// For tests: the address this computer pretends to have (none: no network), and how often to look.
    pretends: Mutex<Option<(Option<Ipv4Addr>, Duration)>>,
}

impl Phones {
    /// Tests stay on this computer itself, where nothing is reachable from the network.
    pub fn pretend(&self, address: Option<Ipv4Addr>, every: Duration) {
        *lock(&self.pretends) = Some((address, every));
    }

    fn likely(&self) -> Option<Ipv4Addr> {
        match *lock(&self.pretends) {
            Some((address, _)) => address,
            None => main_address(),
        }
    }

    fn allowed(&self, ip: Ipv4Addr) -> bool {
        private(ip) || ip.is_loopback() && lock(&self.pretends).is_some()
    }

    /// Every address of this computer that a phone could use, the likely one first.
    pub fn addresses(&self) -> Vec<serde_json::Value> {
        let likely = self.likely();
        let mut found: Vec<(Ipv4Addr, String)> = vec![];
        for (name, about) in &sysinfo::Networks::new_with_refreshed_list() {
            found.extend(about.ip_networks().iter().filter_map(|n| match n.addr {
                IpAddr::V4(ip) if private(ip) => Some((ip, name.clone())),
                _ => None,
            }));
        }
        found.sort_by_key(|(ip, name)| (Some(*ip) != likely, name.clone(), *ip));
        found.dedup();
        found.iter().map(|(ip, name)| json!({"address": ip.to_string(), "name": name})).collect()
    }

    /// Opens the door at this address, or at the likely one (""). Gives the picked address to remember, or "".
    pub async fn open(&self, s: &Arc<Laxmana>, address: &str) -> Result<String, String> {
        let likely = self.likely();
        let picked = match address {
            "" => None,
            text => Some(text.parse::<Ipv4Addr>().ok().filter(|ip| self.allowed(*ip)).ok_or("use this laptop's own private IPv4 address, such as 192.168.1.20")?),
        };
        let mut state = self.state.lock().await;
        let to = picked.or(likely).ok_or("not connected to a network");
        let fixed = picked.filter(|p| Some(*p) != likely);
        let opened = match to {
            Ok(to) => self.open_at(s, &mut state, to).await,
            Err(e) => Err(e.into()),
        };
        if opened.is_ok() || state.door.is_none() {
            state.fixed = fixed; // else the old door is still open
        }
        opened.map(|()| fixed.map(|f| f.to_string()).unwrap_or_default())
    }

    async fn open_at(&self, s: &Arc<Laxmana>, state: &mut State, to: Ipv4Addr) -> Result<(), String> {
        if state.door.as_ref().is_some_and(|d| d.address == to && !d.task.is_finished()) {
            return Ok(());
        }
        let settings = s.assistant.gate.world.settings();
        let port = settings.lan_port;
        let (cert, key, fingerprint) = tokio::task::spawn_blocking(move || certificate(&settings.data_dir)).await.map_err(|e| e.to_string())??;
        #[allow(deprecated)] // "no post-quantum algorithms". The other choice needs a C toolchain with an assembler on every system
        let crypto = rustls::crypto::ring::default_provider();
        let tls = rustls::ServerConfig::builder_with_provider(Arc::new(crypto)).with_safe_default_protocol_versions()
            .and_then(|b| b.with_no_client_auth().with_single_cert(vec![cert], key)).map_err(|e| format!("the certificate for phones can't be used: {e}"))?;
        // The new one first. If that fails, the old one stays.
        let listener = tokio::net::TcpListener::bind((to, port)).await.map_err(|e| match e.kind() {
            ErrorKind::AddrNotAvailable => format!("{to} is not an address of this computer now"),
            ErrorKind::AddrInUse => format!("Port {port} is already in use. If another Laxmana is running, stop it first. To use another port, set lan_port in config.json"),
            _ => format!("Can't use port {port}: {e}"),
        })?;
        let port = listener.local_addr().map_or(port, |a| a.port());
        self.shut(s, state).await;
        let name = local_name();
        s.hosts.write().unwrap_or_else(|e| e.into_inner()).extend([to.to_string(), name.clone()].into_iter().filter(|h| !h.is_empty()));
        let task = tokio::spawn(answer(router(s.clone()), listener, TlsAcceptor::from(Arc::new(tls))));
        state.door = Some(Door { address: to, task });
        *s.lan.write().unwrap_or_else(|e| e.into_inner()) = Some(Lan { url: format!("https://{to}:{port}"), fingerprint, name });
        Ok(())
    }

    async fn shut(&self, s: &Laxmana, state: &mut State) {
        let Some(door) = state.door.take() else { return };
        *s.lan.write().unwrap_or_else(|e| e.into_inner()) = None;
        door.task.abort(); // and with it every connection that came in through it
        let _ = door.task.await;
        let (address, name) = (door.address.to_string(), local_name());
        s.hosts.write().unwrap_or_else(|e| e.into_inner()).retain(|h| h == "127.0.0.1" || h == "localhost" || (*h != address && *h != name));
    }

    /// From now on, moves the door when this computer gets another address, for example on another Wi-Fi. A door at an address the user
    /// picked, such as the one of a VPN, only waits until that address is there again.
    pub fn follow(&self, s: &Arc<Laxmana>) {
        let mut following = lock(&self.following);
        if following.is_none() {
            *following = Some(tokio::spawn(follow(Arc::downgrade(s))));
        }
    }

    /// Waits for this address when the program starts, even if it is not there yet.
    pub async fn wait_for(&self, s: &Arc<Laxmana>, address: &str) {
        self.state.lock().await.fixed = address.parse().ok();
        self.follow(s);
    }

    pub async fn close(&self, s: &Laxmana) {
        let following = lock(&self.following).take();
        if let Some(f) = following {
            f.abort();
            let _ = f.await;
        }
        let mut state = self.state.lock().await;
        state.fixed = None;
        self.shut(s, &mut state).await;
    }
}

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

async fn follow(s: Weak<Laxmana>) {
    loop {
        let every = match s.upgrade() {
            Some(s) => lock(&s.phones.pretends).map_or(LOOK_EVERY, |(_, every)| every),
            None => return,
        };
        sleep(every).await;
        let Some(s) = s.upgrade() else { return };
        let mut state = s.phones.state.lock().await;
        let now = state.fixed.or_else(|| s.phones.likely()).filter(|ip| is_here(*ip) && s.phones.allowed(*ip));
        let before = state.door.as_ref().map(|d| d.address);
        match now {
            None if before.is_some_and(|b| !is_here(b)) => s.phones.shut(&s, &mut state).await, // or it would stay deaf when the address comes back
            Some(now) if before != Some(now) && s.phones.open_at(&s, &mut state, now).await.is_ok() && before.is_some() => {
                s.assistant.bus.send(json!({"type": "notice", "detail": format!("This laptop now has the address {now} on its network. A phone that can't find it has to be paired again.")}));
            }
            _ => {}
        }
    }
}

/// Answers everyone who connects, until this task is ended.
async fn answer(app: Router, listener: tokio::net::TcpListener, tls: TlsAcceptor) {
    let mut open = JoinSet::new(); // ends all of them when it is dropped
    loop {
        while open.try_join_next().is_some() {}
        if open.len() >= AT_ONCE {
            open.join_next().await;
            continue;
        }
        match listener.accept().await {
            Ok((stream, from)) => {
                let _ = stream.set_nodelay(true);
                open.spawn(one(app.clone(), stream, from, tls.clone()));
            }
            Err(_) => sleep(Duration::from_millis(200)).await, // such as too many open files
        }
    }
}

async fn one(app: Router, stream: tokio::net::TcpStream, from: SocketAddr, tls: TlsAcceptor) {
    let Ok(Ok(stream)) = timeout(HANDSHAKE, tls.accept(stream)).await else { return };
    let app = TowerToHyperService::new(app);
    let each = hyper::service::service_fn(move |mut request: hyper::Request<hyper::body::Incoming>| {
        request.extensions_mut().insert(ConnectInfo(from));
        app.call(request)
    });
    let _ = hyper::server::conn::http1::Builder::new().timer(TokioTimer::new()).header_read_timeout(HEAD).max_buf_size(64 * 1024).serve_connection(TokioIo::new(stream), each).await;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_addresses_of_this_computers_own_network() {
        for (ip, good) in [("192.168.1.20", true), ("10.1.2.3", true), ("172.16.0.9", true), ("100.101.102.103", true), ("0.0.0.0", false), ("127.0.0.1", false), ("8.8.8.8", false), ("169.254.1.1", false), ("100.128.0.1", false)] {
            assert_eq!(private(ip.parse().unwrap()), good, "{ip}");
        }
        let name = local_name();
        assert!(name.is_empty() || name.ends_with(".local") && name.len() > 6);
        for a in Phones::default().addresses() {
            assert!(private(a["address"].as_str().unwrap().parse().unwrap()) && !a["name"].as_str().unwrap().is_empty());
        }
    }

    #[test]
    fn the_certificate_stays_the_same() {
        let dir = tempfile::tempdir().unwrap();
        let first = certificate(dir.path()).unwrap().2;
        assert_eq!((first.len(), &certificate(dir.path()).unwrap().2), (64, &first));
        #[cfg(unix)]
        assert_eq!(std::os::unix::fs::PermissionsExt::mode(&std::fs::metadata(dir.path().join("tls.key")).unwrap().permissions()) & 0o777, 0o600);
        std::fs::write(dir.path().join("tls.key"), "nonsense").unwrap();
        assert!(certificate(dir.path()).unwrap_err().contains("pair your phones again"));
    }
}
