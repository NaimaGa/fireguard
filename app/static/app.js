"use strict";
// FireGuard AI dashboard. Plain JavaScript, no build step.
// All text comes from i18n.json. Names from the user are only ever set as text, never as HTML.

const $ = (id) => document.getElementById(id);
const LIVE_GAP_MS = 150;

let texts = {};
let language = "so";
let state = null;          // last message from the server
let settings = null;
let tab = "live";

// ---------------------------------------------------------------- helpers

function t(key, values = {}) {
  const text = texts[language][key] ?? texts.en[key] ?? key;
  return text.replace(/\{(\w+)\}/g, (all, name) => values[name] ?? all);
}
// Short messages that the server sends in English.
const fromServer = (text) => texts[language].server[text] ?? text;

function el(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (name in node && name !== "list") node[name] = value;
    else node.setAttribute(name, value);
  }
  node.append(...children.filter((child) => child !== null && child !== ""));
  return node;
}

async function call(method, path, body) {
  const reply = await fetch("/api" + path, {
    method,
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await reply.json().catch(() => ({}));
  if (reply.status === 401 && path !== "/login") showLogin();
  if (!reply.ok) throw new Error(fromServer(typeof data.detail === "string" ? data.detail : reply.statusText));
  return data;
}

let messageTimer;
function say(text) {
  $("message").textContent = text;
  clearTimeout(messageTimer);
  messageTimer = setTimeout(() => { $("message").textContent = ""; }, 8000);
}
// Runs an action; an error appears next to the form, or in the message line.
const run = (work, place) => async (event) => {
  event?.preventDefault();
  if (place) place.textContent = "";
  try { await work(event); } catch (error) {
    if (place) place.textContent = fromServer(error.message); else say(fromServer(error.message));
  }
};

const two = (n) => String(n).padStart(2, "0");
const clock = (seconds) => { const d = new Date(seconds * 1000); return `${two(d.getHours())}:${two(d.getMinutes())}:${two(d.getSeconds())}`; };
const day = (seconds) => { const d = new Date(seconds * 1000); return `${two(d.getDate())}/${two(d.getMonth() + 1)}/${d.getFullYear()}`; };
const duration = (seconds) => { const s = Math.max(0, Math.round(seconds)); return `${s >= 3600 ? Math.floor(s / 3600) + ":" : ""}${two(Math.floor(s / 60) % 60)}:${two(s % 60)}`; };

// --------------------------------------------------------------- language

function translate() {
  document.documentElement.lang = language;
  for (const node of document.querySelectorAll("[data-i18n]")) node.textContent = t(node.dataset.i18n);
}

function setLanguage(next) {
  language = next;
  try { localStorage.setItem("language", next); } catch { /* private window */ }
  $("message").textContent = "";
  translate();
  if (state) { cards.forEach((card) => card.box.remove()); cards.clear(); renderState(); }
  if (tab === "events") loadEvents();
  if (tab === "settings") loadSettings();
  if (tab === "agent") { agentKey = ""; loadAgent(); }
}

// ------------------------------------------------------------------ sound

const sound = {
  context: null, buffers: {}, siren: null, beeped: new Set(),

  get on() { return this.context?.state === "running"; },

  async prepare() {
    this.context = new AudioContext();
    this.context.onstatechange = () => renderSound();
    await Promise.all(["siren", "beep"].map(async (name) => {
      const data = await (await fetch(name + ".wav")).arrayBuffer();
      this.buffers[name] = await this.context.decodeAudioData(data);
    }));
  },
  play(name, loop) {
    const source = this.context.createBufferSource();
    source.buffer = this.buffers[name];
    source.loop = loop;
    source.connect(this.context.destination);
    source.start();
    return source;
  },
  beep() { if (this.on && this.buffers.beep) this.play("beep", false); },
  // Follows the server. If the connection is lost, a running siren keeps running.
  follow() {
    if (!this.on || !this.buffers.siren || !state) return;
    const loud = state.sound === "siren";
    if (loud && !this.siren) this.siren = this.play("siren", true);
    if (!loud && this.siren) { this.siren.stop(); this.siren = null; }
    for (const camera of state.cameras) {
      if (camera.sound === "beep" && !this.beeped.has(camera.event_id)) {
        this.beeped.add(camera.event_id);
        this.beep();
      }
    }
  },
};

function renderSound() {
  $("sound").hidden = sound.on;
  sound.follow();
}

// ------------------------------------------------------------- connection

let connection = 0;
let lostTimer;

function connect() {
  const mine = ++connection;
  const socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  let heard = Date.now();
  const watch = setInterval(() => { if (Date.now() - heard > 5000) socket.close(); }, 1000);
  socket.onmessage = (event) => {
    if (mine !== connection) return;
    heard = Date.now();
    clearTimeout(lostTimer);
    lostTimer = null;
    $("connection").hidden = true;
    const first = !state;
    state = JSON.parse(event.data);
    if (first || $("app").hidden) showApp();
    renderState();
  };
  socket.onclose = (event) => {
    clearInterval(watch);
    if (mine !== connection) return;
    if (event.code === 4401) return showLogin();
    showLost();
    setTimeout(connect, 2000);
  };
}

// Never leave an old green status on the screen.
function showLost() {
  $("connection").hidden = $("app").hidden;
  $("watched").hidden = true;
  for (const card of cards.values()) { setStatus(card, "LOST"); hidePicture(card); }
  if (!lostTimer) lostTimer = setTimeout(() => sound.beep(), 8000);
}

function showLogin() {
  connection++;
  state = null;
  $("app").hidden = true;
  $("connection").hidden = true;
  $("login").hidden = false;
  document.querySelectorAll("dialog[open]").forEach((dialog) => dialog.close());
  if (sound.siren) { sound.siren.stop(); sound.siren = null; }
  $("password").focus();
}

async function showApp() {
  $("login").hidden = true;
  $("app").hidden = false;
  settings = await call("GET", "/settings").catch(() => null);
  if (settings && settings.language !== language) setLanguage(settings.language);
}

// ------------------------------------------------------------------- live

const cards = new Map();

function setStatus(card, label) {
  card.status.textContent = t("status." + label);
  card.status.className = "status " + (["NORMAL", "WATCH", "WARNING", "ALARM"].includes(label) ? label : "unknown");
}

function hidePicture(card) {
  card.image.hidden = true;
  card.none.hidden = false;
  card.seq = -1;
  card.picture.querySelectorAll(".zone").forEach((node) => node.remove());
}

function makeCard(camera) {
  const card = { id: camera.id, seq: -1, url: null, zones: "" };
  card.status = el("div");
  card.image = el("img", { alt: camera.name, hidden: true });
  card.none = el("span", {}, t("live.no_picture"));
  card.picture = el("div", { className: "picture" }, card.image, card.none);
  card.name = el("h3");
  card.details = el("p");
  card.notice = el("p", { className: "danger", hidden: true }, t("zones.notice"));
  card.box = el("article", { className: "camera" }, card.status, card.picture,
    el("div", { className: "camera-info" }, card.name, card.details, card.notice));
  $("cameras").append(card.box);
  cards.set(camera.id, card);
  refreshPicture(card);
  return card;
}

// Asks for the next picture only after the last one arrived, so nothing piles up.
async function refreshPicture(card) {
  while (cards.get(card.id) === card) {
    const started = Date.now();
    if (tab === "live" && !document.hidden && state) {
      try {
        const reply = await fetch(`/api/cameras/${card.id}/live?after=${card.seq}`);
        if (reply.status === 200) {
          const blob = await reply.blob();
          card.seq = Number(reply.headers.get("X-Frame"));
          const old = card.url;
          card.url = URL.createObjectURL(blob);
          card.image.src = card.url;
          await card.image.decode().catch(() => {});
          if (old) URL.revokeObjectURL(old);
          card.image.hidden = false;
          card.none.hidden = true;
          placeZones(card.picture, card.image, card.current.ignore_zones);
        }
      } catch { /* the status shows the lost connection */ }
    }
    await new Promise((done) => setTimeout(done, Math.max(30, LIVE_GAP_MS - (Date.now() - started))));
  }
  if (card.url) URL.revokeObjectURL(card.url);
}

// The picture may have black bars around it; zones are placed on the picture itself.
function pictureArea(holder, image) {
  const { clientWidth: width, clientHeight: height } = holder;
  const scale = Math.min(width / image.naturalWidth, height / image.naturalHeight);
  const w = image.naturalWidth * scale, h = image.naturalHeight * scale;
  return { left: (width - w) / 2, top: (height - h) / 2, width: w, height: h };
}

function placeZones(holder, image, zones) {
  const old = [...holder.querySelectorAll(".zone")];
  if (!zones.length && !old.length) return;
  const area = pictureArea(holder, image);
  old.slice(zones.length).forEach((node) => node.remove());
  zones.forEach((zone, i) => {
    const node = old[i] ?? holder.appendChild(el("div", { className: "zone" }));
    node.style.left = `${area.left + zone.x1 * area.width}px`;
    node.style.top = `${area.top + zone.y1 * area.height}px`;
    node.style.width = `${(zone.x2 - zone.x1) * area.width}px`;
    node.style.height = `${(zone.y2 - zone.y1) * area.height}px`;
  });
}

function renderState() {
  const ids = new Set(state.cameras.map((camera) => camera.id));
  for (const [id, card] of cards) if (!ids.has(id)) { card.box.remove(); cards.delete(id); }
  for (const camera of state.cameras) {
    const card = cards.get(camera.id) ?? makeCard(camera);
    card.current = camera;
    setStatus(card, camera.label);
    card.name.textContent = camera.name;
    card.image.alt = camera.name;
    card.details.textContent = [camera.location, camera.enabled ? t("live.fps", { n: camera.fps }) : "",
      camera.reason ? fromServer(camera.reason) : ""].filter(Boolean).join(", ");
    card.notice.hidden = !camera.ignore_zones.length;
    if (camera.health === "offline" || !camera.enabled) {
      hidePicture(card);
    }
  }
  $("no-cameras").hidden = state.cameras.length > 0;
  $("watched").hidden = !state.cameras.length;
  $("watched").textContent = t("watched", { n: state.cameras.filter((c) => c.monitoring).length, total: state.cameras.length });
  $("model").hidden = state.model.ready;
  const trouble = ["no_connection", "bad_token", "conflict"].includes(state.telegram);
  $("telegram-trouble").hidden = !trouble;
  if (trouble) $("telegram-trouble").textContent = t("telegram." + state.telegram);
  $("agent-trouble").hidden = state.agent !== "offline";
  renderAlerts();
  sound.follow();
  followEvents();
}

// ----------------------------------------------------------------- alerts

const alerts = new Map();

function renderAlerts() {
  const active = state.cameras.filter((c) => c.level === "WARNING" || c.level === "ALARM");
  active.sort((a, b) => (b.level === "ALARM") - (a.level === "ALARM"));
  for (const [id, alert] of alerts) if (!active.some((c) => c.id === id)) { alert.box.remove(); alerts.delete(id); }
  for (const camera of active) {
    // Built again only on a change, so the button never disappears under a finger.
    const key = [camera.level, camera.acknowledged, camera.name, camera.location, camera.since, language].join("|");
    const old = alerts.get(camera.id);
    if (old?.key === key) continue;
    const values = { camera: camera.name, location: camera.location || "-", time: clock(camera.since ?? state.time) };
    const box = el("div", { className: `alert ${camera.level}${camera.acknowledged ? "" : " loud"}` },
      el("div", {}, el("b", {}, t("status." + camera.level)),
        el("p", {}, t(camera.level === "ALARM" ? "alarm.message" : "warning.message", values)),
        camera.acknowledged ? el("p", {}, t("acknowledged")) : ""),
      camera.acknowledged ? "" : el("button", {
        type: "button",
        onclick: run(() => call("POST", `/cameras/${camera.id}/acknowledge`, { level: camera.level })),
      }, t("acknowledge")));
    old?.box.remove();
    if (camera.level === "ALARM") $("alerts").prepend(box); else $("alerts").append(box);
    alerts.set(camera.id, { key, box });
  }
  const worst = active[0];
  document.title = worst ? `${t("status." + worst.level)} (${worst.name})` : "FireGuard AI";
}

// ----------------------------------------------------------------- events

let events = [];
let eventsKey = "";
const PAGE = 30;

// Reload the list when an incident starts, rises or ends.
function followEvents() {
  const key = state.cameras.map((c) => [c.event_id, c.level, c.acknowledged].join(":")).join();
  if (key === eventsKey) return;
  eventsKey = key;
  if (tab === "events") loadEvents();
}

async function loadEvents(more = false) {
  const camera = $("event-camera").value;
  const cameras = state?.cameras ?? [];
  $("event-camera").replaceChildren(el("option", { value: "" }, t("events.all")),
    ...cameras.map((c) => el("option", { value: String(c.id) }, c.name)));
  $("event-camera").value = cameras.some((c) => String(c.id) === camera) ? camera : "";
  const query = new URLSearchParams({ limit: PAGE });
  if ($("event-camera").value) query.set("camera_id", $("event-camera").value);
  if (more && events.length) query.set("before_id", events.at(-1).id);
  const page = await call("GET", "/events?" + query);
  events = more ? [...events, ...page] : page;
  $("more-events").hidden = page.length < PAGE;
  $("no-events").hidden = events.length > 0;
  $("events").replaceChildren(...events.map(eventRow));
}

function eventRow(event) {
  const label = (value, key) => el("button", {
    type: "button", "aria-pressed": String(event.label === value),
    onclick: run(async () => {
      const saved = await call("POST", `/events/${event.id}/label`, { label: event.label === value ? null : value });
      events = events.map((e) => (e.id === event.id ? saved : e));
      $("events").replaceChildren(...events.map(eventRow));
    }),
  }, t(key));
  const lines = [
    `${day(event.started_at)} ${clock(event.started_at)}`,
    event.ended_at ? t("events.lasted", { time: duration(event.ended_at - event.started_at) }) : t("events.now"),
    t("events.confidence", { n: Math.round(event.max_confidence * 100) }),
  ];
  const missed = event.highest_level !== "WATCH" && !event.acknowledged_at;
  return el("li", {},
    el("button", { type: "button", className: "thumb", "aria-label": t("events.open"), onclick: run(() => openPictures(event.id)) },
      event.snapshot_path ? el("img", { src: snapshotUrl(event.id, event.snapshot_path.split("/")[1]), alt: "", loading: "lazy" }) : ""),
    el("div", {},
      el("h3", {}, el("span", { className: "mark " + event.highest_level }, t("level." + event.highest_level)),
        [event.camera_name, event.camera_location].filter(Boolean).join(", ")),
      ...lines.map((line) => el("p", {}, line)),
      event.acknowledged_by ? el("p", {}, t("events.by", { name: event.acknowledged_by })) : "",
      missed ? el("p", { className: "danger" }, t("events.not_acknowledged")) : ""),
    el("fieldset", {}, el("legend", {}, t("events.question")),
      el("div", { className: "buttons" }, label("real_fire", "events.real"), label("false_alarm", "events.false"))));
}

const snapshotUrl = (id, name) => `/api/events/${id}/snapshots/${encodeURIComponent(name)}`;

async function openPictures(id) {
  const event = await call("GET", "/events/" + id);
  $("pictures").replaceChildren(...event.snapshots.map((name) => el("img", { src: snapshotUrl(id, name), alt: "", loading: "lazy" })));
  $("report").hidden = !event.report;
  $("report-text").textContent = event.report ?? "";
  $("pictures-dialog").showModal();
}

// ------------------------------------------------------------------ agent

let agentKey = "";

async function loadAgent() {
  const agent = await call("GET", "/agent");
  const status = agent.status === "ok" && agent.busy ? "busy" : agent.status;
  $("agent-status").textContent = [t("agent.status." + status, { n: agent.max_runs_per_hour }),
    agent.error ? t("agent.error." + agent.error) : ""].filter(Boolean).join(" ");
  $("agent-usage").hidden = !agent.model;
  $("agent-usage").textContent = t("agent.usage", { model: agent.model, n: agent.runs_last_hour,
    max: agent.max_runs_per_hour, in: agent.input_tokens, out: agent.output_tokens });
  const key = `${agent.steps.at(-1)?.id}|${agent.chat.at(-1)?.id}`;
  if (key === agentKey) return; // keep the scroll position and opened details
  agentKey = key;
  $("chat").replaceChildren(...(agent.chat.length ? agent.chat.map((message) => el("div", { className: "bubble " + message.role },
    el("small", {}, `${message.name === "dashboard" ? t("agent.person") : message.name}, ${clock(message.time)}`),
    el("p", {}, message.text))) : [el("p", { className: "hint" }, t("agent.no_chat"))]));
  $("chat").scrollTop = $("chat").scrollHeight;
  $("steps").replaceChildren(...(agent.steps.length ? agent.steps.reverse().map(stepRow)
    : [el("li", {}, el("p", { className: "hint" }, t("agent.no_log")))]));
}

function stepRow(step) {
  const title = step.tool ? t("tool." + step.tool) : step.result ? t("agent.decision") : t("agent.note");
  const where = step.event_id ? `, ${t("agent.event", { n: step.event_id })}` : "";
  return el("li", { className: step.tool ? "" : "decision" },
    el("small", {}, clock(step.time) + where), el("strong", {}, title),
    step.reason ? el("p", {}, step.reason) : "",
    !step.tool && step.result ? el("p", {}, step.result) : "",
    step.tool ? el("details", {}, el("summary", {}, t("agent.details")),
      el("pre", {}, [step.arguments, step.result].filter(Boolean).join("\n"))) : "");
}
setInterval(() => { if (tab === "agent" && state && !document.hidden) loadAgent().catch(() => {}); }, 1500);

async function loadProposals() {
  const { proposals } = await call("GET", "/agent");
  $("no-proposals").hidden = proposals.length > 0;
  const decide = (proposal, approve) => run(async () => { await call("POST", "/proposals/" + proposal.id, { approve }); await loadSettings(); });
  $("proposals").replaceChildren(...proposals.map((proposal) => {
    const { setting, value, current } = proposal.change;
    const unit = setting && t(isPercent(setting) ? "unit.%" : "unit.s");
    return el("div", {},
      el("div", {}, el("strong", {}, setting
        ? t("agent.proposal.setting", { name: `${t(settingGroup(setting))}, ${t(setting)}`,
          old: `${shown(setting, current)} ${unit}`, new: `${shown(setting, value)} ${unit}` })
        : t("agent.proposal.zone", { camera: proposal.camera_name ?? "" })), el("p", {}, proposal.reason)),
      el("button", { type: "button", onclick: decide(proposal, true) }, t("agent.approve")),
      el("button", { type: "button", className: "quiet", onclick: decide(proposal, false) }, t("agent.reject")));
  }));
}
const settingGroup = (name) => Object.keys(GROUPS).find((group) => GROUPS[group].includes(name));

// --------------------------------------------------------------- settings

const GROUPS = {
  "group.confidence": ["smoke_confidence", "fire_confidence"],
  "group.watch": ["watch_window_s", "watch_ratio"],
  "group.warning": ["smoke_warning_window_s", "smoke_warning_ratio", "fire_warning_window_s", "fire_warning_ratio"],
  "group.alarm": ["fire_alarm_window_s", "fire_alarm_ratio", "smoke_sustained_s", "growth_ratio", "growth_window_s"],
  "group.after": ["clear_s", "reminder_s", "next_contact_s"],
};
const isPercent = (name) => !name.endsWith("_s");
const shown = (name, value) => (isPercent(name) ? Math.round(value * 100) : value);

async function loadSettings() {
  const [cameras, loaded] = await Promise.all([call("GET", "/cameras"), call("GET", "/settings")]);
  settings = loaded;
  $("camera-list").replaceChildren(...cameras.map((camera) => el("div", {},
    el("div", {}, el("strong", {}, camera.name), el("p", {}, [camera.location, camera.source].filter(Boolean).join(", "))),
    el("button", { type: "button", onclick: () => openCamera(camera) }, t("camera.edit")),
    el("button", { type: "button", disabled: !camera.enabled, onclick: run(() => openZones(camera)) },
      `${t("camera.zones")} (${camera.ignore_zones.length})`),
    el("button", { type: "button", className: "quiet", onclick: run(async () => {
      if (!confirm(t("camera.delete_question", { camera: camera.name }))) return;
      await call("DELETE", "/cameras/" + camera.id);
      await loadSettings();
    }) }, t("delete")))));
  $("local-sound").checked = settings.local_sound;
  $("agent-enabled").checked = settings.agent_enabled;
  $("retention").value = settings.retention_days;
  fillEngine(settings.engine);
  await Promise.all([loadTelegram(), loadProposals()]);
}

// -- Telegram: people in the order in which they are alerted

async function loadTelegram() {
  const [info, contacts] = await Promise.all([call("GET", "/telegram"), call("GET", "/contacts")]);
  const save = (list) => run(async () => {
    await call("PUT", "/contacts", list.map(({ name, telegram_chat_id }) => ({ name, telegram_chat_id })));
    await loadTelegram();
  });
  $("telegram-setup").hidden = info.connection === "off";
  $("telegram-status").textContent = [t("telegram." + info.connection, { bot: info.bot_name }),
    info.waiting ? t("telegram.waiting", { n: info.waiting }) : "",
    info.last_delivery_s !== null ? t("telegram.last", { n: info.last_delivery_s }) : ""].filter(Boolean).join(" ");
  $("telegram-how").textContent = info.bot_name ? t("telegram.how", { bot: info.bot_name }) : "";
  $("no-contacts").hidden = contacts.length > 0;
  $("contacts").replaceChildren(...contacts.map((person, i) => {
    const swapped = [...contacts];
    if (i) [swapped[i - 1], swapped[i]] = [swapped[i], swapped[i - 1]];
    return el("div", {},
      el("div", {}, el("strong", {}, person.name), i === 0 ? el("p", {}, t("contact.first")) : ""),
      i ? el("button", { type: "button", "aria-label": t("contact.up", person), onclick: save(swapped) }, t("contact.up_short")) : "",
      el("button", { type: "button", className: "quiet", "aria-label": t("contact.remove", person),
        onclick: save(contacts.filter((c) => c !== person)) }, t("contact.remove_short")));
  }));
  $("strangers").replaceChildren(...(info.strangers.length ? [el("p", {}, t("telegram.strangers")),
    el("div", { className: "buttons" }, ...info.strangers.map((person) =>
      el("button", { type: "button", onclick: save([...contacts, person]) }, t("contact.add", person))))] : []));
}
// A new person appears by itself while the settings are open.
setInterval(() => { if (tab === "settings" && state && !document.hidden) loadTelegram().catch(() => {}); }, 4000);

async function testTelegram() {
  $("test-result").replaceChildren();
  const results = await call("POST", "/telegram/test");
  $("test-result").replaceChildren(...results.map(({ name, error }) => el("p", { className: error ? "error" : "" },
    t(!error ? "telegram.sent_to" : error === "not_started" ? "telegram.error.not_started" : "telegram.error.other", { name }))));
}

function fillEngine(values) {
  $("engine-fields").replaceChildren(...Object.entries(GROUPS).map(([title, names]) =>
    el("fieldset", {}, el("legend", {}, t(title)), ...names.map((name) => {
      const [low, high] = settings.engine_limits[name];
      const unit = t(isPercent(name) ? "unit.%" : "unit.s");
      return el("label", { className: "value" },
        el("span", {}, t(name), el("small", {}, t("settings.default", { value: `${shown(name, settings.engine_defaults[name])} ${unit}` }))),
        el("span", {}, el("input", { type: "number", name, min: shown(name, low), max: shown(name, high),
          step: isPercent(name) ? 1 : "any", value: shown(name, values[name]), required: true }), unit));
    }))));
}

const engineValues = () => Object.fromEntries([...$("engine-form").querySelectorAll("input")].map((input) =>
  [input.name, isPercent(input.name) ? Number(input.value) / 100 : Number(input.value)]));

// -- one camera

let editing = null;

function openCamera(camera) {
  editing = camera;
  const form = $("camera-form");
  form.reset();
  form.querySelector(".error").textContent = "";
  $("camera-title").textContent = camera ? camera.name : t("camera.add");
  form.elements.name.value = camera?.name ?? "";
  form.elements.location.value = camera?.location ?? "";
  form.elements.source.value = camera?.source ?? "0";
  form.elements.enabled.checked = camera?.enabled ?? true;
  $("camera-secret").hidden = !camera?.source_has_secret;
  $("camera-dialog").showModal();
}

async function saveCamera() {
  const fields = $("camera-form").elements;
  const body = { name: fields.name.value, location: fields.location.value, source: fields.source.value, enabled: fields.enabled.checked };
  if (editing) await call("PUT", "/cameras/" + editing.id, body); else await call("POST", "/cameras", body);
  $("camera-dialog").close();
  say(t("saved"));
  if (tab === "settings") await loadSettings();
}

// -- ignore zones

let zones = [];

async function openZones(camera) {
  editing = camera;
  zones = [...camera.ignore_zones];
  $("zones-form").querySelector(".error").textContent = "";
  $("zones-title").textContent = t("zones.title", { camera: camera.name });
  const reply = await fetch(`/api/cameras/${camera.id}/live?boxes=false`);
  if (reply.status !== 200) throw new Error(t("live.no_picture"));
  const image = $("zones-picture").querySelector("img");
  if (image.src) URL.revokeObjectURL(image.src);
  image.src = URL.createObjectURL(await reply.blob());
  await image.decode();
  $("zones-dialog").showModal();
  renderZones();
}

function renderZones(draft) {
  const holder = $("zones-picture");
  placeZones(holder, holder.querySelector("img"), draft ? [...zones, draft] : zones);
  if (draft) return;
  $("zones-list").replaceChildren(...(zones.length ? zones.map((_, i) => el("button", {
    type: "button", onclick: () => { zones.splice(i, 1); renderZones(); },
  }, t("zones.remove", { n: i + 1 }))) : [el("p", {}, t("zones.none"))]));
}

function zoneDrawing() {
  const holder = $("zones-picture");
  let start = null, draft = null;
  const point = (event) => {
    const area = pictureArea(holder, holder.querySelector("img")), box = holder.getBoundingClientRect();
    const inside = (value) => Math.min(1, Math.max(0, value));
    return [inside((event.clientX - box.left - area.left) / area.width), inside((event.clientY - box.top - area.top) / area.height)];
  };
  holder.addEventListener("pointerdown", (event) => { start = point(event); draft = null; holder.setPointerCapture(event.pointerId); });
  holder.addEventListener("pointermove", (event) => {
    if (!start) return;
    const [x, y] = point(event);
    draft = { x1: Math.min(start[0], x), y1: Math.min(start[1], y), x2: Math.max(start[0], x), y2: Math.max(start[1], y) };
    renderZones(draft);
  });
  const end = () => {
    if (draft && draft.x2 - draft.x1 > 0.02 && draft.y2 - draft.y1 > 0.02) zones.push(draft);
    start = draft = null;
    renderZones();
  };
  holder.addEventListener("pointerup", end);
  holder.addEventListener("pointercancel", () => { draft = null; end(); });
}

// ---------------------------------------------------------------- actions

function openTab(name) {
  tab = name;
  for (const section of ["live", "events", "agent", "settings"]) $("tab-" + section).hidden = section !== name;
  for (const button of $("tabs").children) {
    if (button.dataset.tab === name) button.setAttribute("aria-current", "page"); else button.removeAttribute("aria-current");
  }
  if (name === "events") run(() => loadEvents())();
  if (name === "settings") run(loadSettings)();
  if (name === "agent") run(loadAgent)();
}

const actions = {
  language: () => {
    setLanguage(language === "so" ? "en" : "so");
    if (state) return call("PUT", "/settings", { language });
  },
  logout: async () => { await call("POST", "/logout"); showLogin(); },
  sound: async () => {
    if (!sound.buffers.siren) await sound.prepare();
    await sound.context.resume();
    sound.beep(); // so that the person hears that it works
    renderSound();
  },
  "reload-model": () => call("POST", "/model/reload"),
  "test-telegram": testTelegram,
  "retry-agent": async () => { await call("POST", "/agent/retry"); if (tab === "agent") await loadAgent(); },
  "first-camera": () => openCamera(null),
  "add-camera": () => openCamera(null),
  "reset-engine": () => fillEngine(settings.engine_defaults),
  close: (event) => event.target.closest("dialog").close(),
};

async function start() {
  texts = await (await fetch("i18n.json")).json();
  try { language = localStorage.getItem("language") === "en" ? "en" : "so"; } catch { /* private window */ }
  translate();
  openTab("live");
  zoneDrawing();

  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-action]");
    if (button) run(() => actions[button.dataset.action](event))();
  });
  $("tabs").addEventListener("click", (event) => { if (event.target.dataset.tab) openTab(event.target.dataset.tab); });
  $("event-camera").addEventListener("change", run(() => loadEvents()));
  $("more-events").addEventListener("click", run(() => loadEvents(true)));

  $("login-form").onsubmit = run(async () => {
    await call("POST", "/login", { password: $("password").value });
    $("password").value = "";
    connect();
  }, $("login-error"));
  $("chat-form").onsubmit = run(async () => {
    await call("POST", "/agent/chat", { text: $("chat-text").value });
    $("chat-text").value = "";
    await loadAgent();
  });
  $("camera-form").onsubmit = run(saveCamera, $("camera-form").querySelector(".error"));
  $("zones-form").onsubmit = run(async () => {
    await call("PUT", "/cameras/" + editing.id, { ignore_zones: zones });
    $("zones-dialog").close();
    say(t("saved"));
    await loadSettings();
  }, $("zones-form").querySelector(".error"));
  $("general-form").onsubmit = run(async () => {
    settings = await call("PUT", "/settings", { local_sound: $("local-sound").checked, agent_enabled: $("agent-enabled").checked, retention_days: Number($("retention").value) });
    say(t("saved"));
  });
  $("engine-form").onsubmit = run(async () => {
    settings = await call("PUT", "/settings", { engine: engineValues() });
    say(t("saved"));
  });

  $("sound").hidden = false;
  sound.prepare().then(renderSound).catch(() => {}); // some browsers allow sound at once
  connect();
}
start();
