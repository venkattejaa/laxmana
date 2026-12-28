//! Choosing a model: the ones that Laxmana runs itself, other model servers on this computer, and cloud services with their keys.
//! All of it is for the owner only.

use super::*;
use crate::{connect, vault};

pub fn routes() -> Router<Arc<Laxmana>> {
    Router::new()
        .route("/api/model", post(set_model))
        .route("/api/backups", post(set_backups))
        .route("/api/builtin", get(builtin))
        .route("/api/builtin/nearby", get(nearby))
        .route("/api/builtin/stop", post(stop_download))
        .route("/api/builtin/own", post(own_file))
        .route("/api/builtin/{id}", post(get_model).delete(remove_model))
        .route("/api/models/local", get(local_models))
        .route("/api/models/{service}", get(cloud_models))
        .route("/api/services", get(list_services).post(add_service))
        .route("/api/services/{service}", delete(remove_service))
        .route("/api/keys/{service}", post(save_key).delete(remove_key))
}

/// For work that waits for the password store or the disk.
async fn aside<T: Send + 'static>(f: impl FnOnce() -> T + Send + 'static) -> Result<T, Fail> {
    tokio::task::spawn_blocking(f).await.map_err(|e| Fail::from(anyhow::anyhow!(e)))
}

impl Laxmana {
    async fn brain(&self, settings: Settings) -> Result<Result<Arc<dyn crate::model::Model>, String>, Fail> {
        let (engine, rests, bus) = (self.engine.clone(), self.rests.clone(), self.assistant.bus.clone());
        aside(move || crate::brain::make(&settings, &engine, &rests, &bus)).await
    }

    /// Other settings for the model. If they can't work, nothing is different.
    async fn use_these(&self, names: &[&str], f: impl Fn(&mut Settings)) -> Answer {
        if !self.assistant.busy_chats().is_empty() {
            return Err(not_now("wait for the current answer first"));
        }
        let mut new = self.world().settings();
        f(&mut new);
        let model = self.brain(new).await?.map_err(not_now)?;
        self.world().change(names, f)?;
        self.assistant.set_model(model);
        Ok(Json(services::describe(&self.world().settings())))
    }

    /// The owner's choice, already checked.
    async fn switch(self: &Arc<Self>, c: Choice) -> Answer {
        let here = services::is_here(&c.provider);
        let now = self.use_these(&["provider", "model", "local_model", "local_url", "builtin_model", "backups"], |s| {
            if here && !services::is_here(&s.provider) { // coming from a cloud, its backups go, so that nothing leaves this computer by surprise
                s.backups.retain(|b| services::is_here(&b.provider));
            }
            match c.provider.as_str() {
                "local" => (s.local_model, s.local_url) = (c.model.clone(), c.url.clone()),
                "builtin" => s.builtin_model = c.model.clone(),
                "fake" => {}
                _ => s.model = c.model.clone(),
            }
            s.provider = c.provider.clone();
        }).await?;
        lock(&self.wanted).clear();
        let (me, used) = (self.clone(), self.world().settings().backups.iter().any(|b| b.provider == "builtin"));
        if c.provider == "builtin" {
            self.rests.forget("builtin");
            tokio::spawn(async move { me.engine.ready(&c.model).await.map(drop) }); // now, so that the first question does not have to wait for it
        } else if !used {
            tokio::spawn(async move { me.engine.stop().await }); // gives its memory back
        }
        Ok(now)
    }

    /// A choice that will work: the model is here, or its service takes the key.
    async fn checked(&self, c: Choice) -> Result<Choice, Fail> {
        let model = c.model.trim().to_owned();
        if model.is_empty() || model.len() > 300 {
            return Err(wrong("choose a model"));
        }
        match c.provider.as_str() {
            "builtin" => {
                self.engine.has(&model).map_err(not_now)?;
                Ok(Choice { provider: c.provider, model, url: String::new() })
            }
            "local" => Ok(Choice { provider: c.provider, model, url: connect::local_url(&c.url).map_err(wrong)? }),
            id => {
                let settings = self.world().settings();
                let service = services::find(&settings, id).ok_or_else(|| wrong("choose a model"))?;
                let about = service.clone();
                let keys = aside(move || services::keys(&settings, &about)).await?;
                let (_, key) = keys.first().ok_or_else(|| not_now(format!("No {} key saved. Add one first.", service.name)))?;
                connect::check_key(&service, key, &model).await.map_err(not_now)?;
                Ok(Choice { provider: c.provider, model, url: String::new() })
            }
        }
    }

    fn service(&self, id: &str) -> Result<services::Service, Fail> {
        services::find(&self.world().settings(), id).ok_or_else(|| Fail(StatusCode::NOT_FOUND, "no such service".into()))
    }

