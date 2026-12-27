"use strict";
// All text goes in through textContent, so nothing from the model or a file can become HTML.
const $ = (id) => document.getElementById(id);
const MAIN = "main"; // the chat the phone app shows
let session = sessionStorage.getItem("chat") || MAIN;
if (location.hash.length > 1) {
  sessionStorage.setItem("token", location.hash.slice(1));
  history.replaceState(null, "", "/");
}
const token = sessionStorage.getItem("token") || "";

function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}

async function api(method, path, body) {
  const r = await fetch(path, {
    method,
    headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Error " + r.status);
  return data;
}

// Shows ```code```, `code` and **bold** from a reply. Builds elements, never HTML.
function rich(text) {
  const box = el("div");
  text.split(/```[^\n`]*\n([\s\S]*?)```\n?/).forEach((part, i) => {
    if (i % 2) return box.append(el("pre", part.replace(/\n$/, "")));
    part.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/).forEach((bit, j) => {
      if (j % 2) box.append(bit[0] === "`" ? el("code", bit.slice(1, -1)) : el("strong", bit.slice(2, -2)));
      else if (bit) box.append(bit);
    });
  });
  return box;
}

function add(node, fresh) {
  const chat = $("chat");
  $("hello")?.remove();
  if (fresh) node.classList.add("new");
  chat.append(node);
  if (atEnd || !fresh || node.classList.contains("user")) toEnd();
}
// Follows new messages, but never pulls someone away from what they are reading.
let atEnd = true, tall = 0;
const toEnd = () => { $("chat").scrollTop = $("chat").scrollHeight; atEnd = true; };
$("chat").onscroll = () => { const c = $("chat"); if (c.clientHeight === tall) atEnd = c.scrollHeight - c.scrollTop - c.clientHeight < 80; };
new ResizeObserver(() => { tall = $("chat").clientHeight; if (atEnd) toEnd(); }).observe($("chat")); // an approval card takes room from the chat
function bubble(role, text, media) {
  const node = role === "assistant" ? rich(text) : el("div", text);
  node.className = "msg " + role;
  if (!media?.length) return node;
  const both = el("div");
  both.className = "with-media " + role;
  both.append(gallery(media), ...(text ? [node] : []));
  return both;
}
function say(role, text, fresh = true, media) {
  const node = bubble(role, text, media);
  if (role === "assistant" && draft?.isConnected) { swap(node); draft = null; } else add(node, fresh);
}

// A chat opens with its newest messages. This button brings the ones before them, without moving what you see.
const AT_ONCE = 100;
function older(first) {
  const b = el("button", "Show older messages");
  b.id = "older";
  b.onclick = async () => {
    b.disabled = true;
    let list;
    try { list = await api("GET", `/api/sessions/${session}/messages?before=${first}`); }
    catch (e) { b.disabled = false; return say("note", e.message); }
    if (!b.isConnected) return; // another chat was opened meanwhile
    const c = $("chat"), below = c.scrollHeight - c.scrollTop;
    if (list.length === AT_ONCE) b.before(older(list[0].id));
    b.replaceWith(...list.map((m) => bubble(m.role, m.content, m.media)));
    c.scrollTop = c.scrollHeight - below;
    $("older")?.focus({ preventScroll: true });
  };
  return b;
}

// Pictures that were sent. They need the token too, so they are fetched here and not by the img element.
async function load(img, id) {
  try {
    const r = await fetch("/api/media/" + id, { headers: { Authorization: "Bearer " + token } });
    if (!r.ok) throw new Error();
    img.src = URL.createObjectURL(await r.blob());
    await img.decode().catch(() => {});
    URL.revokeObjectURL(img.src);
    if (atEnd) toEnd();
  } catch { img.alt = "Could not load " + img.alt; }
}
function gallery(media) {
  const box = el("div", undefined, "media" + (media.length > 4 ? " many" : ""));
  for (const m of media) {
    const b = el("button"), img = el("img");
    img.alt = m.label;
    b.title = m.label;
    b.append(img);
    b.onclick = () => { const big = el("img"); big.alt = m.label; load(big, m.id); open(m.label, big); };
    box.append(b);
    load(img, m.id);
  }
  return box;
}

// The answer while it is being written. Each event has the whole text so far.
let draft = null;
function swap(node) {
  const c = $("chat");
  atEnd = c.scrollHeight - c.scrollTop - c.clientHeight < 8; // measured now, so a small scroll up is enough to stay there
  draft.replaceWith(node);
  if (atEnd) toEnd();
}
function showDraft(text) {
  if (!text) { draft?.remove(); draft = null; return; }
  const node = rich(text + (text.split("```").length % 2 ? "" : "\n```")); // shows a code block before it is closed
  node.className = "msg assistant";
  node.setAttribute("aria-live", "off"); // a screen reader reads it once, when it is finished
  if (draft?.isConnected) swap(node); else add(node, true);
  draft = node;
}

const WORDS = {
  run_command: "run a command", run_admin: "run a command as administrator", run_python: "run a Python script",
  write_file: "write a file", edit_file: "change a file", restore_file: "restore a file", delete_file: "delete a file",
  open_app: "open an app", close_app: "close an app", open_url: "open a link", lock_screen: "lock the screen",
  set_volume: "change the volume", media_control: "control what is playing", play_media: "play from YouTube",
  get_clipboard: "read the clipboard", set_clipboard: "replace the clipboard", notify: "show a notification",
  set_timer: "set a timer", set_reminder: "set a reminder", screenshot: "take a screenshot", type_text: "type text",
  press_key: "press a key", list_windows: "list open windows", read_window: "read a window", do_steps: "use an app",
  read_web_page: "read a web page", search_text: "search inside files", read_file: "read a file", list_dir: "look in a folder",
  search_files: "find files", system_info: "check this computer", remember: "save to memory", recall: "check its memory",
};
const words = (tool) => (Object.hasOwn(WORDS, tool) ? WORDS[tool] : "use " + tool);

