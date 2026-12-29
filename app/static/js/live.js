"use strict";
// The cameras, the alert banner and everything in the top bar.

const LIVE_GAP_MS = 150;
const cards = new Map();
let focusId = null;        // the camera that is large because of an alert

// Never leave an old green status on the screen.
function showLost() {
  lost = true;
  $("connection").hidden = $("app").hidden;
  for (const card of cards.values()) { setStatus(card, "LOST"); hidePicture(card); }
  renderOverall();
  tick();
  if (!lostTimer) lostTimer = setTimeout(() => sound.beep(), 8000);
}

// ----------------------------------------------------------------- a tile

const HELP = { offline: "help.camera.offline", blocked: "help.camera.blocked", connecting: "help.camera.starting" };

function setStatus(card, label) {
  if (card.label === label) return;
  card.label = label;
  card.box.dataset.level = levelClass(label);
  card.status.replaceChildren(icon(levelIcon(label)), el("span", {}, levelName(label)));
}

function hidePicture(card) {
  card.image.hidden = true;
  card.none.hidden = false;
  card.view.hidden = true;
  card.seq = -1;
  const camera = card.current;
  const key = [card.label, camera?.health, camera?.reason, camera?.enabled, lost].join("|");
  if (card.why === key) return;
  card.why = key;
  const waiting = !lost && camera?.enabled && camera.health === "ok";
  card.none.replaceChildren(icon(waiting || (!lost && camera?.health === "connecting") ? "loader-circle" : "video-off"),
    el("strong", {}, waiting ? t("live.no_picture") : levelName(card.label)),
    camera?.reason && !lost ? el("span", {}, fromServer(camera.reason)) : "",
    el("p", {}, t(lost ? "help.camera.lost" : !camera?.enabled ? "help.camera.disabled"
      : waiting ? "live.loading" : HELP[camera.health] ?? "live.loading")));
}

function makeCard(camera) {
  const card = { id: camera.id, seq: -1, url: null, current: camera };
  card.status = el("div", { className: "level" });
  card.image = el("img", { alt: camera.name, hidden: true });
  card.none = el("div", { className: "no-picture" });
  // The area of the picture itself: corners, detections and ignore zones are placed in it.
  card.view = el("div", { className: "view", hidden: true }, el("i"), el("i"), el("i"), el("i"));
  card.name = el("h3");
  card.place = el("p", { className: "place" });
  card.fps = el("p", { className: "fps" });
  card.notice = el("p", { className: "zone-notice", hidden: true }, icon("ban"), t("zones.notice"));
  card.lens = el("div", { className: "lens" }, card.image, card.view, card.none);
  card.box = el("article", { className: "camera" }, card.lens,
    el("div", { className: "strip" }, card.status, el("div", { className: "who" }, card.name, card.place), card.fps, card.notice));
  $("cameras").append(card.box);
  cards.set(camera.id, card);
  new ResizeObserver(() => placeView(card)).observe(card.lens);
  refreshPicture(card);
  return card;
}

// Asks for the next picture only after the last one arrived, so nothing piles up.
async function refreshPicture(card) {
  while (cards.get(card.id) === card) {
    const started = Date.now();
    if (isShown("live") && !document.hidden && state && !lost) {
      try {
        const reply = await fetch(`/api/cameras/${card.id}/live?boxes=false&after=${card.seq}`);
        if (reply.status === 200) {
          const blob = await reply.blob();
          const old = card.url;
          card.url = URL.createObjectURL(blob);
          card.image.src = card.url;
          await card.image.decode().catch(() => {});
          if (old) URL.revokeObjectURL(old);
          const { health, enabled } = card.current;
          if (!lost && enabled && health !== "offline") {
            card.seq = Number(reply.headers.get("X-Frame"));
            card.found = JSON.parse(reply.headers.get("X-Detections") ?? "[]");
            card.image.hidden = card.view.hidden = false;
            card.none.hidden = true;
            card.why = null;
            placeView(card);
          }
        }
      } catch { /* the status shows the lost connection */ }
    }
    await new Promise((done) => setTimeout(done, Math.max(30, LIVE_GAP_MS - (Date.now() - started))));
  }
  if (card.url) URL.revokeObjectURL(card.url);
}

// The picture may have bars around it; everything is placed on the picture itself.
function pictureArea(holder, image) {
  const { clientWidth: width, clientHeight: height } = holder;
  const scale = Math.min(width / image.naturalWidth, height / image.naturalHeight);
  const w = image.naturalWidth * scale, h = image.naturalHeight * scale;
  return { left: (width - w) / 2, top: (height - h) / 2, width: w, height: h };
}

function place(node, area) {
  for (const side of ["left", "top", "width", "height"]) node.style[side] = area[side] + "px";
}

