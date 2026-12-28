//! Phone access is opened and closed while Laxmana runs. Only on loopback here, so nothing is reachable from the network.

use std::net::Ipv4Addr;
use std::sync::Arc;
use std::time::Duration;

use laxmana::config::Settings;
use laxmana::server::{Laxmana, serve};
use reqwest::{Client, StatusCode};
use serde_json::{Value, json};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::time::{sleep, timeout};

const HERE: Ipv4Addr = Ipv4Addr::LOCALHOST;
const SOON: Duration = Duration::from_millis(40);

struct Place {
    dir: tempfile::TempDir,
    laxmana: Arc<Laxmana>,
    page: String,
    port: u16,
    laptop: Client,
    _end: tokio::sync::oneshot::Sender<()>,
}

fn free_port() -> u16 {
    std::net::TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port()
}

/// The phone app knows the certificate by its fingerprint and nothing else, so this one looks at the fingerprint too.
fn phone() -> Client {
    Client::builder().no_proxy().danger_accept_invalid_certs(true).tls_info(true).timeout(Duration::from_secs(20)).build().unwrap()
}

impl Place {
    /// `address` is the one this computer pretends to have on its network.
    async fn open(address: Option<Ipv4Addr>) -> Place {
        Place::again(tempfile::tempdir().unwrap(), address).await
    }

    async fn again(dir: tempfile::TempDir, address: Option<Ipv4Addr>) -> Place {
        let mut settings = Settings::load(&dir.path().join("data")).unwrap();
        if settings.lan_port == Settings::default().lan_port {
            settings.lan_port = free_port();
            settings.save(&["lan_port"]).unwrap();
        }
        let port = settings.lan_port;
        let laxmana = Laxmana::with(settings, env!("CARGO_BIN_EXE_fake-llama").into()).unwrap();
        laxmana.phones.pretend(address, SOON);
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let page = format!("http://{}", listener.local_addr().unwrap());
        let (_end, ends) = tokio::sync::oneshot::channel();
        tokio::spawn(serve(laxmana.clone(), listener, async { let _ = ends.await; }));
        Place { dir, laxmana, page, port, laptop: Client::builder().no_proxy().build().unwrap(), _end }
    }

    async fn ask(&self, method: &str, path: &str, body: Value) -> (u16, Value) {
        let mut r = self.laptop.request(method.parse().unwrap(), format!("{}{path}", self.page)).bearer_auth(&self.laxmana.token);
        if !body.is_null() {
            r = r.json(&body);
        }
        let r = r.send().await.unwrap();
        (r.status().as_u16(), r.json().await.unwrap())
    }

    async fn access(&self, on: bool, address: &str) -> (u16, Value) {
        self.ask("POST", "/api/phone", json!({"on": on, "address": address})).await
    }

    async fn url(&self) -> String {
        self.ask("GET", "/api/phone", Value::Null).await.1["url"].as_str().unwrap().to_owned()
    }

    /// Waits until the door is at this address. "" waits until it is closed.
    async fn until(&self, address: &str) {
        for _ in 0..200 {
            let url = self.url().await;
            if if address.is_empty() { url.is_empty() } else { url == format!("https://{address}:{}", self.port) } {
                return;
            }
            sleep(SOON).await;
        }
        panic!("the door is at {:?} and not at {address:?}", self.url().await);
    }
}

fn part(link: &Value, name: &str) -> String {
    url::Url::parse(link["link"].as_str().unwrap()).unwrap().query_pairs().find(|(k, _)| k == name).unwrap().1.into_owned()
}

