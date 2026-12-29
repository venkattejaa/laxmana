//! The internet: search, read a page, open a link. Reading never reaches this computer or the home network.

use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr};
use std::sync::Arc;
use std::time::Duration;

use futures_util::{FutureExt, StreamExt};
use serde_json::{Value, json};
use url::{Host, Url};

use super::{Job, Kind, Outcome, Plan, Planned, Step, Tool, apps, did, may, needs, pages, search};

const BIGGEST: usize = 3_000_000;
const PART: usize = 9_000;
const MOST_SEARCHES: usize = 4;
const MORE_PAGES: usize = 3;

pub fn tools() -> Vec<Tool> {
    vec![
        Tool { name: "web_search", kind: Kind::Web, about: "Search the internet. The results have text from the pages.", params: vec![needs("query", "what to search for, in a few words. For several searches, one per line", 600)],
               asks: true, changes: false, outside: true, note: "", plan: Step::Here(plan_search), run: Step::Waits(|j, e| run_search(j, e).boxed()) },
        Tool { name: "read_web_page", kind: Kind::Web, about: "Read a web page as text.", params: vec![needs("url", "the address", 2000), may("find", "what to look for in a long page", 200), may("part", "2, 3 … to go on in a long page, or: site, for a few more pages of the same website", 5)],
               asks: true, changes: false, outside: true, note: "", plan: Step::Here(plan_read), run: Step::Waits(|j, e| run_read(j, e).boxed()) },
        Tool { name: "open_url", kind: Kind::Web, about: "Open a web page in the user's browser, for the user to see.", params: vec![needs("url", "the address", 2000)],
               asks: true, changes: false, outside: false, note: "", plan: Step::Here(plan_open), run: Step::Here(run_open) },
        Tool { name: "play_media", kind: Kind::Web, about: "Play a song or a video: opens the first result on YouTube.", params: vec![needs("search", "the song or video", 200)],
               asks: true, changes: false, outside: false, note: "Opens the first YouTube result, whatever it is.", plan: Step::Here(super::as_given), run: Step::Waits(|j, e| run_play(j, e).boxed()) },
    ]
}

// ---------------------------------------------------------------- search

fn plan_search(job: &Job, _: &Value) -> Planned {
    let mut queries: Vec<String> = vec![];
    for line in job.arg("query").lines() {
        let line = line.trim().trim_start_matches(['-', '*', '•']).trim().to_owned();
        if !line.is_empty() && !queries.iter().any(|q| q.eq_ignore_ascii_case(&line)) {
            queries.push(line);
        }
    }
    queries.truncate(MOST_SEARCHES);
    if queries.is_empty() {
        return Err("query is empty".into());
    }
    if queries.iter().any(|q| job.world.hide(q) != *q) {
        return Err("there is a password or key in the search words. Leave it out".into());
    }
    let shown = if let [one] = &queries[..] { one.clone() } else { queries.iter().enumerate().map(|(i, q)| format!("{}. {q}", i + 1)).collect::<Vec<_>>().join("\n") };
    Ok(Plan::new(json!(queries)).show("search for", shown).show("goes to", search::goes_to(key().is_some())))
}

fn key() -> Option<String> {
    crate::vault::read("TAVILY_API_KEY")
}

async fn run_search(job: Arc<Job>, exact: Value) -> Outcome {
    let queries: Vec<String> = serde_json::from_value(exact).map_err(|e| e.to_string())?;
    let most = if queries.len() > 1 { 9 } else { 6 };
    let found = search::all(&queries, "", key().as_deref(), most).await?;
    let about = format!("{}\n{}", queries.join(" "), job.world.goal(&job.session));
    job.world.found.lock().unwrap_or_else(|e| e.into_inner()).entry(job.session.clone()).or_default().extend(found.iter().map(|f| f.url.clone()));
    let results: Vec<Value> = found.iter().enumerate().map(|(i, f)| json!({"n": i + 1, "title": f.title, "url": f.url, "text": pages::passages(&f.text, &about, 1600)})).collect();
    Ok(json!({"results": results, "note": "Answer from these results. Write [1] or [2] after what you take from a result. If they are not enough, read one of the pages."}).into())
}

// ---------------------------------------------------------------- reading a page

