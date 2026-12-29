"use strict";
// Start, login, tabs and buttons.

// A visitor sees the front page first. Somebody who was watching goes straight to the password.
function showLogin(front = !state) {
  connection++;
  state = null;
  lost = false;
  events = [];
  clearFeed();
  $("app").hidden = true;
  $("connection").hidden = true;
  $("alerts").replaceChildren();
  alerts.clear();
  document.body.dataset.level = "";
  document.title = "FireGuard AI";
  document.querySelectorAll("dialog[open]").forEach((dialog) => dialog.close());
  if (sound.siren) { sound.siren.stop(); sound.siren = null; }
  if (front) showLanding(); else enter();
}

function enter() {
  stopReplay();
  $("landing").hidden = $("boot").hidden = true;
  $("login").hidden = false;
  window.scrollTo(0, 0);
  $("password").focus();
}

async function showApp() {
  stopReplay();
  $("landing").hidden = $("login").hidden = $("boot").hidden = true;
  $("app").hidden = false;
  settings = await call("GET", "/settings?opened=1").catch(() => null);
  showSite();
  if (settings && settings.language !== language) setLanguage(settings.language);
  if (isShown("agent")) loadAgent().catch(() => {});
}

// On a wide screen the agent works beside the cameras, so both tabs are one view.
const isShown = (name) => tab === name || (wide.matches && ["live", "agent"].includes(name) && ["live", "agent"].includes(tab));

function openTab(name) {
  tab = name;
  $("main").dataset.tab = document.body.dataset.tab = name;
  markTab();
  window.scrollTo(0, 0);
  refreshTab();
}

function markTab() {
  const current = wide.matches && tab === "agent" ? "live" : tab;
  for (const button of $("tabs").children) {
    if (button.dataset.tab === current) button.setAttribute("aria-current", "page"); else button.removeAttribute("aria-current");
  }
}

function refreshTab() {
  if (!state) return;
  if (tab === "events") run(() => loadEvents())();
  if (tab === "settings") run(loadSettings)();
  if (isShown("agent")) run(loadAgent)();
}

const actions = {
  language: () => {
    setLanguage(language === "so" ? "en" : "so");
    if (state) return call("PUT", "/settings", { language });
  },
  theme: () => setTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"),
  logout: async () => { await call("POST", "/logout"); showLogin(true); },
  sound: async () => {
    if (!sound.buffers.siren) await sound.prepare();
    await sound.context.resume();
    sound.beep(); // so that the person hears that it works
    renderSound();
  },
  enter,
  landing: showLanding,
  replay: playReplay,
  search: openSearch,
  agent: () => { openTab("agent"); $("chat-text").focus(); },
  "all-events": () => openTab("events"),
  "reload-model": () => call("POST", "/model/reload"),
  "test-telegram": testTelegram,
  "retry-agent": async () => { await call("POST", "/agent/retry"); if (isShown("agent")) await loadAgent(); },
  "first-camera": () => openCamera(null),
  "add-camera": () => openCamera(null),
  "reset-engine": () => fillEngine(settings.engine_defaults),
  close: (event) => event.target.closest("dialog").close(),
};

async function start() {
  setTheme(recall("theme") === "light" ? "light" : "dark");
  // The icons are part of the page, so that they also show when the server is gone.
  const [sprite, words] = await Promise.all([fetch("icons.svg").then((r) => r.text()), fetch("i18n.json").then((r) => r.json())]);
  $("icons").append(document.importNode(new DOMParser().parseFromString(sprite, "image/svg+xml").documentElement, true));
  texts = words;
  language = recall("language") === "en" ? "en" : "so";
  translate();
  $("boot").textContent = t("boot");
  openTab("live");
  zoneDrawing();
  followFeed();

  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-action]");
    if (button) run(() => actions[button.dataset.action](event))();
    else if (event.target instanceof HTMLDialogElement) event.target.close(); // beside the dialog
  });
  document.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") { event.preventDefault(); openSearch(); }
  });
  document.addEventListener("visibilitychange", () => document.body.classList.toggle("asleep", document.hidden));
  wide.addEventListener("change", () => { markTab(); refreshTab(); });
  $("tabs").addEventListener("click", (event) => { const button = event.target.closest("[data-tab]"); if (button) openTab(button.dataset.tab); });
  $("event-camera").addEventListener("change", run(() => loadEvents()));
  $("event-kind").addEventListener("change", run(() => loadEvents()));
  $("more-events").addEventListener("click", run(() => loadEvents(true)));
  $("search-text").addEventListener("input", showFound);
  $("search-text").addEventListener("keydown", searchKeys);
  $("camera-form").elements.enabled.addEventListener("change", (event) => { $("camera-off").hidden = event.target.checked; });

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
    settings = await call("PUT", "/settings", { local_sound: $("local-sound").checked, agent_enabled: $("agent-enabled").checked,
      retention_days: Number($("retention").value), site_name: $("site-name").value });
    showSite();
    say(t("saved"));
  });
  $("engine-form").onsubmit = run(async () => {
    settings = await call("PUT", "/settings", { engine: engineValues() });
    say(t("saved"));
  });

  renderSound();
  sound.prepare().then(renderSound).catch(() => {}); // some browsers allow sound at once
  connect();
}
start();
