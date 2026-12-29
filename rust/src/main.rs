use std::path::{Path, PathBuf};
use std::sync::Arc;

use anyhow::{Context, Result, bail};
use laxmana::config::{Settings, usual_data_dir};
use laxmana::server::{Laxmana, serve};
use laxmana::updates::{HandOver, Updates, version_before};
use laxmana::{clock, tools};

const HELP: &str = "Laxmana, a personal assistant that runs on your computer.

laxmana serve [--data FOLDER] [--port NUMBER] [--open] [--lan [ADDRESS]]
    --lan: also allow paired phones, at this address or the likely one. The page can do this too, under Pair phone
laxmana import-keys FILE [--data FOLDER]
    copies the API keys of the known services from an old .env into the system's password store
laxmana --version";

struct Start {
    data: PathBuf,
    port: Option<u16>,
    open: bool,
    /// Phone access from the start: an address, or "" for the likely one.
    lan: Option<String>,
    /// Laxmana.exe or Laxmana.app started this (packaging/). They read what is printed: LINK, WAITING, UPDATE and ERROR.
    launcher: bool,
}

#[tokio::main]
async fn main() -> Result<()> {
    let mut args = std::env::args().skip(1).peekable();
    match args.next().as_deref() {
        Some("--version") => println!("Laxmana {}", env!("CARGO_PKG_VERSION")),
        Some("serve") => {
            let mut s = Start { data: usual_data_dir(), port: None, open: false, lan: None, launcher: false };
            while let Some(a) = args.next() {
                match a.as_str() {
                    "--data" => s.data = PathBuf::from(args.next().context("--data needs a folder")?),
                    "--port" => s.port = Some(args.next().and_then(|p| p.parse().ok()).context("--port needs a number")?),
                    "--open" => s.open = true,
                    "--lan" => s.lan = Some(args.next_if(|a| !a.starts_with("--")).unwrap_or_default()),
                    "--launcher" => s.launcher = true,
                    other => bail!("{other} is not known.\n\n{HELP}"),
                }
            }
            if s.launcher {
                log_to(&s.data);
            }
            let launcher = s.launcher;
            if let Err(e) = run(s).await {
                if launcher {
                    println!("ERROR {}", format!("{e:#}").replace('\n', " "));
                }
                return Err(e);
            }
        }
        Some("import-keys") => {
            let file = args.next().context("import-keys needs the .env file")?;
            let data = match (args.next().as_deref(), args.next()) {
                (None, _) => usual_data_dir(),
                (Some("--data"), Some(folder)) => PathBuf::from(folder),
                _ => bail!("{HELP}"),
            };
            let text = String::from_utf8_lossy(&std::fs::read(&file).with_context(|| format!("{file} can't be read"))?).into_owned();
            let names = laxmana::services::import(&mut Settings::load(&data)?, &text).map_err(anyhow::Error::msg)?;
            println!("Saved to the system's password store: {}", if names.is_empty() { "nothing found".into() } else { names.join(", ") });
        }
        _ => println!("{HELP}"),
    }
    Ok(())
}

/// The installed app has no window for messages. They go to a file, next to the one from the time before.
fn log_to(folder: &Path) {
    let log = folder.join("laxmana.log");
    let _ = std::fs::create_dir_all(folder);
    let _ = std::fs::rename(&log, folder.join("laxmana.old.log"));
    let Ok(file) = std::fs::File::create(log) else { return };
    #[cfg(windows)]
    {
        use std::os::windows::io::IntoRawHandle;
        use windows::Win32::System::Console::{STD_ERROR_HANDLE, SetStdHandle};
        let _ = unsafe { SetStdHandle(STD_ERROR_HANDLE, windows::Win32::Foundation::HANDLE(file.into_raw_handle())) }; // open until the end
    }
    #[cfg(unix)]
    {
        use std::os::fd::AsRawFd;
        unsafe { libc::dup2(file.as_raw_fd(), 2) };
    }
    std::panic::set_hook(Box::new(|p| eprintln!("{p}")));
}

/// Laxmana.exe and Laxmana.app hold our input open. It ends when they want us to stop, and also if they crash.
async fn stopped(launcher: bool) {
    let (told, end) = tokio::sync::oneshot::channel::<()>();
    if launcher {
        std::thread::spawn(move || {
            let _ = std::io::copy(&mut std::io::stdin(), &mut std::io::sink());
            let _ = told.send(());
        });
    } else {
        std::mem::forget(told);
    }
    #[cfg(unix)]
    let ended = async {
        match tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()) {
            Ok(mut s) => { s.recv().await; }
            Err(_) => std::future::pending().await,
        }
    };
    #[cfg(not(unix))]
    let ended = std::future::pending::<()>();
    tokio::select! {
        _ = end => {}
        _ = tokio::signal::ctrl_c() => {}
        () = ended => {}
    }
}