fn address(raw: &str) -> Result<Url, String> {
    let bad = || "url must be a normal web address, like https://example.org/page".to_owned();
    let raw = raw.trim();
    let whole = if raw.contains("://") { raw.to_owned() } else { format!("https://{raw}") };
    if whole.contains(|c: char| c.is_whitespace() || c.is_control() || c == '\\') {
        return Err(bad());
    }
    let u = Url::parse(&whole).map_err(|_| bad())?;
    let ok = matches!(u.scheme(), "http" | "https") && u.username().is_empty() && u.password().is_none() && matches!(u.port(), None | Some(80 | 443)) && u.host_str().is_some_and(|h| h.contains(['.', ':']));
    if ok { Ok(u) } else { Err(bad()) }
}

fn plan_read(job: &Job, _: &Value) -> Planned {
    let mut url = address(job.arg("url"))?;
    url.set_fragment(None);
    let part = match job.arg("part") {
        "" | "site" => 1,
        n => n.trim().parse::<usize>().ok().filter(|n| *n > 0).ok_or("part must be a number")?,
    };
    if job.world.hide(url.as_str()) != url.as_str() {
        return Err("there is a password or key in this address".into());
    }
    let known = job.world.was_found(&job.session, url.as_str()) || job.world.was_found(&job.session, job.arg("url").trim());
    let site = job.arg("part") == "site";
    let plan = Plan::new(json!({"url": url.as_str(), "find": job.arg("find"), "part": part, "site": site})).show("url", url.as_str()).asks(!known || site);
    Ok(if site { plan.show("also reads", format!("up to {MORE_PAGES} pages of the same website that it links to")) } else { plan })
}

/// The pages of the same website that most likely say more about a question.
fn best_of_site(page: &pages::Page, question: &str) -> Vec<String> {
    const USEFUL: &[&str] = &["about", "product", "shop", "store", "pric", "plan", "service", "solution", "feature", "business", "company", "team", "work", "course", "lesson", "project", "faq", "customer"];
    const USELESS: &[&str] = &["privacy", "terms", "legal", "cookie", "login", "logout", "signin", "sign-in", "signup", "sign-up", "register", "account", "admin", "staff", "cart", "checkout", "unsubscribe", "delete", "credits", "license", "wp-"];
    let Some(home) = page.links.first().and_then(|l| Url::parse(l).ok()) else { return vec![] };
    let asked: Vec<String> = question.to_lowercase().split(|c: char| !c.is_alphanumeric()).filter(|w| w.chars().count() > 3).map(|w| w.trim_end_matches('s').to_owned()).collect();
    let mut found: Vec<(usize, String)> = vec![];
    for link in page.menu.iter().chain(&page.links[1..]) {
        let Ok(mut u) = Url::parse(link) else { continue };
        u.set_fragment(None);
        let path = u.path().to_lowercase();
        let end = path.rsplit('/').next().unwrap_or_default();
        let a_file = end.rsplit_once('.').is_some_and(|(_, e)| !matches!(e, "html" | "htm" | "php" | "aspx"));
        // Nothing with a query: such an address can do something, and is seldom a page to read.
        if !same_site(&u, &home) || u.scheme() != home.scheme() || address(u.as_str()).is_err() || u.query().is_some() || u.path() == home.path() || path == "/" || a_file || USELESS.iter().any(|w| path.contains(w)) || found.iter().any(|f| f.1 == u.as_str()) {
            continue;
        }
        let points = 4 * asked.iter().filter(|w| path.contains(w.as_str())).count() + 2 * usize::from(USEFUL.iter().any(|w| path.contains(w))) + usize::from(path.trim_matches('/').matches('/').count() == 0);
        found.push((points, u.into()));
    }
    found.sort_by_key(|f| std::cmp::Reverse(f.0)); // those with the same points stay in the order of the page
    found.into_iter().take(MORE_PAGES).map(|f| f.1).collect()
}

async fn run_read(job: Arc<Job>, exact: Value) -> Outcome {
    let (url, find, part) = (exact["url"].as_str().unwrap_or_default(), exact["find"].as_str().unwrap_or_default(), exact["part"].as_u64().unwrap_or(1) as usize);
    let page = fetch(url).await?;
    if page.text.trim().is_empty() {
        return Err("this page has no text without a browser. open_url shows it to the user".into());
    }
    let n = page.text.chars().count();
    let parts = n.div_ceil(PART);
    let mut out = json!({"url": page.links.first(), "title": page.title});
    if part == 1 && parts > 1 {
        let about = if find.is_empty() { job.world.goal(&job.session) } else { find.to_owned() };
        out["text"] = json!(pages::passages(&page.text, &about, PART));
        out["note"] = json!(format!("This page is long ({n} characters). These are the parts that fit your question best, and [...] is where something is left out. For others, call again with find."));
    } else {
        if part > parts {
            return Err(format!("this page has only {parts} parts"));
        }
        out["text"] = json!(page.text.chars().skip((part - 1) * PART).take(PART).collect::<String>());
        if part < parts {
            out["note"] = json!(format!("part {part} of {parts}"));
        }
    }
    if exact["site"] == true {
        let about = if find.is_empty() { job.world.goal(&job.session) } else { find.to_owned() };
        let more = best_of_site(&page, &about);
        let read = futures_util::future::join_all(more.iter().map(|u| fetch(u))).await;
        let more: Vec<Value> = more.iter().zip(read).filter_map(|(u, p)| p.ok().map(|p| (u, p))).filter(|(_, p)| !p.text.trim().is_empty() && p.text != page.text) // some sites answer everything with their front page
            .map(|(u, p)| json!({"url": u, "title": p.title, "text": pages::passages(&p.text, &about, PART / 3)})).collect();
        out["pages"] = json!(more);
    }
    Ok(out.into())
}