    /// The keys changed. A running answer goes on with the old ones.
    async fn again(&self, service: &str) -> Result<(), Fail> {
        self.rests.forget(service);
        match self.brain(self.world().settings()).await? {
            Ok(model) => self.assistant.set_model(model),
            Err(_) => { // the last key of the model in use is gone
                self.world().change(&["provider"], |s| s.provider = "fake".into())?;
                self.assistant.set_model(Arc::new(TestMode));
            }
        }
        Ok(())
    }

    /// One key of a service, or all of them.
    async fn forget_keys(&self, service: &services::Service, only: Option<String>) -> Result<(), Fail> {
        let (settings, about) = (self.world().settings(), service.clone());
        let gone = aside(move || {
            let names: Vec<String> = services::key_names(&settings, &about).into_iter().filter(|n| only.as_ref().is_none_or(|o| o == n)).collect();
            names.iter().for_each(|n| vault::forget(n));
            names
        }).await?;
        self.world().change(&["keys"], |s| {
            if let Some(all) = s.keys.get_mut(&service.id) {
                all.retain(|n| !gone.contains(n));
            }
        })?;
        Ok(())
    }
}

async fn set_model(State(s): App, _: Owner, In(c): In<Choice>) -> Answer {
    let c = if c.provider == "fake" { Choice { provider: c.provider, ..Default::default() } } else {
        if !s.assistant.busy_chats().is_empty() {
            return Err(not_now("wait for the current answer first"));
        }
        s.checked(c).await?
    };
    s.switch(c).await
}

#[derive(Deserialize)]
struct Backups {
    backups: Vec<Choice>,
}

/// The whole list, in the order they are asked. Only new ones are checked.
async fn set_backups(State(s): App, _: Owner, In(b): In<Backups>) -> Answer {
    let (old, mut out) = (s.world().settings().backups, vec![]);
    if b.backups.len() > 20 {
        return Err(wrong("20 backups are the most"));
    }
    for c in b.backups {
        let c = if old.contains(&c) { c } else { s.checked(c).await? };
        if !out.contains(&c) {
            out.push(c);
        }
    }
    s.use_these(&["backups"], |x| x.backups = out.clone()).await
}

// ---------------------------------------------------------------- run by Laxmana

/// The models that Laxmana can run itself, and how far a download or the loading is.
async fn builtin(State(s): App, _: Owner) -> Answer {
    if !s.looked.swap(true, std::sync::atomic::Ordering::Relaxed) { // that takes a moment, so the page does not wait for it
        let me = s.clone();
        tokio::spawn(async move {
            *lock(&me.graphics) = Some(me.engine.graphics().await);
            me.send(json!({"type": "builtin"}));
        });
    }
    let ((id, state, trouble), (getting, problem, failed)) = (s.engine.state(), s.shelf.progress());
    let (settings, shelf, graphics) = (s.world().settings(), s.shelf.clone(), *lock(&s.graphics));
    Ok(Json(json!({"there": s.engine.there(), "state": state, "problem": if problem.is_empty() { trouble } else { problem }, "failed": if failed.is_empty() { id } else { failed }, "getting": getting,
        "used": if settings.provider == "builtin" { settings.builtin_model } else { String::new() }, "models": aside(move || shelf.describe(graphics)).await?})))
}

async fn nearby(State(s): App, _: Owner) -> Answer {
    let shelf = s.shelf.clone();
    Ok(Json(aside(move || shelf.nearby()).await?))
}

async fn stop_download(State(s): App, _: Owner) -> Json<Value> {
    s.shelf.cancel();
    Json(json!({"ok": true}))
}

#[derive(Deserialize)]
struct OneFile {
    path: String,
}

/// A model file that is already on this computer. It stays where it is.
async fn own_file(State(s): App, _: Owner, In(f): In<OneFile>) -> Answer {
    at_most(&f.path, 1000, "a path")?;
    let shelf = s.shelf.clone();
    Ok(Json(json!({"id": aside(move || shelf.add(&f.path)).await?.map_err(wrong)?})))
}

/// Downloads a model and then uses it. Only the owner's button gets here, never the model in the chat.
async fn get_model(State(s): App, _: Owner, Path(id): Path<String>) -> Answer {
    if !s.engine.there() {
        return Err(not_now(crate::engine::NOT_THERE));
    }
    let download = s.shelf.get(&id).map_err(not_now)?;
    *lock(&s.wanted) = id.clone();
    let me = s.clone();
    tokio::spawn(async move {
        if !download.await.unwrap_or(false) {
            return;
        }
        while !me.assistant.busy_chats().is_empty() { // a running answer goes on with its own model
            tokio::time::sleep(Duration::from_millis(300)).await;
        }
        if *lock(&me.wanted) == id { // unless another one was chosen meanwhile
            let detail = match me.switch(Choice { provider: "builtin".into(), model: id.clone(), url: String::new() }).await {
                Ok(_) => format!("{} is here, and answers from now on.", crate::shelf::title(&me.world().settings(), &id)),
                Err(e) => format!("The model is here, but could not be chosen: {}", e.1),
            };
            me.send(json!({"type": "notice", "detail": detail}));
        }
    });
    Ok(Json(json!({"ok": true})))
}