// What Laxmana is doing. Waiting for an answer comes first, whichever chat it is in.
const busy = new Set();
let recording = null; // the microphone, while it is on
let online = false, step = null;
function show() {
  const waiting = document.querySelector(".approval"), running = step?.isConnected && step.classList.contains("running");
  const [state, text] = !online ? ["offline", "Not connected"]
    : waiting ? ["waiting", "Waiting for your answer"]
    : recording ? ["listening", "Listening"]
    : running ? ["working", "Working: " + step.dataset.words]
    : draft?.isConnected ? ["thinking", "Answering"]
    : busy.has(session) ? ["thinking", "Thinking"]
    : speechSynthesis.speaking || sound ? ["speaking", "Speaking"]
    : busy.size ? ["thinking", "Busy in another chat"] : ["ready", "Ready"];
  document.body.dataset.state = state;
  if ($("doing").textContent !== text) $("doing").textContent = text;
}

function showStep(tool, state) {
  if (state === "running") {
    step = el("div", undefined, "step running");
    step.dataset.words = words(tool);
    step.append(el("i"), el("span", step.dataset.words));
    return add(step, true);
  }
  if (!step?.isConnected) return;
  step.classList.replace("running", state);
  if (state !== "done") step.lastChild.textContent += ` (${state})`;
}

function hello() {
  const box = el("div"), tries = el("div");
  box.id = "hello";
  for (const text of ["How is this laptop doing?", "Find my newest notes", "Remind me tomorrow at 9:00 to "]) {
    const b = el("button", text.trim() + (text.endsWith(" ") ? "…" : ""));
    b.onclick = () => { $("text").value = text; $("text").focus(); };
    tries.append(b);
  }
  box.append(el("h2", "What should I do?"), el("p", "I can read your documents on my own. I ask you before I change files, use apps or visit web pages."), tries);
  if (model.provider === "fake") {
    const b = el("button", "Connect a model", "main");
    b.onclick = connect;
    box.replaceChildren(el("h2", "Connect a model to start"), el("p", "Laxmana needs an AI model to understand you. Use one on this computer, or NVIDIA's cloud. Until then this is test mode, which only repeats what you type."), b);
  }
  $("chat").append(box);
}

// Lines keep their + and -, so colour is never the only difference.
function diffView(text) {
  const pre = el("pre");
  for (const line of text.replace(/\n$/, "").split("\n")) {
    pre.append(el("span", line + "\n", { "+": "added", "-": "removed" }[line[0]] || ""));
  }
  return pre;
}

// Says so while a box doesn't show everything, so that nobody allows a part they never saw.
function moreBelow(pre) {
  const hint = el("button", "More below ▼", "more");
  hint.type = "button";
  hint.onclick = () => pre.scrollBy({ top: pre.clientHeight * 0.9 });
  const look = () => { hint.hidden = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 4; };
  pre.addEventListener("scroll", look);
  new ResizeObserver(look).observe(pre);
  return hint;
}

function showApproval(a) {
  if (document.querySelector(`[data-id="${CSS.escape(a.id)}"]`)) return;
  const card = el("div", undefined, "approval");
  card.dataset.id = a.id;
  const fuse = el("div", undefined, "fuse"), left = el("span", undefined, "left");
  const seconds = () => Math.max(0, Math.round(a.expires - Date.now() / 1000));
  fuse.style.animationDuration = seconds() + "s";
  const tick = () => { left.textContent = `${Math.floor(seconds() / 60)}:${String(seconds() % 60).padStart(2, "0")} left, then it counts as no`; };
  const timer = setInterval(() => (card.isConnected ? tick() : clearInterval(timer)), 1000);
  tick();
  card.append(fuse, el("h2", `Let Laxmana ${words(a.tool)}?`));
  if (a.session_id !== session) {
    const where = el("p", elsewhere(a.session_id));
    where.dataset.chat = a.session_id;
    card.append(where);
  }
  for (const [name, value] of Object.entries(a.args)) {
    const pre = name === "changes" ? diffView(value) : el("pre", value);
    card.append(el("div", name), pre, moreBelow(pre));
  }
  let answered = false;
  const answer = async (approve) => {
    answered = true;
    card.querySelectorAll("button").forEach((b) => (b.disabled = true));
    try { await api("POST", "/api/approvals/" + a.id, { digest: a.digest, approve }); }
    catch (e) { say("note", "Approval not accepted: " + e.message); }
    card.remove();
    show();
  };
  const no = el("button", "Deny"), yes = el("button", "Allow once", "main");
  no.onclick = () => answer(false);
  yes.onclick = () => answer(true);
  yes.disabled = true; // for a moment, or a click that was meant for something else could land here
  setTimeout(() => { yes.disabled = answered; }, 600);
  const answers = el("div", undefined, "answers");
  answers.append(no, yes, left);
  card.append(answers);
  $("approvals").append(card);
  show();
}