/// Whether an address belongs to the public internet, and not to this computer, the home network or a tunnel into one.
pub fn is_public(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => {
            let o = v4.octets();
            !(v4.is_private() || v4.is_loopback() || v4.is_link_local() || v4.is_broadcast() || v4.is_documentation() || v4.is_multicast() || v4.is_unspecified()
                || o[0] == 0 || o[0] >= 240 || (o[0] == 100 && o[1] & 0xc0 == 64) || (o[0] == 192 && o[1] == 0 && o[2] == 0) || (o[0] == 198 && o[1] & 0xfe == 18))
        }
        IpAddr::V6(v6) => {
            let s = v6.segments();
            let last = || Ipv4Addr::from((s[6] as u32) << 16 | s[7] as u32);
            if let Some(v4) = v6.to_ipv4_mapped() {
                return is_public(v4.into());
            }
            if s[..6] == [0x64, 0xff9b, 0, 0, 0, 0] { // how some mobile networks reach an IPv4 address
                return is_public(last().into());
            }
            if s[0] == 0x2002 { // 6to4 has an IPv4 address inside
                return is_public(Ipv4Addr::from((s[1] as u32) << 16 | s[2] as u32).into());
            }
            s[0] & 0xe000 == 0x2000 && !(s[0] == 0x2001 && s[1] < 0x200) && !(s[0] == 0x2001 && s[1] == 0xdb8) && !(s[0] == 0x3fff && s[1] < 0x1000)
        }
    }
}

async fn addresses(url: &Url) -> Result<Vec<SocketAddr>, String> {
    let port = url.port_or_known_default().unwrap_or(443);
    let mut found: Vec<SocketAddr> = match url.host() {
        Some(Host::Ipv4(ip)) => vec![SocketAddr::new(ip.into(), port)],
        Some(Host::Ipv6(ip)) => vec![SocketAddr::new(Ipv6Addr::into(ip), port)],
        Some(Host::Domain(name)) => tokio::net::lookup_host((name, port)).await.map_err(|_| "this site could not be found. Check the address, and whether the computer is online")?.collect(),
        None => return Err("this address has no site".into()),
    };
    if found.is_empty() || found.iter().any(|a| !is_public(a.ip())) {
        return Err("this address is inside this computer or a private network".into());
    }
    found.sort_by_key(SocketAddr::is_ipv6);
    Ok(found)
}

fn same_site(a: &Url, b: &Url) -> bool {
    let name = |u: &Url| u.host_str().unwrap_or_default().trim_start_matches("www.").to_lowercase();
    name(a) == name(b)
}