async fn remove_model(State(s): App, _: Owner, Path(id): Path<String>) -> Answer {
    if services::choices(&s.world().settings()).iter().any(|c| c.provider == "builtin" && c.model == id) {
        return Err(not_now("This model is in use. Choose another one first."));
    }
    let shelf = s.shelf.clone();
    aside(move || shelf.remove(&id)).await?.map_err(not_now)?;
    Ok(Json(json!({"ok": true})))
}

// ---------------------------------------------------------------- run by others

async fn local_models(State(_): App, _: Owner, Query(q): Query<HashMap<String, String>>) -> Answer {
    let address = q.get("address").map_or("", String::as_str);
    Ok(Json(connect::scan(crate::gate::start(address, 100)).await.map_err(wrong)?))
}

async fn cloud_models(State(s): App, _: Owner, Path(id): Path<String>) -> Answer {
    let (service, settings) = (s.service(&id)?, s.world().settings());
    let about = service.clone();
    let keys = aside(move || services::keys(&settings, &about)).await?;
    let (mut models, mut problem) = (vec![], String::new());
    if !keys.is_empty() || !service.asks.is_empty() { // some services show their list to everyone
        match connect::cloud_models(&service.name, &service.url, keys.first().map(|k| k.1.as_str())).await {
            Ok(m) => models = m,
            Err(why) => problem = why,
        }
    }
    Ok(Json(json!({"key_saved": !keys.is_empty(), "models": models, "problem": problem, "suggested": service.asks})))
}

/// Which services there are and which keys are saved, by name and last letters only.
async fn list_services(State(s): App, _: Owner) -> Answer {
    let settings = s.world().settings();
    let list = aside(move || {
        services::all(&settings).iter().map(|x| {
            let keys: Vec<Value> = services::keys(&settings, x).iter().map(|(name, key)| json!({"name": name, "ends": crate::gate::end(key, 4)})).collect();
            json!({"id": x.id, "name": x.name, "page": x.page, "own": x.own, "keys": keys})
        }).collect::<Vec<_>>()
    }).await?;
    Ok(Json(json!(list)))
}

#[derive(Deserialize)]
struct Address {
    url: String,
}

async fn add_service(State(s): App, _: Owner, In(a): In<Address>) -> Answer {
    at_most(&a.url, 500, "an address")?;
    let (id, url) = services::own(&a.url).map_err(wrong)?;
    s.world().change(&["services"], |x| { x.services.insert(id.clone(), url.clone()); })?;
    Ok(Json(json!({"id": id})))
}

/// Only one that the user added. Its keys go too.
async fn remove_service(State(s): App, _: Owner, Path(id): Path<String>) -> Answer {
    if !s.world().settings().services.contains_key(&id) {
        return Err(Fail(StatusCode::NOT_FOUND, "no such service".into()));
    }
    if s.world().settings().provider == id {
        return Err(not_now("A model of this service is in use. Choose another one first."));
    }
    let service = s.service(&id)?;
    let now = s.use_these(&["services", "backups"], |x| {
        x.services.remove(&id);
        x.backups.retain(|b| b.provider != id);
    }).await?;
    s.forget_keys(&service, None).await?;
    Ok(now)
}

#[derive(Deserialize)]
struct Key {
    key: String,
}

/// Adds one more key. It goes to its service to be checked, and to the system's password store. It is never sent back or logged.
async fn save_key(State(s): App, _: Owner, Path(id): Path<String>, In(k): In<Key>) -> Answer {
    let (service, key, settings) = (s.service(&id)?, k.key.trim().to_owned(), s.world().settings());
    if !connect::is_key(&key) {
        return Err(wrong(format!("that does not look like a key{}", if id == "nvidia" { ". NVIDIA's start with nvapi-" } else { "" })));
    }
    let (about, mine) = (service.clone(), settings.clone());
    if aside(move || services::keys(&mine, &about)).await?.iter().any(|(_, old)| *old == key) {
        return Err(not_now("this key is already saved"));
    }
    connect::check_key(&service, &key, "").await.map_err(not_now)?;
    let (about, new) = (service.clone(), key.clone());
    let name = aside(move || { let name = services::new_name(&settings, &about)?; vault::save(&name, &new).map(|()| name) }).await?.map_err(not_now)?;
    s.world().private.write().unwrap_or_else(|e| e.into_inner()).push(key);
    if name != service.key {
        s.world().change(&["keys"], |x| x.keys.entry(id.clone()).or_default().push(name.clone()))?;
    }
    s.again(&id).await?;
    Ok(Json(json!({"key_saved": true})))
}

async fn remove_key(State(s): App, _: Owner, Path(id): Path<String>, Query(q): Query<HashMap<String, String>>) -> Answer {
    let service = s.service(&id)?;
    s.forget_keys(&service, q.get("name").cloned()).await?;
    s.again(&id).await?;
    Ok(Json(services::describe(&s.world().settings())))
}