// Reading aloud. Only voices installed on this computer, unless the user chose an app or a service in the Voice panel:
// the browser's other voices send the text to a cloud service without saying so.
let speaking = false, voice = { listen: "", speak: "", piece: 500 };
let sound = null, talk = 0; // what plays now, and a number that changes whenever it has to stop
speechSynthesis.getVoices(); // browsers load the list after the first request
const localVoices = () => speechSynthesis.getVoices().filter((x) => x.localService);
const localVoice = () => {
  const v = localVoices();
  return v.find((x) => x.name === localStorage.getItem("voice")) || v.find((x) => x.default) || v[0];
};
const speed = () => Number(localStorage.getItem("speed")) || 1;
function quiet() {
  talk++;
  speechSynthesis.cancel();
  sound?.pause();
  sound = null;
}
// Whole sentences, so that the first one is heard soon.
function pieces(text, most) {
  const out = [""];
  for (const sentence of text.match(/[^.!?।\n]*[.!?।\n]*\s*/g)) {
    for (let rest = sentence; rest; rest = rest.slice(most)) {
      if (out.at(-1).length + Math.min(rest.length, most) > most) out.push("");
      out[out.length - 1] += rest.slice(0, most);
    }
  }
  return out.map((p) => p.trim()).filter(Boolean);
}
async function soundOf(text) {
  const r = await fetch("/api/speak", { method: "POST", headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" }, body: JSON.stringify({ text }) });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "Error " + r.status);
  return URL.createObjectURL(await r.blob());
}
async function speakWith(list) {
  const mine = talk;
  let next = soundOf(list[0]);
  for (let i = 0; i < list.length; i++) {
    const url = await next;
    next = i + 1 < list.length && mine === talk ? soundOf(list[i + 1]) : null; // fetched while this one plays
    next?.catch(() => {});
    if (mine !== talk) return;
    await new Promise((done, fail) => {
      sound = new Audio(url);
      sound.playbackRate = speed();
      sound.onplay = show;
      sound.onended = sound.onpause = done;
      sound.onerror = () => fail(new Error("This browser can't play the sound."));
      sound.play().catch(fail);
    }).finally(() => URL.revokeObjectURL(url));
  }
  if (mine === talk) sound = null;
  show();
}
function speakHere(text) {
  const chosen = localVoice();
  if (!chosen) return;
  const u = new SpeechSynthesisUtterance(text);
  u.voice = chosen;
  u.lang = chosen.lang;
  u.rate = speed();
  u.onstart = u.onend = u.onerror = show;
  speechSynthesis.speak(u);
}
function speak(text) {
  if (!speaking) return;
  text = text.replace(/```[\s\S]*?(```|$)/g, " ").replace(/\*\*|`/g, "").trim().slice(0, 1500);
  if (!text) return;
  if (!voice.speak) return speakHere(text);
  speakWith(pieces(text, voice.piece)).catch((e) => { sound = null; say("note", "Not read aloud: " + e.message); show(); });
}
$("speak").onclick = () => {
  if (!speaking && !voice.speak && !localVoice()) return say("note", "This browser has no voice installed on this computer. Press Voice to choose another way.");
  speaking = !speaking;
  if (!speaking) quiet();
  $("speak").textContent = "Speak replies: " + (speaking ? "on" : "off");
  $("speak").setAttribute("aria-pressed", speaking);
};

function onEvent(e) {
  handle(e);
  show();
}
function handle(e) {
  if (e.type === "message" && e.role === "user") busy.add(e.session_id);
  if (e.type === "idle") busy.delete(e.session_id);
  if (e.type === "notice") return say("note", e.detail);
  if (e.type === "paired") {
    if ($("start-pairing")) phonePanel(); // takes the used code away and shows the new phone
    return say("note", "Phone paired: " + e.name);
  }
  if (e.type === "approval") return showApproval(e.approval);
  if (e.type === "approval_closed") return document.querySelector(`[data-id="${CSS.escape(e.id)}"]`)?.remove();
  if (e.type === "chat_deleted") return e.session_id === session ? openChat(MAIN) : listChats();
  if (e.type === "message" && e.role === "user") listChats();
  if (e.session_id !== session) return;
  if (e.type === "draft") return showDraft(e.content);
  if (e.type === "message") {
    say(e.role, e.content, true, e.media);
    quiet();
    if (e.role === "assistant" && !e.stopped) speak(e.content);
  }
  if (e.type === "tool") showStep(e.tool, e.state);
  if (e.type === "idle" && step?.classList.contains("running")) showStep("", "stopped"); // stopped part-way
  if (e.type === "error") say("note", e.detail);
}

// The model
let model = { provider: "" };
function showModel(m) {
  model = m;
  $("model").textContent = m.name;
  if ($("hello")) { $("hello").remove(); hello(); }
}
const part = (title, ...nodes) => { const s = el("section"); s.append(el("h3", title), ...nodes); return s; };
const problem = (text) => { const p = el("p", text, "problem"); p.setAttribute("role", "alert"); return p; };
async function useModel(choice, place) {
  const before = (model.backups || []).length;
  try { showModel(await api("POST", "/api/model", choice)); }
  catch (e) { return place.append(problem(e.message)); }
  $("panel").close();
  say("note", "Now using " + model.name + "." + ((model.backups || []).length < before
    ? " Your cloud backups are off, so that everything stays on this computer." : ""));
}
const plain = ({ provider, model, url }) => (provider === "local" ? { provider, model, url } : { provider, model });
async function setBackups(list, place) {
  try { showModel(await api("POST", "/api/backups", { backups: list.map(plain) })); fillOrder(); }
  catch (e) { place.append(problem(e.message)); }
}

// Who answers, and who takes over when that one can't.
let order = null;
function fillOrder() {
  const list = model.backups || [];
  const nodes = [row("1.  " + model.name)];
  list.forEach((b, i) => {
    const r = row(`${i + 2}.  ${b.name}`), all = el("span", undefined, "buttons");
    const button = (label, title, change, off) => {
      const btn = el("button", label);
      btn.title = title;
      btn.setAttribute("aria-label", `${title}: ${b.name}`);
      btn.disabled = off;
      btn.onclick = () => { const next = [...list]; change(next); setBackups(next, order); };
      all.append(btn);
    };
    button("↑", "Move up", (n) => n.splice(i - 1, 0, ...n.splice(i, 1)), i === 0);
    button("↓", "Move down", (n) => n.splice(i + 1, 0, ...n.splice(i, 1)), i === list.length - 1);
    button("Remove", "Remove backup", (n) => n.splice(i, 1), false);
    r.append(all);
    nodes.push(r);
  });
  nodes.push(el("p", model.provider === "fake" ? "Choose a model below."
    : list.length ? "When one reaches its limit or is down, the next one answers, and the chat tells you."
    : "Add a backup below, and it answers when this one reaches its limit or is down.", "quiet"));
  order.replaceChildren(...nodes);
}

function picker(names, chosen, choice) {
  const list = el("select"), go = el("button", "Use this model", "main"), more = el("button", "Add as backup"), line = el("div", undefined, "line");
  list.append(...names.map((n) => new Option(n, n)));
  if (names.includes(chosen)) list.value = chosen;
  list.setAttribute("aria-label", "Model");
  const press = (button, work) => async () => {
    const label = button.textContent, place = line.parentNode;
    place.querySelector(".problem")?.remove();
    go.disabled = more.disabled = true;
    button.textContent = "Checking…";
    await work(choice(list.value), place);
    go.disabled = more.disabled = false;
    button.textContent = label;
  };
  go.onclick = press(go, useModel);
  more.onclick = press(more, (c, place) => (model.provider === "fake" ? useModel(c, place) : setBackups([...(model.backups || []), c], place)));
  line.append(list, go, more);
  return line;
}

async function fillLocal(box, address = "") {
  box.replaceChildren(el("p", "Looking for models on this computer…"));
  let found = [], wrong = "";
  try { found = await api("GET", "/api/models/local" + (address ? "?address=" + encodeURIComponent(address) : "")); }
  catch (e) { wrong = e.message; }
  const nodes = [];
  for (const f of found) {
    const group = el("div");
    group.append(el("p", f.name, "found"), f.models.length
      ? picker(f.models, model.model, (name) => ({ provider: "local", model: name, url: f.url }))
      : el("p", "It is running, but has no chat model yet. Download one in that app, then scan again."));
    if (f.name === "Ollama") group.append(el("p", "Ollama often keeps too little of a chat. If answers ignore your tools, raise its context length to 16k or more in Ollama's settings.", "quiet"));
    nodes.push(group);
  }
  if (wrong) nodes.push(problem(wrong));
  else if (!found.length) nodes.push(el("p", address ? "No model server answered at that address."
    : "None found. Install Ollama or LM Studio, download a model that can use tools, start its server, then scan again."));
  const where = el("input"), again = el("button", "Scan again"), line = el("div", undefined, "line");
  where.placeholder = "Other address, such as 127.0.0.1:9000";
  where.setAttribute("aria-label", "Address of another model server on this computer");
  where.value = address;
  again.onclick = () => fillLocal(box, where.value.trim());
  where.onkeydown = (ev) => { if (ev.key === "Enter") again.click(); };
  line.append(where, again);
  box.replaceChildren(...nodes, line);
}

// One cloud service: its keys, as many as you like, and its models.
async function fillService(box, id) {
  box.replaceChildren(el("p", "Loading…"));
  let list, info;
  try { [list, info] = await Promise.all([api("GET", "/api/services"), api("GET", "/api/models/" + id)]); }
  catch (e) { return box.replaceChildren(problem(e.message)); }
  if (box.dataset.service !== id) return; // another one was chosen meanwhile
  const service = list.find((s) => s.id === id), name = service.name, nodes = [];
  const again = (r) => { if (r?.model) { showModel(r.model); fillOrder(); } return fillService(box, id); };
  nodes.push(el("p", `With ${name}, your messages, saved facts and whatever the tools read are sent to ${name}.`));
  for (const k of service.keys) {
    nodes.push(row(`Key ending in ${k.ends}`, "Remove key", async () => {
      try { await again(await api("DELETE", `/api/keys/${id}?name=${encodeURIComponent(k.name)}`)); } catch (e) { box.append(problem(e.message)); }
    }));
  }
  const key = el("input"), save = el("button", "Check and save key", service.keys.length ? "" : "main"), line = el("div", undefined, "line");
  key.type = "password";
  key.autocomplete = "off";
  key.placeholder = service.keys.length ? "Another key" : id === "nvidia" ? "nvapi-…" : "Key";
  key.setAttribute("aria-label", name + " key");
  save.onclick = async () => {
    box.querySelector(".problem")?.remove();
    save.disabled = true;
    save.textContent = "Checking…";
    try { await api("POST", "/api/keys/" + id, { key: key.value }); key.value = ""; return again(); }
    catch (e) { box.append(problem(e.message)); }
    save.disabled = false;
    save.textContent = "Check and save key";
  };
  key.onkeydown = (ev) => { if (ev.key === "Enter") save.click(); };
  line.append(key, save);
  nodes.push(line);
  const how = el("p", "", "quiet");
  if (service.page) {
    const link = el("a", new URL(service.page).hostname);
    link.href = service.page;
    link.target = "_blank";
    link.rel = "noreferrer";
    how.append("Get a key at ", link, ". ");
  }
  how.append("Keys are kept in this computer's password store, not in a file. " + (service.keys.length
    ? "Add as many as you like: when one reaches its limit, the next one is used. Keys of the same account often share one limit, so a second service helps more."
    : ""));
  nodes.push(how);
  if (service.keys.length && info.models.length + info.suggested.length) {
    nodes.push(picker(info.models.length ? info.models : [info.suggested], model.provider === id ? model.model : info.suggested,
      (m) => ({ provider: id, model: m })));
  }
  if (info.problem) nodes.push(problem(info.problem));
  if (service.own) nodes.push(row("You added this service.", "Remove service", async () => {
    try { showModel(await api("DELETE", "/api/services/" + id)); connect(); } catch (e) { box.append(problem(e.message)); }
  }));
  box.replaceChildren(...nodes);
}

async function fillCloud(place, wanted) {
  let list;
  try { list = await api("GET", "/api/services"); } catch (e) { return place.replaceChildren(problem(e.message)); }
  const choose = el("select"), box = el("div"), line = el("div", undefined, "line");
  choose.setAttribute("aria-label", "Service");
  choose.append(...list.map((s) => new Option(s.name + (s.keys.length ? ` (${s.keys.length} ${s.keys.length === 1 ? "key" : "keys"})` : ""), s.id)),
    new Option("Another service…", ""));
  const show = () => {
    box.dataset.service = choose.value;
    if (choose.value) return fillService(box, choose.value);
    const url = el("input"), add = el("button", "Add service", "main"), l = el("div", undefined, "line");
    url.placeholder = "https://api.example.com/v1";
    url.setAttribute("aria-label", "Address of the service");
    add.onclick = async () => {
      box.querySelector(".problem")?.remove();
      try { fillCloud(place, (await api("POST", "/api/services", { url: url.value })).id); } catch (e) { box.append(problem(e.message)); }
    };
    url.onkeydown = (ev) => { if (ev.key === "Enter") add.click(); };
    l.append(url, add);
    box.replaceChildren(el("p", "Any service that works with OpenAI's clients. Use the address from its instructions."), l);
  };
  const withKeys = list.find((s) => s.keys.length);
  choose.value = wanted || (list.some((s) => s.id === model.provider) ? model.provider : withKeys?.id || "nvidia");
  choose.onchange = show;
  line.append(choose);
  place.replaceChildren(line, box);
  show();
}

function connect() {
  const here = el("div"), cloud = el("div"), test = el("div"), off = el("button", "Use test mode");
  off.onclick = () => useModel({ provider: "fake" }, test);
  test.append(el("p", "Repeats what you type, and understands run: and read:. Nothing leaves this computer."), off);
  order = el("div");
  open("Models", part("Who answers", order), part("On this computer", here), part("In the cloud", cloud), part("Test mode, no AI", test));
  fillOrder();
  fillLocal(here);
  fillCloud(cloud);
}
$("connect").onclick = connect;

// Chats
let chats = [];
function chatName(id) {
  const title = chats.find((c) => c.id === id)?.title || "New chat";
  return id === MAIN ? "Main, also on the phone" : title;
}
const elsewhere = (id) => "Asked in another chat: " + chatName(id);
async function listChats() {
  try { chats = await api("GET", "/api/sessions"); } catch { return; }
  // A question can arrive before the name of the chat it belongs to.
  document.querySelectorAll(".approval [data-chat]").forEach((p) => { p.textContent = elsewhere(p.dataset.chat); });
  const ids = [...new Set([MAIN, session, ...chats.map((c) => c.id)])];
  $("chat-list").replaceChildren(...ids.map((id) => new Option(chatName(id), id)));
  $("chat-list").value = session;
}
async function openChat(id) {
  session = id;
  sessionStorage.setItem("chat", id);
  quiet();
  await reload().catch((e) => say("note", e.message));
  $("text").focus();
}
$("chat-list").onchange = () => openChat($("chat-list").value);
// Not randomUUID: some browsers offer that only on https pages.
const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
$("new-chat").onclick = () => openChat(newId());
$("delete-chat").onclick = async () => {
  if (!confirm(`Delete the messages in "${chatName(session)}"? This can't be undone. The audit log keeps its record of actions.`)) return;
  try { await api("DELETE", "/api/sessions/" + session); } catch (e) { say("note", e.message); }
};

async function reload() {
  const wanted = session;
  const [status, messages, approvals] = await Promise.all([
    api("GET", "/api/status"), api("GET", `/api/sessions/${wanted}/messages`), api("GET", "/api/approvals"), listChats()]);
  if (wanted !== session) return; // another chat was opened meanwhile
  showModel(status.model);
  voice = status.voice;
  $("chat").replaceChildren();
  $("approvals").replaceChildren();
  if (messages.length === AT_ONCE) $("chat").append(older(messages[0].id));
  messages.forEach((m) => say(m.role, m.content, false, m.media));
  if (!messages.length) hello();
  approvals.forEach(showApproval);
  busy.clear();
  status.busy.forEach((id) => busy.add(id));
  online = true;
  show();
  $("status").textContent = "Connected" + (status.phone_access ? ", phone access on" : "");
}

// The link is new on every start, so an old tab or a bookmark ends up here.
function signedOut() {
  online = false;
  show();
  $("status").textContent = "Not signed in";
  $("text").disabled = $("form").querySelector("[type=submit]").disabled = $("stop").disabled = true;
  const box = el("div");
  box.id = "hello";
  box.append(el("h2", "Open the new link"), el("p", "Laxmana makes a new private link every time it starts. Go to the terminal window where it is running, and open the whole link it shows, including the part after #."));
  $("hello")?.remove();
  $("chat").append(box);
  toEnd();
}

async function listen() {
  for (;;) {
    try {
      const r = await fetch("/api/events?drafts=1", { headers: { Authorization: "Bearer " + token } });
      if (r.status === 401) return signedOut();
      const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += value;
        let end;
        while ((end = buffer.indexOf("\n\n")) >= 0) {
          const block = buffer.slice(0, end);
          buffer = buffer.slice(end + 2);
          if (block.startsWith("event: ready")) await reload();
          else if (block.startsWith("data: ")) onEvent(JSON.parse(block.slice(6)));
        }
      }
    } catch { /* reconnect below */ }
    $("status").textContent = "Disconnected, retrying…";
    online = false;
    show();
    await new Promise((done) => setTimeout(done, 2000));
  }
}

// Pictures and videos to send. They are made small in this page: a photo from a camera would fill the model's room.
// Of a video, the model gets pictures with their times. Most models can't take a whole video.
const MOST = 16, FROM_VIDEO = 12;
let tray = []; // {name, pictures: [{blob, label}]}
function jpeg(source, width, height, side) {
  const scale = Math.min(1, side / Math.max(width, height), Math.sqrt(2e6 / (width * height)));
  const c = el("canvas"), g = c.getContext("2d");
  c.width = Math.max(1, Math.round(width * scale));
  c.height = Math.max(1, Math.round(height * scale));
  g.fillStyle = "#fff"; // behind see-through pictures
  g.fillRect(0, 0, c.width, c.height);
  g.drawImage(source, 0, 0, c.width, c.height);
  return new Promise((done, fail) => c.toBlob((b) => (b ? done(b) : fail(new Error("This picture could not be read."))), "image/jpeg", 0.85));
}
async function fromPicture(file) {
  let map;
  try { map = await createImageBitmap(file); }
  catch { throw new Error(`This browser can't open ${file.name}. Save it as a JPEG or PNG first.`); }
  try { return [{ blob: await jpeg(map, map.width, map.height, 1536), label: file.name.slice(0, 100) }]; }
  finally { map.close(); }
}
async function fromVideo(file) {
  const v = el("video"), url = URL.createObjectURL(file), pictures = [];
  const until = (name, start) => new Promise((done, fail) => {
    const slow = setTimeout(() => fail(new Error(`${file.name} takes too long to open.`)), 20000);
    v.addEventListener(name, () => { clearTimeout(slow); done(); }, { once: true });
    v.addEventListener("error", () => { clearTimeout(slow); fail(new Error(`This browser can't play ${file.name}. Try an MP4 video.`)); }, { once: true });
    start();
  });
  v.muted = true;
  v.preload = "auto";
  try {
    await until("loadeddata", () => { v.src = url; });
    if (!isFinite(v.duration)) await until("seeked", () => { v.currentTime = 1e7; }); // recordings often don't say how long they are
    const long = isFinite(v.duration) ? v.duration : v.currentTime;
    if (!v.videoWidth) throw new Error(`${file.name} has no picture.`);
    const count = Math.min(FROM_VIDEO, Math.max(2, Math.round(long)));
    for (let i = 0; i < count; i++) {
      const at = ((i + 0.5) * long) / count;
      await until("seeked", () => { v.currentTime = at; });
      const time = long < 10 ? at.toFixed(1) + " seconds" : `${Math.floor(at / 60)}:${String(Math.floor(at % 60)).padStart(2, "0")}`;
      pictures.push({ blob: await jpeg(v, v.videoWidth, v.videoHeight, 768), label: `Video ${file.name.slice(0, 80)} at ${time}` });
    }
    return pictures;
  } finally {
    v.removeAttribute("src");
    v.load();
    URL.revokeObjectURL(url);
  }
}
const inTray = () => tray.reduce((n, item) => n + item.pictures.length, 0);
function showTray() {
  $("tray").replaceChildren(...tray.map((item) => {
    const box = el("div", undefined, "thumb"), img = el("img"), off = el("button", "×"), url = URL.createObjectURL(item.pictures[0].blob);
    img.src = url;
    img.alt = item.name;
    img.onload = () => URL.revokeObjectURL(url);
    off.setAttribute("aria-label", "Remove " + item.name);
    off.onclick = () => { tray = tray.filter((x) => x !== item); showTray(); $("text").focus(); };
    box.append(img, off);
    if (item.pictures.length > 1) box.append(el("small", item.pictures.length + " pictures"));
    return box;
  }));
}
async function addFiles(files) {
  $("attach").disabled = true;
  for (const file of files) {
    const video = file.type.startsWith("video/");
    try {
      if (!video && !file.type.startsWith("image/")) throw new Error(`${file.name} is not a picture or a video. For other files, put them in your Documents folder and say their name.`);
      if (inTray() + (video ? 2 : 1) > MOST) throw new Error(`One message can have ${MOST} pictures. A video counts as up to ${FROM_VIDEO}.`);
      const pictures = await (video ? fromVideo : fromPicture)(file);
      tray.push({ name: file.name, pictures: pictures.slice(0, MOST - inTray()) });
      showTray();
    } catch (e) { say("note", e.message); }
  }
  $("attach").disabled = false;
  $("text").focus();
}
$("attach").onclick = () => $("files").click();
$("files").onchange = () => { const files = [...$("files").files]; $("files").value = ""; addFiles(files); };
$("text").onpaste = (ev) => {
  const files = [...ev.clipboardData.files];
  if (files.length && !ev.clipboardData.getData("text/plain")) { ev.preventDefault(); addFiles(files); }
};
const page = document.querySelector("main"), brings = (ev) => ev.dataTransfer?.types.includes("Files");
page.ondragover = (ev) => { if (brings(ev)) { ev.preventDefault(); page.classList.add("drop"); } };
page.ondragleave = (ev) => { if (!page.contains(ev.relatedTarget)) page.classList.remove("drop"); };
page.ondrop = (ev) => { if (brings(ev)) { ev.preventDefault(); page.classList.remove("drop"); addFiles([...ev.dataTransfer.files]); } };

async function upload(chat, picture) {
  const r = await fetch(`/api/media?session_id=${chat}&label=${encodeURIComponent(picture.label)}`,
    { method: "POST", headers: { Authorization: "Bearer " + token, "Content-Type": picture.blob.type }, body: picture.blob });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Error " + r.status);
  return data.id;
}

// The microphone. What was said goes into the message box, where the user reads it before sending. It never answers a
// question on a card.
const LONGEST = 120; // seconds
async function wav(blob) {
  const decoded = await new OfflineAudioContext(1, 1, 16000).decodeAudioData(await blob.arrayBuffer());
  const mix = new OfflineAudioContext(1, Math.max(1, decoded.length), 16000), from = mix.createBufferSource();
  from.buffer = decoded;
  from.connect(mix.destination);
  from.start();
  const wave = (await mix.startRendering()).getChannelData(0), size = wave.length * 2, view = new DataView(new ArrayBuffer(44 + size));
  const word = (at, text) => [...text].forEach((c, i) => view.setUint8(at + i, c.charCodeAt(0)));
  word(0, "RIFF"); view.setUint32(4, 36 + size, true); word(8, "WAVEfmt "); view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); view.setUint16(22, 1, true); view.setUint32(24, 16000, true); view.setUint32(28, 32000, true);
  view.setUint16(32, 2, true); view.setUint16(34, 16, true); word(36, "data"); view.setUint32(40, size, true);
  let loudest = 0;
  wave.forEach((v, i) => { loudest = Math.max(loudest, Math.abs(v)); view.setInt16(44 + i * 2, Math.max(-1, Math.min(1, v)) * 32767, true); });
  return { blob: new Blob([view], { type: "audio/wav" }), loudest };
}
async function record() {
  quiet();
  let stream;
  try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
  catch { return say("note", "The microphone could not be used. Connect one, and allow it for this page in the browser."); }
  const recorder = new MediaRecorder(stream), parts = [], context = new AudioContext(), ear = context.createAnalyser(), began = Date.now();
  const wave = new Float32Array(ear.fftSize);
  context.createMediaStreamSource(stream).connect(ear);
  const timer = setInterval(() => {
    ear.getFloatTimeDomainData(wave);
    $("mic").style.setProperty("--loud", Math.min(1, Math.sqrt(wave.reduce((n, v) => n + v * v, 0) / wave.length) * 6).toFixed(2));
    const seconds = Math.floor((Date.now() - began) / 1000);
    $("mic-time").textContent = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
    if (seconds >= LONGEST) recording?.end(true);
  }, 80);
  recorder.ondataavailable = (e) => parts.push(e.data);
  recording = {
    end(use) {
      recording = null;
      clearInterval(timer);
      recorder.onstop = () => {
        stream.getTracks().forEach((t) => t.stop()); // turns the browser's microphone sign off
        context.close();
        if (use) heard(new Blob(parts, { type: recorder.mimeType }));
      };
      recorder.stop();
      $("mic").classList.remove("on");
      $("mic-time").textContent = "";
      show();
    },
  };
  recorder.start();
  $("mic").classList.add("on");
  show();
}
async function heard(blob) {
  $("mic").disabled = true;
  $("mic-time").textContent = "…";
  try {
    const { blob: file, loudest } = await wav(blob);
    if (loudest < 0.01) throw new Error("I heard nothing. Check that the right microphone is on and not muted.");
    const r = await fetch("/api/listen", { method: "POST", headers: { Authorization: "Bearer " + token, "Content-Type": "audio/wav" }, body: file });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Error " + r.status);
    if (!data.text) throw new Error("I heard no words.");
    const box = $("text"), before = box.value.trimEnd();
    box.value = (before ? before + " " : "") + data.text;
    box.focus();
  } catch (e) { say("note", e.message); }
  $("mic").disabled = false;
  $("mic-time").textContent = "";
}
$("mic").onclick = () => {
  if (recording) return recording.end(true);
  if (!voice.listen) return voicePanel("Choose first who turns your speech into text.");
  record();
};