/// They say it when a request waits, because their window may be closed.
async fn tell_launcher(laxmana: Arc<Laxmana>) {
    let (mut events, mut said) = (laxmana.assistant.bus.listen(false), 0);
    loop {
        if events.recv().await.is_none() { // too slow once, or Laxmana stops
            events = laxmana.assistant.bus.listen(false);
        }
        let now = laxmana.assistant.gate.open_requests().len();
        if now != said {
            said = now;
            println!("WAITING {now}");
        }
    }
}

async fn run(s: Start) -> Result<()> {
    let mut settings = Settings::load(&s.data)?;
    if s.launcher { // the installed one takes the place of the Python version, also for the phones that were paired with it
        let usual = Settings::default();
        settings.port = if settings.port == usual.port { 47800 } else { settings.port };
        settings.lan_port = if settings.lan_port == usual.lan_port { 47801 } else { settings.lan_port };
    }
    settings.port = s.port.unwrap_or(settings.port);
    let (port, data, look) = (settings.port, settings.data_dir.clone(), settings.check_updates);
    // Before anything is printed, so that a second Laxmana never says that it is running.
    let other = if s.launcher { format!("set port in {}", data.join("config.json").display()) } else { format!("add --port {}", port.saturating_add(10)) };
    let listener = tokio::net::TcpListener::bind(("127.0.0.1", port)).await
        .with_context(|| format!("Port {port} can't be used. If Laxmana is already running, use its page. To use another port, {other}"))?;
    let used = data.join("laxmana.db").exists();
    let laxmana = Laxmana::open(settings)?;
    let hand_over = s.launcher.then(|| {
        let engine = laxmana.engine.clone();
        let f: HandOver = Box::new(move |path| {
            let engine = engine.clone();
            Box::pin(async move {
                engine.stop().await; // a program that runs can't be replaced
                println!("UPDATE {}", path.display());
            })
        });
        f
    });
    let updates = Updates::new(data.join("updates"), version_before(&data.join("version.txt"), used), look, laxmana.assistant.bus.clone(), hand_over);
    let _ = laxmana.updates.set(updates.clone());
    let link = format!("http://127.0.0.1:{port}/#{}", laxmana.token);
    println!("Laxmana is running. Open this link on this computer, and keep it private:\n  {link}");
    if s.launcher {
        println!("LINK {link}");
    }
    let mut background = vec![tokio::spawn(clock::run(laxmana.assistant.clone())), tokio::spawn(updates.run())];
    if s.launcher {
        background.push(tokio::spawn(tell_launcher(laxmana.clone())));
    }
    if let Some(address) = &s.lan {
        laxmana.phones.open(&laxmana, address).await.map_err(|e| anyhow::anyhow!("Phone access is not possible: {e}"))?;
        laxmana.phones.follow(&laxmana);
        println!("Phone access: {}", phone_url(&laxmana));
    } else {
        let l = laxmana.clone();
        background.push(tokio::spawn(async move { println!("Phone access: {}", start_phones(&l).await) }));
    }
    if s.open && let Err(why) = tools::apps::open_link(&link) {
        println!("No browser could be started ({why}), so open the link yourself.");
    }
    serve(laxmana.clone(), listener, stopped(s.launcher)).await?;
    background.iter().for_each(|t| t.abort());
    laxmana.phones.close(&laxmana).await;
    laxmana.engine.stop().await; // gives the memory back
    Ok(())
}
fn phone_url(laxmana: &Laxmana) -> String {
    laxmana.lan.read().unwrap_or_else(|e| e.into_inner()).as_ref().map(|l| l.url.clone()).unwrap_or_default()
}

/// If it was on the last time. Without a network it waits for one.
async fn start_phones(laxmana: &Arc<Laxmana>) -> String {
    let settings = laxmana.assistant.gate.world.settings();
    if !settings.phone_access {
        return "off".into();
    }
    match laxmana.phones.open(laxmana, &settings.phone_address).await {
        Ok(_) => {
            laxmana.phones.follow(laxmana);
            phone_url(laxmana)
        }
        Err(why) => {
            laxmana.phones.wait_for(laxmana, &settings.phone_address).await;
            format!("not possible now ({why}). It starts when that changes")
        }
    }
}