function placeView(card) {
  if (!card.image.naturalWidth || card.image.hidden) return;
  // On a phone the tile takes the shape of the video.
  card.box.style.setProperty("--ratio", card.image.naturalWidth / card.image.naturalHeight);
  const area = pictureArea(card.lens, card.image);
  place(card.view, area);
  const old = [...card.view.querySelectorAll(".found")];
  // Only the surest smoke and the surest fire carry a label, so that labels do not cover each other.
  const found = [...(card.found ?? [])].sort((a, b) => b.confidence - a.confidence);
  const surest = ["fire", "smoke"].map((label) => found.find((f) => f.label === label));
  old.slice(found.length).forEach((node) => node.remove());
  found.forEach((detection, i) => {
    const [x1, y1, x2, y2] = detection.box;
    const node = old[i] ?? card.view.appendChild(el("div", {}, el("span")));
    node.className = "found " + detection.label;
    place(node, { left: x1 * area.width, top: y1 * area.height, width: (x2 - x1) * area.width, height: (y2 - y1) * area.height });
    node.firstChild.hidden = !surest.includes(detection);
    node.firstChild.textContent = `${t("box." + detection.label)} ${Math.round(detection.confidence * 100)}%`;
    node.classList.toggle("inside", y1 * area.height < 26);
    node.classList.toggle("end", x1 * area.width > area.width - 90);
  });
  placeZones(card.view, { left: 0, top: 0, width: area.width, height: area.height }, card.current.ignore_zones);
}

function placeZones(holder, area, zones) {
  const old = [...holder.querySelectorAll(".zone")];
  old.slice(zones.length).forEach((node) => node.remove());
  zones.forEach((zone, i) => place(old[i] ?? holder.appendChild(el("div", { className: "zone" })), {
    left: area.left + zone.x1 * area.width, top: area.top + zone.y1 * area.height,
    width: (zone.x2 - zone.x1) * area.width, height: (zone.y2 - zone.y1) * area.height,
  }));
}

// -------------------------------------------------------------- the state

function renderState() {
  const ids = new Set(state.cameras.map((camera) => camera.id));
  for (const [id, card] of cards) if (!ids.has(id)) { card.box.remove(); cards.delete(id); }
  for (const camera of state.cameras) {
    const card = cards.get(camera.id) ?? makeCard(camera);
    card.current = camera;
    setStatus(card, camera.label);
    card.name.textContent = card.image.alt = camera.name;
    card.place.textContent = [camera.location, camera.reason ? fromServer(camera.reason) : ""].filter(Boolean).join(", ");
    card.fps.textContent = camera.enabled && camera.fps ? `${camera.fps.toFixed(1)} FPS` : "";
    card.notice.hidden = !camera.ignore_zones.length;
    if (card.image.hidden || camera.health === "offline" || !camera.enabled) hidePicture(card);
  }
  arrange();
  $("no-cameras").hidden = state.cameras.length > 0;
  $("cameras").hidden = !state.cameras.length;
  $("watched").textContent = state.cameras.length
    ? t("watched", { n: state.cameras.filter((c) => c.monitoring).length, total: state.cameras.length }) : "";
  $("model").hidden = state.model.ready;
  const trouble = ["no_connection", "bad_token", "conflict"].includes(state.telegram);
  $("telegram-trouble").hidden = !trouble;
  if (trouble) $("telegram-trouble").querySelector("span").textContent = t("telegram." + state.telegram);
  $("agent-trouble").hidden = state.agent !== "offline";
  renderOverall();
  renderAgentChip();
  renderAlerts();
  tick();
  sound.follow();
  followEvents();
}

const rank = (camera) => (camera.level === "ALARM" ? 4 : 0) + (camera.level === "WARNING" ? 2 : 0) + (camera.acknowledged ? 0 : 1);

// The affected camera grows into the large place; the others stay visible beside it.
function arrange() {
  const cameras = state.cameras;
  const urgent = cameras.filter((c) => c.level === "WARNING" || c.level === "ALARM")
    .sort((a, b) => rank(b) - rank(a) || a.since - b.since);
  // Stays where it is unless another camera is clearly more urgent, so that the picture does not jump.
  const now = urgent.find((c) => c.id === focusId);
  const next = now && urgent[0].level === now.level ? now.id : urgent[0]?.id ?? null;
  const box = $("cameras");
  if (next === focusId && box.dataset.count === String(cameras.length)) return;
  const move = !calm.matches && !document.hidden && cameras.length > 1 && box.dataset.count;
  const before = move ? new Map([...cards.values()].map((card) => [card, card.box.getBoundingClientRect()])) : null;
  focusId = next;
  box.dataset.count = cameras.length;
  box.classList.toggle("focused", next !== null && cameras.length > 1);
  for (const card of cards.values()) card.box.classList.toggle("affected", card.id === next);
  before?.forEach((old, card) => {
    const at = card.box.getBoundingClientRect();
    if (!old.width || !at.width) return;
    card.box.animate([{ transformOrigin: "0 0", transform: `translate(${old.left - at.left}px, ${old.top - at.top}px) scale(${old.width / at.width}, ${old.height / at.height})` },
      { transformOrigin: "0 0", transform: "none" }], { duration: 240, easing: "cubic-bezier(.2, .8, .2, 1)" });
  });
}