#[tokio::test]
async fn on_and_off_from_the_page() {
    let p = Place::open(Some(HERE)).await;
    assert_eq!(p.ask("POST", "/api/pair/start", Value::Null).await.0, 409);
    let (code, on) = p.access(true, "").await;
    let url = format!("https://127.0.0.1:{}", p.port);
    assert_eq!((code, &on["on"], on["url"].as_str().unwrap()), (200, &json!(true), url.as_str()));
    let link = p.ask("POST", "/api/pair/start", Value::Null).await.1;
    assert_eq!(part(&link, "u"), url);

    let phone = phone();
    let r = phone.post(format!("{url}/api/pair")).json(&json!({"code": part(&link, "c"), "name": "Pixel"})).send().await.unwrap();
    let shown = r.extensions().get::<reqwest::tls::TlsInfo>().unwrap().peer_certificate().unwrap().to_vec();
    assert_eq!(laxmana::store::sha256(&shown), part(&link, "f"), "the phone accepts only this certificate");
    let token = r.json::<Value>().await.unwrap()["token"].as_str().unwrap().to_owned();
    let get = |path: &str| phone.get(format!("{url}{path}")).bearer_auth(&token).send();
    assert_eq!(get("/api/status").await.unwrap().json::<Value>().await.unwrap()["you"], json!({"name": "Pixel", "owner": false}));
    assert_eq!(get("/api/phone").await.unwrap().status(), StatusCode::FORBIDDEN);
    assert_eq!(phone.post(format!("{url}/api/phone")).bearer_auth(&token).json(&json!({"on": false})).send().await.unwrap().status(), StatusCode::FORBIDDEN);
    assert_eq!(phone.get(format!("{url}/")).header("Host", "evil.example.com").send().await.unwrap().status(), StatusCode::BAD_REQUEST);
    assert_eq!(p.access(true, "").await.1["on"], true, "turning it on twice changes nothing");

    let mut events = get("/api/events").await.unwrap(); // a phone is always connected, and must not hold the door open
    assert!(events.chunk().await.unwrap().unwrap().starts_with(b"event: ready"));
    let off = timeout(Duration::from_secs(5), p.access(false, "")).await.unwrap();
    assert_eq!((off.0, &off.1["on"], &off.1["url"]), (200, &json!(false), &json!("")));
    assert!(!matches!(timeout(Duration::from_secs(5), events.chunk()).await.unwrap(), Ok(Some(_))), "the phone is still connected");
    assert!(get("/api/status").await.is_err());
    assert_eq!(p.ask("GET", "/api/status", Value::Null).await.1["phone_access"], false);

    assert_eq!(p.access(true, "").await.0, 200);
    let link = p.ask("POST", "/api/pair/start", Value::Null).await.1;
    assert_eq!(part(&link, "f"), laxmana::store::sha256(&shown), "the phones know this certificate");
    assert_eq!(get("/api/status").await.unwrap().status(), StatusCode::OK, "a paired phone comes back");
    p.laxmana.phones.close(&p.laxmana).await;
    let saved = Settings::load(&p.dir.path().join("data")).unwrap();
    assert!(saved.phone_access && saved.phone_address.is_empty(), "it is on again after a restart");
}

#[cfg(not(target_os = "macos"))] // a Mac has only one loopback address
#[tokio::test]
async fn it_follows_this_computer_to_another_network() {
    let p = Place::open(Some(HERE)).await;
    p.access(true, "").await;
    p.laxmana.phones.pretend(Some(Ipv4Addr::new(127, 0, 0, 2)), SOON);
    p.until("127.0.0.2").await;
    let phone = phone();
    assert_eq!(phone.get(format!("{}/", p.url().await)).send().await.unwrap().status(), StatusCode::OK);
    assert!(phone.get(format!("https://127.0.0.1:{}/", p.port)).send().await.is_err(), "the old door is closed");
}

/// Somebody who picks the address of a VPN does not want to be found on the Wi-Fi of a hotel.
#[cfg(not(target_os = "macos"))]
#[tokio::test]
async fn an_address_that_was_picked_is_never_swapped_for_another_network() {
    let p = Place::open(Some(HERE)).await;
    let (code, on) = p.access(true, "127.0.0.2").await;
    assert_eq!((code, on["url"].as_str().unwrap()), (200, format!("https://127.0.0.2:{}", p.port).as_str()));
    let saved = Settings::load(&p.dir.path().join("data")).unwrap();
    assert_eq!((saved.phone_access, saved.phone_address.as_str()), (true, "127.0.0.2"));
    p.laxmana.phones.pretend(Some(Ipv4Addr::new(127, 0, 0, 3)), SOON);
    sleep(SOON * 6).await;
    p.until("127.0.0.2").await;

    // Not an address of this computer: at the start it waits for exactly this one.
    p.laxmana.phones.close(&p.laxmana).await;
    p.laxmana.phones.wait_for(&p.laxmana, "192.168.254.253").await;
    sleep(SOON * 6).await;
    p.until("").await;
    let (code, why) = p.access(true, "192.168.254.253").await;
    assert!(code == 409 && why["detail"].as_str().unwrap().contains("is not an address of this computer"), "{why}");
}

