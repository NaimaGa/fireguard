"use strict";
// FireGuard AI dashboard. Plain JavaScript, no build step. Loaded in this order:
// core, live, agent, events, settings, search, landing, app.
// All text comes from i18n.json. Names from the user are only ever set as text, never as HTML.

const $ = (id) => document.getElementById(id);

let texts = {};
let language = "so";
let state = null;          // last message from the server
let settings = null;
let tab = "live";
let skew = 0;              // server clock minus this clock, in seconds

const calm = matchMedia("(prefers-reduced-motion: reduce)");
const wide = matchMedia("(min-width: 75rem)");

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

function icon(name, className = "") {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", "#icon-" + name);
  svg.setAttribute("class", "icon " + className);
  svg.setAttribute("aria-hidden", "true");
  svg.append(use);
  return svg;
}
const LEVELS = ["NORMAL", "WATCH", "WARNING", "ALARM"];
const LEVEL_ICON = { NORMAL: "shield-check", WATCH: "eye", WARNING: "triangle-alert", ALARM: "flame" };
const isLevel = (label) => LEVELS.includes(label);
const levelIcon = (label) => LEVEL_ICON[label] ?? "video-off";
const levelName = (label) => t((isLevel(label) ? "level." : "status.") + label);
const levelClass = (label) => (isLevel(label) ? label : "OFFLINE");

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
  $("message").hidden = !text;
  clearTimeout(messageTimer);
  messageTimer = setTimeout(() => { $("message").hidden = true; }, 8000);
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

const serverNow = () => Date.now() / 1000 + skew;

// ------------------------------------------------------ language and theme

function translate() {
  document.documentElement.lang = language;
  for (const node of document.querySelectorAll("[data-i18n]")) node.textContent = t(node.dataset.i18n);
  for (const node of document.querySelectorAll("[data-i18n-alt]")) node.alt = t(node.dataset.i18nAlt);
  for (const node of document.querySelectorAll("[data-i18n-placeholder]")) node.placeholder = t(node.dataset.i18nPlaceholder);
  for (const node of document.querySelectorAll("[data-i18n-label]")) {
    node.setAttribute("aria-label", t(node.dataset.i18nLabel));
    if (node.tagName === "BUTTON") node.title = t(node.dataset.i18nLabel);
  }
  $("language-code").textContent = language === "so" ? "EN" : "SO";
  buildSettingsMenu();
  if (!$("landing").hidden) drawReplay();
}

const remember = (key, value) => { try { localStorage.setItem(key, value); } catch { /* private window */ } };
const recall = (key) => { try { return localStorage.getItem(key); } catch { return null; } };

function setLanguage(next) {
  language = next;
  remember("language", next);
  $("message").hidden = true;
  translate();
  renderSound();
  if (!state) return;
  cards.forEach((card) => card.box.remove());
  cards.clear();
  $("cameras").dataset.count = ""; // so that the large place is given again
  clearFeed();
  renderState();
  loadLatest().catch(() => {});
  refreshTab();
}

function setTheme(next) {
  document.documentElement.dataset.theme = next;
  remember("theme", next);
  document.querySelectorAll('[data-action="theme"]').forEach((button) =>
    button.replaceChildren(icon(next === "dark" ? "sun" : "moon")));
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
  $("sound-chip").replaceChildren(icon(sound.on ? "volume-2" : "volume-x"));
  const label = t(sound.on ? "sound.on" : "sound.off_short");
  $("sound-chip").title = label;
  $("sound-chip").setAttribute("aria-label", label);
  $("sound-chip").classList.toggle("off", !sound.on);
  sound.follow();
}

// ------------------------------------------------------------- connection

let connection = 0;
let lostTimer;
let lost = false;

const mustLogIn = () => fetch("/api/session", { cache: "no-store" }).then((r) => r.json()).then((s) => !s.valid).catch(() => false);

async function connect() {
  const mine = ++connection;
  const refused = await mustLogIn();
  if (mine !== connection) return;
  if (refused) return showLogin();
  const socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  let heard = Date.now();
  const watch = setInterval(() => {
    if (Date.now() - heard < 5000) return;
    if (mine === connection && state && !lost) showLost(); // closing can take long on a dead network
    socket.close();
  }, 1000);
  socket.onmessage = (event) => {
    if (mine !== connection) return;
    heard = Date.now();
    clearTimeout(lostTimer);
    lostTimer = null;
    $("connection").hidden = true;
    lost = false;
    const first = !state;
    state = JSON.parse(event.data);
    skew = state.time - Date.now() / 1000;
    if (first || $("app").hidden) showApp();
    renderState();
  };
  socket.onclose = (event) => {
    clearInterval(watch);
    if (mine !== connection) return;
    if (event.code === 4401) return showLogin();
    if (state) showLost(); else $("boot").textContent = t("boot.failed");
    setTimeout(connect, 2000);
  };
}