// Who listens and who speaks: an app on this computer, or a cloud service.
function voiceForm(kind, place, info) {
  const hears = kind === "listen", now = info[kind], choose = el("select"), box = el("div"), line = el("div", undefined, "line");
  choose.setAttribute("aria-label", hears ? "Who turns speech into text" : "Who reads aloud");
  choose.append(new Option(hears ? "Off" : "A voice installed on this computer", ""), new Option("An app on this computer", "local"),
    ...info.services.map((s) => new Option(s.name + (s.key_saved ? "" : " (no key yet)"), s.id)));
  choose.value = now.provider || "";
  const field = (grid, label, value, hint) => {
    const input = el("input"), name = el("label", label);
    input.id = `${kind}-${label.toLowerCase()}`;
    name.htmlFor = input.id;
    input.value = value || "";
    input.placeholder = hint || "";
    grid.append(name, input);
    return input;
  };
  const save = (label, body) => {
    const b = el("button", label, "main");
    b.onclick = async () => {
      box.querySelectorAll(".problem, .done").forEach((n) => n.remove());
      b.disabled = true;
      b.textContent = "Checking…";
      try {
        voice = await api("POST", "/api/voice/" + kind, body());
        box.append(el("p", !choose.value ? "Saved." : hears ? "Ready. Press the microphone next to the message box." : "Ready. This is how it sounds.", "done"));
        if (!hears && choose.value) { quiet(); await speakWith(["Hello. This is how I sound."]); }
      } catch (e) { box.append(problem(e.message)); }
      b.disabled = false;
      b.textContent = label;
    };
    return b;
  };
  const fill = () => {
    const id = choose.value, mine = now.provider === id ? now : {}, known = info.services.find((s) => s.id === id) || {}, grid = el("div", undefined, "fields");
    if (!id && hears) return box.replaceChildren(el("p", "The microphone button is not used.", "quiet"), save("Turn off", () => ({ provider: "" })));
    if (!id) {
      const list = el("select"), voices = localVoices();
      list.setAttribute("aria-label", "Voice");
      list.append(...voices.map((v) => new Option(`${v.name} (${v.lang})`, v.name)));
      if (localVoice()) list.value = localVoice().name;
      list.onchange = () => { localStorage.setItem("voice", list.value); quiet(); speakHere("Hello. This is how I sound."); };
      return box.replaceChildren(voices.length ? list : el("p", "This browser has none. Install one in your system's settings, or choose another way."),
        el("p", "Nothing leaves this computer.", "quiet"), save("Use this", () => ({ provider: "" })));
    }
    const about = el("p", "", "quiet"), parts = [about, grid];
    let address, list;
    if (id === "local") {
      about.textContent = "Nothing leaves this computer. Works with apps that know OpenAI's speech requests, such as "
        + (hears ? "Speaches or LocalAI." : "Speaches, Kokoro-FastAPI or LocalAI.");
      address = field(grid, "Address", (mine.url || (hears ? "127.0.0.1:8000" : "127.0.0.1:8880")).replace(/^http:\/\/|\/v1$/g, ""));
    } else about.textContent = `${hears ? "What you say into the microphone" : "The text of every answer that is read aloud"} is sent to ${known.name}.`
      + (known.key_saved ? "" : " Press the Model button first and add a key.");
    const model = field(grid, "Model", mine.model || known[kind], hears ? "Systran/faster-whisper-small" : "kokoro");
    const extra = hears ? field(grid, "Language", mine.language, "Empty: it finds out. Or en, te, hi…") : field(grid, "Voice", mine.voice || known.voice, "af_heart");
    if (address) {
      list = el("datalist");
      list.id = kind + "-models";
      model.setAttribute("list", list.id);
      const look = async () => { list.replaceChildren(...(await api("GET", "/api/voice/models?address=" + encodeURIComponent(address.value)).catch(() => [])).map((m) => new Option(m, m))); };
      address.onchange = look;
      look();
      parts.push(list);
    }
    parts.push(save("Check and use", () => ({ provider: id, model: model.value.trim(), url: address?.value || "", [hears ? "language" : "voice"]: extra.value.trim() })));
    box.replaceChildren(...parts);
  };
  choose.onchange = fill;
  line.append(choose);
  place.replaceChildren(line, box);
  fill();
}
async function voicePanel(why) {
  const ears = el("div"), mouth = el("div"), pace = el("select");
  pace.setAttribute("aria-label", "Speed");
  pace.append(...[0.8, 1, 1.15, 1.3, 1.5].map((n) => new Option(n === 1 ? "Normal speed" : `${n} times as fast`, n)));
  pace.value = speed();
  pace.onchange = () => localStorage.setItem("speed", pace.value);
  open("Voice", ...(why ? [el("p", why)] : []), part("Speech to text", ears), part("Reading answers aloud", mouth, pace),
    el("p", "What you say goes into the message box, so you can read it before you send it. A spoken yes never answers a question on a card.", "quiet"));
  try {
    const info = await api("GET", "/api/voice");
    voiceForm("listen", ears, info);
    voiceForm("speak", mouth, info);
  } catch (e) { ears.replaceChildren(problem(e.message)); }
}
$("show-voice").onclick = () => voicePanel();