#[tokio::test]
async fn it_waits_for_a_network() {
    let p = Place::open(None).await;
    let (code, why) = p.access(true, "").await;
    assert_eq!((code, why["detail"].as_str().unwrap()), (409, "not connected to a network"));
    p.laxmana.phones.wait_for(&p.laxmana, "").await;
    p.until("").await;
    p.laxmana.phones.pretend(Some(HERE), SOON);
    p.until("127.0.0.1").await;
}

#[tokio::test]
async fn what_does_not_work_is_explained() {
    let p = Place::open(Some(HERE)).await;
    for bad in ["8.8.8.8", "0.0.0.0", "nonsense", "::1"] {
        let (code, why) = p.access(true, bad).await;
        assert!(code == 409 && why["detail"].as_str().unwrap().contains("private IPv4 address"), "{bad}: {why}");
    }
    let taken = std::net::TcpListener::bind((HERE, p.port)).unwrap();
    let (code, why) = p.access(true, "").await;
    assert!(code == 409 && why["detail"].as_str().unwrap().contains(&format!("Port {} is already in use", p.port)), "{why}");
    assert_eq!(p.ask("GET", "/api/phone", Value::Null).await.1["on"], false);
    drop(taken);
    assert_eq!(p.access(true, "").await.0, 200);
}

/// Anyone on the same network can connect. That must not stop the phones of the owner.
#[tokio::test]
async fn strangers_who_say_nothing_do_not_block_the_door() {
    let p = Place::open(Some(HERE)).await;
    p.access(true, "").await;
    let mut silent = vec![];
    for _ in 0..60 {
        silent.push(tokio::net::TcpStream::connect((HERE, p.port)).await.unwrap());
    }
    let mut noise = tokio::net::TcpStream::connect((HERE, p.port)).await.unwrap();
    noise.write_all(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n").await.unwrap(); // not encrypted
    let mut said = vec![];
    let _ = timeout(Duration::from_secs(5), noise.read_to_end(&mut said)).await.expect("it is not told to go");
    assert!(!said.starts_with(b"HTTP"), "it answers without encryption");
    let r = timeout(Duration::from_secs(5), phone().get(format!("https://127.0.0.1:{}/", p.port)).send()).await.expect("the phone waits for the silent ones").unwrap();
    assert_eq!(r.status(), StatusCode::OK);
}

/// What the Python version made. Phones that are paired know this certificate.
#[tokio::test]
#[ignore = "needs LAXMANA_TEST_PYTHON with cryptography"]
async fn the_certificate_of_the_python_version_works() {
    let python = std::env::var("LAXMANA_TEST_PYTHON").unwrap();
    let dir = tempfile::tempdir().unwrap();
    std::fs::create_dir_all(dir.path().join("data")).unwrap();
    let code = "import sys, pathlib; from laxmana.phones import certificate; print(certificate(pathlib.Path(sys.argv[1]))[2])";
    let out = std::process::Command::new(python).current_dir(concat!(env!("CARGO_MANIFEST_DIR"), "/..")).args(["-c", code]).arg(dir.path().join("data")).output().unwrap();
    let theirs = String::from_utf8(out.stdout).unwrap().trim().to_owned();
    assert_eq!(theirs.len(), 64, "{}", String::from_utf8_lossy(&out.stderr));
    let p = Place::again(dir, Some(HERE)).await;
    assert_eq!(p.access(true, "").await.0, 200);
    let r = phone().get(format!("https://127.0.0.1:{}/", p.port)).send().await.unwrap();
    assert_eq!(laxmana::store::sha256(r.extensions().get::<reqwest::tls::TlsInfo>().unwrap().peer_certificate().unwrap()), theirs);
}
