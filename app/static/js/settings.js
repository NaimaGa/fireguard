"use strict";
// Settings, grouped. Each value says what it does, and warns when it weakens the protection.

function buildSettingsMenu() {
  $("settings-menu").replaceChildren(...[...document.querySelectorAll("#tab-settings .group")].map((group) =>
    el("button", { type: "button", className: "quiet", onclick: () => openGroup(group.id) },
      icon(group.dataset.icon), el("span", {}, group.querySelector("h2").textContent))));
}
function openGroup(id) {
  $(id).scrollIntoView({ behavior: calm.matches ? "auto" : "smooth", block: "start" });
}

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
// For these a higher value means later or fewer warnings; for clear_s it is a lower one.
const WEAKER_LOW = ["clear_s"];
const NO_WARNING = ["growth_window_s"];
const isPercent = (name) => !name.endsWith("_s");
const shown = (name, value) => (isPercent(name) ? Math.round(value * 100) : value);

async function loadSettings() {
  const [cameras, loaded] = await Promise.all([call("GET", "/cameras"), call("GET", "/settings")]);
  settings = loaded;
  showSite();
  $("camera-list").replaceChildren(...cameras.map((camera) => el("div", {},
    el("div", {}, el("strong", {}, camera.name), el("p", {}, [camera.location, camera.source].filter(Boolean).join(", ")),
      camera.enabled ? "" : el("p", { className: "danger" }, t("camera.off_warning"))),
    el("button", { type: "button", onclick: () => openCamera(camera) }, icon("pencil"), t("camera.edit")),
    el("button", { type: "button", className: "quiet", onclick: run(async () => {
      if (!confirm(t("camera.delete_question", { camera: camera.name }))) return;
      await call("DELETE", "/cameras/" + camera.id);
      await loadSettings();
    }) }, icon("trash-2"), t("delete")))));
  $("zone-list").replaceChildren(...cameras.map((camera) => el("div", {},
    el("div", {}, el("strong", {}, camera.name), el("p", {}, t("settings.zones_count", { n: camera.ignore_zones.length }))),
    el("button", { type: "button", disabled: !camera.enabled, onclick: run(() => openZones(camera)) }, icon("pencil"), t("camera.edit")))));
  $("local-sound").checked = settings.local_sound;
  $("agent-enabled").checked = settings.agent_enabled;
  $("retention").value = settings.retention_days;
  $("site-name").value = settings.site_name;
  fillEngine(settings.engine);
  contactsKey = "";
  await Promise.all([loadTelegram(), loadProposals()]);
}

function showSite() {
  $("site").textContent = settings?.site_name ?? "";
}

let contactsKey = "";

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
  const key = JSON.stringify([contacts, info.strangers, language]);
  if (key === contactsKey) return; // built again only on a change, so that the keyboard keeps its place
  contactsKey = key;
  $("no-contacts").hidden = contacts.length > 0;
  $("contacts").replaceChildren(...contacts.map((person, i) => {
    const swapped = [...contacts];
    if (i) [swapped[i - 1], swapped[i]] = [swapped[i], swapped[i - 1]];
    return el("div", {},
      el("span", { className: "order" }, String(i + 1)),
      el("div", {}, el("strong", {}, person.name), i === 0 ? el("p", {}, t("contact.first")) : ""),
      i ? el("button", { type: "button", "aria-label": t("contact.up", person), onclick: save(swapped) }, icon("arrow-up"), t("contact.up_short")) : "",
      el("button", { type: "button", className: "quiet", "aria-label": t("contact.remove", person),
        onclick: save(contacts.filter((c) => c !== person)) }, t("contact.remove_short")));
  }));
  $("strangers").replaceChildren(...(info.strangers.length ? [el("p", {}, t("telegram.strangers")),
    el("div", { className: "buttons" }, ...info.strangers.map((person) =>
      el("button", { type: "button", className: "primary", onclick: save([...contacts, person]) }, icon("plus"), t("contact.add", person))))] : []));
}
// A new person appears by itself while the settings are open.
setInterval(() => { if (tab === "settings" && state && !lost && !document.hidden) loadTelegram().catch(() => {}); }, 4000);

async function testTelegram() {
  $("test-result").replaceChildren();
  const results = await call("POST", "/telegram/test");
  $("test-result").replaceChildren(...results.map(({ name, error }) => el("p", { className: error ? "error" : "" },
    t(!error ? "telegram.sent_to" : error === "not_started" ? "telegram.error.not_started" : "telegram.error.other", { name }))));
}

function weakens(name, value) {
  const usual = shown(name, settings.engine_defaults[name]);
  if (NO_WARNING.includes(name)) return false;
  return WEAKER_LOW.includes(name) ? value < usual : value > usual;
}

function fillEngine(values) {
  $("engine-fields").replaceChildren(...Object.entries(GROUPS).map(([title, names]) =>
    el("fieldset", {}, el("legend", {}, t(title)), ...names.map((name) => {
      const [low, high] = settings.engine_limits[name];
      const unit = t(isPercent(name) ? "unit.%" : "unit.s");
      const warning = el("small", { className: "danger", hidden: !weakens(name, shown(name, values[name])) },
        icon("triangle-alert"), t("settings.weaker"));
      return el("label", { className: "field" },
        el("span", {}, el("b", {}, t(name)), el("small", {}, t("help." + name)), warning),
        el("span", { className: "number" }, el("input", { type: "number", name, min: shown(name, low), max: shown(name, high),
          step: isPercent(name) ? 1 : "any", value: shown(name, values[name]), required: true,
          oninput: (event) => { warning.hidden = !weakens(name, Number(event.target.value)); } }), unit,
        el("small", {}, t("settings.default", { value: `${shown(name, settings.engine_defaults[name])} ${unit}` }))));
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
  $("camera-off").hidden = form.elements.enabled.checked;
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

const zoneArea = () => pictureArea($("zones-picture"), $("zones-picture").querySelector("img"));

function renderZones(draft) {
  placeZones($("zones-picture"), zoneArea(), draft ? [...zones, draft] : zones);
  if (draft) return;
  $("zones-list").replaceChildren(...(zones.length ? zones.map((_, i) => el("button", {
    type: "button", onclick: () => { zones.splice(i, 1); renderZones(); },
  }, icon("x"), t("zones.remove", { n: i + 1 }))) : [el("p", {}, t("zones.none"))]));
}

function zoneDrawing() {
  const holder = $("zones-picture");
  let start = null, draft = null;
  const point = (event) => {
    const area = zoneArea(), box = holder.getBoundingClientRect();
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