let sending = false;
$("form").onsubmit = async (ev) => {
  ev.preventDefault();
  const text = $("text").value.trim(), items = tray, chat = session;
  if (sending || !(text || items.length)) return;
  sending = true;
  try {
    const body = { session_id: chat, text };
    if (items.length) body.media = await Promise.all(items.flatMap((item) => item.pictures).map((p) => upload(chat, p)));
    await api("POST", "/api/chat", body);
    if ($("text").value.trim() === text) $("text").value = "";
    tray = tray.filter((item) => !items.includes(item));
    showTray();
  } catch (e) { say("note", e.message); }
  sending = false;
};
$("text").onkeydown = (ev) => {
  if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); $("form").requestSubmit(); }
};
const stop = () => {
  quiet();
  return api("POST", `/api/sessions/${session}/stop`).catch((e) => say("note", e.message));
};
$("stop").onclick = stop;
let lastEsc = 0;
document.addEventListener("keydown", (ev) => {
  if (ev.key !== "Escape" || ev.repeat || ev.isComposing || $("panel").open) return;
  if (recording) return recording.end(false);
  if (ev.timeStamp - lastEsc < 600) { lastEsc = 0; stop(); } else lastEsc = ev.timeStamp;
});
$("menu").onclick = () => $("menu").setAttribute("aria-expanded", $("menu").closest("aside").classList.toggle("open"));
$("close").onclick = () => $("panel").close();