function overall() {
  if (lost || !state) return "LOST";
  const worst = LEVELS.findLast((level) => state.cameras.some((c) => c.level === level));
  if (worst && worst !== "NORMAL") return worst;
  if (!state.cameras.length) return "NONE";
  return state.cameras.every((c) => c.label === "NORMAL") ? "NORMAL" : "PROBLEM";
}

function renderOverall() {
  const level = overall();
  document.body.dataset.level = levelClass(level);
  const chip = $("overall");
  if (chip.dataset.shown === level + language) return;
  chip.dataset.shown = level + language;
  chip.dataset.level = levelClass(level);
  chip.replaceChildren(icon(level === "NONE" ? "cctv" : level === "LOST" ? "wifi-off" : levelIcon(level)),
    el("span", {}, level === "NONE" ? t("overall.none") : level === "PROBLEM" ? t("overall.problem") : levelName(level)));
}

function renderAgentChip() {
  const status = state.agent === "ok" && agentBusy ? "busy" : state.agent;
  $("agent-short").textContent = t("agent.short." + status);
  $("agent-chip").dataset.status = status;
  $("agent-chip").title = t("agent.title");
}

// Once a second: the clock and how long an alert has lasted.
function tick() {
  if (!state) return;
  $("clock").textContent = lost ? "--:--:--" : clock(serverNow());
  for (const node of document.querySelectorAll("[data-since]")) node.textContent = duration(serverNow() - Number(node.dataset.since));
}
setInterval(() => { if (!document.hidden) tick(); }, 1000);

// ------------------------------------------------------------- the banner

const alerts = new Map();
const acknowledged = new Map();   // event id -> { at, by }

// The live state says that somebody acknowledged; the event knows who and when.
async function findAcknowledgement(id) {
  if (acknowledged.has(id)) return;
  acknowledged.set(id, null);
  try {
    const event = await call("GET", "/events/" + id);
    if (!event.acknowledged_at) throw new Error("not saved yet");
    acknowledged.set(id, { at: event.acknowledged_at, by: event.acknowledged_by });
    if (state) renderAlerts();
  } catch { setTimeout(() => acknowledged.delete(id), 1500); }
}

function renderAlerts() {
  const active = state.cameras.filter((c) => c.level === "WARNING" || c.level === "ALARM");
  active.sort((a, b) => rank(b) - rank(a) || a.since - b.since);
  for (const [id, alert] of alerts) if (!active.some((c) => c.id === id)) { alert.box.remove(); alerts.delete(id); }
  let changed = false;
  for (const camera of active) {
    if (camera.acknowledged && camera.event_id) findAcknowledgement(camera.event_id); else acknowledged.delete(camera.event_id);
    const seen = camera.acknowledged ? acknowledged.get(camera.event_id) : null;
    // Built again only on a change, so the button never disappears under a finger.
    const key = [camera.level, camera.acknowledged, seen?.at, camera.name, camera.location, camera.since, language].join("|");
    const old = alerts.get(camera.id);
    if (old?.key === key) continue;
    const since = camera.since ?? state.time;
    const who = seen?.by && seen.by !== "dashboard" ? "alert.acked_by" : "alert.acked";
    const box = el("section", { className: `alert ${camera.level}${camera.acknowledged ? " acked" : " loud"}` },
      icon(levelIcon(camera.level), "sign"),
      el("strong", { className: "what" }, levelName(camera.level)),
      el("div", { className: "where" }, el("b", {}, camera.location || camera.name),
        camera.location ? el("span", {}, camera.name) : ""),
      el("div", { className: "when" }, el("b", { "data-since": since, "aria-hidden": "true" }, duration(serverNow() - since)),
        el("span", {}, t("alert.since", { time: clock(since) }))),
      el("p", { className: "do" }, t(camera.level === "ALARM" ? "alarm.do" : "warning.do")),
      camera.acknowledged
        ? el("p", { className: "seen-by" }, icon("check"),
          el("span", {}, el("b", {}, seen ? t(who, { name: seen.by, time: clock(seen.at) }) : ""), t("alert.acked_note")))
        : el("button", {
          type: "button", className: "acknowledge",
          onclick: run(() => call("POST", `/cameras/${camera.id}/acknowledge`, { level: camera.level })),
        }, icon("check"), t("acknowledge")));
    old?.box.remove();
    alerts.set(camera.id, { key, box });
    changed = true;
    if (!camera.acknowledged && old?.level !== camera.level) {
      $("announce").textContent = t(camera.level === "ALARM" ? "alarm.message" : "warning.message",
        { camera: camera.name, location: camera.location || "-", time: clock(since) });
    }
    alerts.get(camera.id).level = camera.level;
  }
  if (changed) {
    active.forEach((camera, i) => {
      const { box } = alerts.get(camera.id);
      if ($("alerts").children[i] !== box) $("alerts").insertBefore(box, $("alerts").children[i] ?? null);
    });
  }
  const top = active[0];
  document.body.classList.toggle("must-acknowledge", active.some((c) => !c.acknowledged));
  document.title = top ? `${levelName(top.level)} ${top.location || top.name}` : "FireGuard AI";
}