/// The page as text. The first of its links is its final address.
pub async fn fetch(raw: &str) -> Result<pages::Page, String> {
    if let Some(file) = std::env::var_os("LAXMANA_TEST_SEARCH") { // the pages that searches find in tests
        let all: Value = std::fs::read(file).ok().and_then(|f| serde_json::from_slice(&f).ok()).unwrap_or_default();
        if let Some(p) = all.as_array().or_else(|| all["results"].as_array()).into_iter().chain(all["pages"].as_array()).flatten().find(|p| p["url"] == raw) {
            let text = |k: &str| p[k].as_str().unwrap_or_default().to_owned();
            return Ok(pages::Page { title: text("title"), text: text("text"), links: vec![text("url")], menu: p["menu"].as_array().into_iter().flatten().filter_map(Value::as_str).map(str::to_owned).collect() });
        }
    }
    let first = address(raw)?;
    let (mut url, mut why) = (first.clone(), String::new());
    for _ in 0..6 {
        if !same_site(&url, &first) {
            return Err(format!("this page sends you on to another site: {url}. If that is right, read that address"));
        }
        let mut answer = None;
        // Each address of the site gets a try, because one that is not reachable would otherwise hide the others.
        let found = addresses(&url).await?;
        for (i, to) in found.iter().chain(&found).take(found.len().clamp(2, 3)).enumerate() {
            // Connected to exactly the address that was checked, so a second lookup can't give a different one. No proxy and no cookies.
            let client = reqwest::Client::builder().no_proxy().redirect(reqwest::redirect::Policy::none()).resolve(url.host_str().unwrap_or_default(), *to)
                .connect_timeout(Duration::from_secs(6)).timeout(Duration::from_secs(20)).user_agent("Mozilla/5.0 (compatible; personal assistant)").build().map_err(|e| e.to_string())?;
            match client.get(url.clone()).header("Accept", "text/html,text/plain,application/json;q=0.9,*/*;q=0.1").send().await {
                Ok(r) if matches!(r.status().as_u16(), 502..=504) && i == 0 => why = format!("the site answered {}", r.status().as_u16()),
                Ok(r) => {
                    answer = Some(r);
                    break;
                }
                Err(e) => why = if e.is_timeout() { "the site did not answer in time" } else { "the connection to the site did not work" }.into(),
            }
        }
        let r = answer.ok_or(why.clone())?;
        if r.status().is_redirection() {
            let to = r.headers().get("location").and_then(|l| l.to_str().ok()).ok_or("this page sends you on, but does not say where")?;
            url = address(url.join(to).map_err(|_| "this page sends you on to an address that can't be read")?.as_str())?;
            continue;
        }
        match r.status().as_u16() {
            200 => {}
            401 | 403 | 451 => return Err("this site does not let programs read this page. open_url shows it to the user".into()),
            404 | 410 => return Err("this page does not exist".into()),
            n => return Err(format!("the site answered {n}")),
        }
        let kind = r.headers().get("content-type").and_then(|k| k.to_str().ok()).unwrap_or("").to_lowercase();
        if !(kind.starts_with("text/") || kind.contains("json") || kind.contains("xml")) {
            return Err(format!("this is not a text page ({})", if kind.is_empty() { "unknown" } else { kind.split(';').next().unwrap_or("") }));
        }
        let (mut body, mut stream) = (vec![], r.bytes_stream());
        while let Some(part) = stream.next().await {
            match part {
                Ok(part) => body.extend_from_slice(&part),
                Err(_) if body.len() > 2000 => break, // what is there is still worth reading
                Err(_) => return Err("the connection broke off".into()),
            }
            if body.len() > BIGGEST {
                break;
            }
        }
        let text = String::from_utf8_lossy(&body);
        let mut page = if kind.contains("html") { pages::read(&text, &url) } else { pages::Page { title: String::new(), text: text.into_owned(), ..Default::default() } };
        page.links.insert(0, url.to_string());
        return Ok(page);
    }
    Err("this page sends you on again and again".into())
}

// ---------------------------------------------------------------- opening

fn plan_open(job: &Job, _: &Value) -> Planned {
    let raw = job.arg("url").trim();
    let url = Url::parse(&if raw.contains("://") { raw.to_owned() } else { format!("https://{raw}") }).ok().filter(|u| matches!(u.scheme(), "http" | "https") && u.username().is_empty() && u.password().is_none() && u.host().is_some());
    let url = url.ok_or("url must be a normal web address, like https://example.org/page")?;
    Ok(Plan::new(json!(url.as_str())).show("url", url.as_str()))
}

fn run_open(_: &Job, exact: &Value) -> Outcome {
    let url = exact.as_str().unwrap_or_default();
    apps::open_link(url)?;
    did(json!({"note": "opened in the browser; you can't see it"}), format!("Opened {url}"))
}