function open(title, ...nodes) {
  $("panel-body").replaceChildren(el("h2", title), ...nodes);
  if (!$("panel").open) $("panel").showModal();
}
function row(text, label, action) {
  const r = el("div", undefined, "row");
  r.append(el("span", text));
  if (label) { const b = el("button", label); b.onclick = action; r.append(b); }
  return r;
}
const guard = (fn) => () => fn().catch((e) => open("Not available", el("p", e.message)));

// Phone: turning access on, pairing, and the phones that may get in.
const phonePanel = guard(async () => {
  const [info, list] = await Promise.all([api("GET", "/api/phone"), api("GET", "/api/devices")]);
  const place = el("div"), paired = list.filter((d) => !d.revoked);
  const change = async (button, on, address = "") => {
    place.querySelector(".problem")?.remove();
    button.disabled = true;
    try {
      const now = await api("POST", "/api/phone", { on, address });
      $("status").textContent = "Connected" + (now.on ? ", phone access on" : "");
      await phonePanel();
      if (on && !paired.length) $("start-pairing")?.click();
    } catch (e) { button.disabled = false; place.append(problem(e.message)); }
  };
  const app = el("a", "How to get the app");
  app.href = "https://github.com/venkattejaa/laxmana#get-laxmana";
  app.target = "_blank";
  app.rel = "noreferrer";
  if (!info.on) {
    const go = el("button", "Turn on phone access", "main"), where = el("select"), line = el("div", undefined, "line");
    where.setAttribute("aria-label", "Network");
    where.append(...info.addresses.map((a) => new Option(`${a.name}: ${a.address}`, a.address)));
    go.onclick = () => change(go, true, where.value);
    line.append(...(info.addresses.length > 1 ? [where] : []), go);
    place.append(el("p", "Chat and answer Laxmana's questions from your phone, while both are on the same network. Only phones you pair get in, "
      + "and what they send is encrypted."), line, el("p", "If your firewall asks, allow it for private networks.", "quiet"));
  } else {
    const pair = el("button", "Pair a phone", "main"), off = el("button", "Turn off phone access"), line = el("div", undefined, "line"), code = el("div");
    pair.id = "start-pairing";
    pair.onclick = async () => {
      try {
        const p = await api("POST", "/api/pair/start"), img = el("img");
        img.src = p.qr;
        img.alt = "Pairing QR code";
        code.replaceChildren(el("p", "Scan this with the phone's camera. It works once, for 5 minutes."), img, el("pre", p.link));
      } catch (e) { code.replaceChildren(problem(e.message)); }
    };
    off.onclick = () => change(off, false);
    line.append(pair, off);
    place.append(el("p", "On, at " + info.url.replace("https://", "") + "."), line, code);
  }
  app.className = "quiet";
  open("Phone", place, part("Paired phones", ...(paired.length ? paired.map((d) => row(d.name, "Remove",
    async () => { await api("DELETE", "/api/devices/" + d.id); phonePanel(); })) : [el("p", "None yet.")])), app);
});
$("pair").onclick = phonePanel;
const memory = guard(async () => {
  const list = await api("GET", "/api/memory");
  open("Memory", ...(list.length ? list.map((m) => row(m.fact, "Forget",
    async () => { await api("DELETE", "/api/memory/" + m.id); memory(); })) : [el("p", "Nothing saved yet.")]));
});
const reminders = guard(async () => {
  const list = await api("GET", "/api/reminders");
  open("Reminders", ...(list.length ? list.map((r) => row(`${new Date(r.due * 1000).toLocaleString()}  ${r.message}`, "Cancel",
    async () => { await api("DELETE", "/api/reminders/" + r.id); reminders(); })) : [el("p", "Nothing waiting.")]));
});
$("show-reminders").onclick = reminders;
$("show-files").onclick = guard(async () => {
  const list = await api("GET", "/api/files");
  open("Files Laxmana changed", el("p", "Restore brings back the copy from before the last change. You see the difference first."),
    ...(list.length ? list.map((f) => row(`${f.path}  (${f.why} ${f.at})`, "Restore", async () => {
      try { await api("POST", "/api/files/restore", { session_id: session, path: f.path }); $("panel").close(); }
      catch (e) { open("Not available", el("p", e.message)); }
    })) : [el("p", "None yet.")]));
});
$("show-instructions").onclick = guard(async () => {
  const box = el("textarea"), save = el("button", "Save");
  box.rows = 8;
  box.maxLength = 2000;
  box.className = "wide";
  box.setAttribute("aria-label", "Instructions");
  box.value = (await api("GET", "/api/instructions")).text;
  save.onclick = guard(async () => { await api("POST", "/api/instructions", { text: box.value }); $("panel").close(); });
  open("Instructions", el("p", "Laxmana follows these in every chat. It can't change them itself. Don't put passwords here."), box, save);
});
$("show-memory").onclick = memory;
$("show-audit").onclick = guard(async () => {
  const list = await api("GET", "/api/audit");
  open("Audit log", ...list.map((a) => row(`${new Date(a.at * 1000).toLocaleString()}  ${a.tool}  ${a.outcome}  (${a.who})  ${a.args}`)));
});
listen();
