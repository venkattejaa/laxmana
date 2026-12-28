use std::path::PathBuf;
use std::sync::Arc;

use anyhow::{Context, Result, bail};
use laxmana::config::{Settings, usual_data_dir};
use laxmana::server::{Laxmana, serve};
use laxmana::{clock, tools};

const HELP: &str = "Laxmana, a personal assistant that runs on your computer.

laxmana serve [--data FOLDER] [--port NUMBER] [--open]
laxmana --version";

#[tokio::main]
async fn main() -> Result<()> {
    let mut args = std::env::args().skip(1);
    match args.next().as_deref() {
        Some("--version") => println!("Laxmana {}", env!("CARGO_PKG_VERSION")),
        Some("serve") => {
            let (mut data, mut port, mut open) = (usual_data_dir(), None, false);
            while let Some(a) = args.next() {
                match a.as_str() {
                    "--data" => data = PathBuf::from(args.next().context("--data needs a folder")?),
                    "--port" => port = Some(args.next().and_then(|p| p.parse().ok()).context("--port needs a number")?),
                    "--open" => open = true,
                    other => bail!("{other} is not known.\n\n{HELP}"),
                }
            }
            run(Settings::load(&data)?, port, open).await?;
        }
        _ => println!("{HELP}"),
    }
    Ok(())
}

async fn run(mut settings: Settings, port: Option<u16>, open: bool) -> Result<()> {
    settings.port = port.unwrap_or(settings.port);
    let port = settings.port;
    // Before anything is printed, so that a second Laxmana never says that it is running.
    let listener = tokio::net::TcpListener::bind(("127.0.0.1", port)).await
        .with_context(|| format!("Port {port} can't be used. If Laxmana is already running, use its page. To use another port, add --port {}", port.saturating_add(10)))?;
    let laxmana = Laxmana::open(settings)?;
    let link = format!("http://127.0.0.1:{port}/#{}", laxmana.token);
    println!("Laxmana is running. Open this link on this computer, and keep it private:\n  {link}");
    println!("Phone access: {}", start_phones(&laxmana).await);
    let reminders = tokio::spawn(clock::run(laxmana.assistant.clone()));
    if open && let Err(why) = tools::apps::open_link(&link) {
        println!("No browser could be started ({why}), so open the link yourself.");
    }
    serve(laxmana.clone(), listener, async {
        let _ = tokio::signal::ctrl_c().await;
    }).await?;
    reminders.abort();
    laxmana.phones.close(&laxmana).await;
    laxmana.engine.stop().await; // gives the memory back
    Ok(())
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
            laxmana.lan.read().unwrap_or_else(|e| e.into_inner()).as_ref().map(|l| l.url.clone()).unwrap_or_default()
        }
        Err(why) => {
            laxmana.phones.wait_for(laxmana, &settings.phone_address).await;
            format!("not possible now ({why}). It starts when that changes")
        }
    }
}