async fn run_play(job: Arc<Job>, exact: Value) -> Outcome {
    let wanted = exact["search"].as_str().unwrap_or_default();
    let list = Url::parse_with_params("https://www.youtube.com/results", [("search_query", wanted)]).map_err(|e| e.to_string())?;
    let found = match raw_text(list.as_str()).await {
        Ok(html) => regex::Regex::new(r#""videoId":"([\w-]{11})""#).ok().and_then(|re| re.captures(&html).map(|m| m[1].to_owned())),
        Err(_) => None,
    };
    let url = found.map_or(list.to_string(), |id| format!("https://www.youtube.com/watch?v={id}"));
    if job.cancel.is_set() {
        return Err(crate::gate::NEW_MESSAGE.into());
    }
    apps::open_link(&url)?;
    did(json!({"url": url, "note": "opened in the browser; you can't see or hear it"}), format!("Opened {url}"))
}

/// YouTube's list of results is in a script, which pages::read leaves out.
async fn raw_text(url: &str) -> Result<String, String> {
    let client = reqwest::Client::builder().no_proxy().timeout(Duration::from_secs(12)).user_agent("Mozilla/5.0 (compatible; personal assistant)").build().map_err(|e| e.to_string())?;
    client.get(url).send().await.map_err(|e| e.to_string())?.text().await.map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_public_internet() {
        for inside in ["127.0.0.1", "10.1.2.3", "192.168.1.1", "172.20.0.1", "169.254.169.254", "0.0.0.0", "100.64.1.1", "198.18.0.1", "192.0.0.8", "224.0.0.1", "255.255.255.255", "240.0.0.1",
                       "::1", "::", "fe80::1", "fd00::1", "ff02::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1", "64:ff9b::7f00:1", "64:ff9b::a00:1", "2002:7f00:1::", "2001::1", "2001:db8::1", "3fff::1", "::7f00:1"] {
            assert!(!is_public(inside.parse().unwrap()), "{inside}");
        }
        for outside in ["1.1.1.1", "172.15.0.1", "172.32.0.1", "100.128.0.1", "2606:4700:4700::1111", "2a00:1450:4001::1", "64:ff9b::101:101"] {
            assert!(is_public(outside.parse().unwrap()), "{outside}");
        }
    }

    #[test]
    fn only_normal_addresses() {
        for bad in ["file:///etc/passwd", "ftp://a.example", "http://me:pw@a.example/", "https://a.example:8080/", "http://localhost/", "https://a.example/\\x", "https://a.example/a b", "javascript:alert(1)", "", "http://"] {
            assert!(address(bad).is_err(), "{bad}");
        }
        assert_eq!(address("en.wikipedia.org/wiki/LLM").unwrap().as_str(), "https://en.wikipedia.org/wiki/LLM");
    }

    #[test]
    fn the_pages_of_a_site_that_say_more() {
        let of = |links: &[&str], q: &str| best_of_site(&pages::Page { links: vec!["https://www.a.example/".into(), "https://a.example/blog/2024/old".into()], menu: links.iter().map(|l| format!("https://a.example{l}")).collect(), ..Default::default() }, q);
        // the menu of a real shop
        let real = ["/#top", "/shop", "/tracktune", "/workshops", "/lessons", "/workshops#book", "/privacy", "/class", "/staff", "/terms", "/robot/credits.txt"];
        assert_eq!(of(&real, "What is the business model?"), ["https://a.example/shop", "https://a.example/workshops", "https://a.example/lessons"]);
        assert_eq!(of(&real, "tell me about tracktune")[0], "https://a.example/tracktune");
        assert_eq!(of(&["/logout", "/do?delete=1", "/file.pdf", "", "/Admin/x"], "x"), ["https://a.example/blog/2024/old"]);
        let other = pages::Page { links: vec!["https://a.example/".into()], menu: vec!["https://b.example/shop".into(), "http://a.example/shop".into(), "https://a.example:8443/shop".into()], ..Default::default() };
        assert!(best_of_site(&other, "shop").is_empty(), "another site, or a door that was not asked about");
    }

    /// LAXMANA_TEST_SITE=https://… shows what it would read of a website.
    #[tokio::test]
    #[ignore = "needs the internet and a website"]
    async fn a_real_site() {
        let page = fetch(&std::env::var("LAXMANA_TEST_SITE").unwrap()).await.unwrap();
        println!("{} | {} characters | {} in the menu", page.title, page.text.chars().count(), page.menu.len());
        for link in best_of_site(&page, "What is the business model?") {
            match fetch(&link).await {
                Ok(p) => println!("{link} | {} | {} characters | {}", p.title, p.text.chars().count(), if p.text == page.text { "the same as the front page" } else { "its own text" }),
                Err(why) => println!("{link} | {why}"),
            }
        }
    }

    #[tokio::test]
    async fn an_address_in_the_home_network_is_refused_before_connecting() {
        for bad in ["http://127.0.0.1/", "http://2130706433/", "http://0x7f.1/", "http://[::1]/", "http://192.168.1.1/admin", "http://[::ffff:10.0.0.1]/", "http://169.254.169.254/latest/meta-data"] {
            let why = fetch(bad).await.unwrap_err();
            assert!(why.contains("private network") || why.contains("normal web address"), "{bad}: {why}");
        }
    }
}
