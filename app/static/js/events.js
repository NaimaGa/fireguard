"use strict";
// The list of events, the newest ones under the video, and one event with its pictures.

let events = [];
let eventsKey = "";
const PAGE = 30;
const LATEST = 4;

// Reload the lists when an incident starts, rises or ends.
function followEvents() {
  const key = state.cameras.map((c) => [c.event_id, c.level, c.acknowledged].join(":")).join();
  if (key === eventsKey) return;
  eventsKey = key;
  loadLatest().catch(() => {});
  if (tab === "events") loadEvents().catch(() => {});
}

const eventPlace = (event) => [event.camera_name, event.camera_location].filter(Boolean).join(", ");
const eventImage = (event, eager) => (event.snapshot_path
  ? el("img", { src: snapshotUrl(event.id, event.snapshot_path.split("/")[1]), alt: "", loading: eager ? "eager" : "lazy" }) : icon("image"));
const mark = (level) => el("span", { className: "chip", "data-level": level }, icon(levelIcon(level)), el("span", {}, levelName(level)));

async function loadLatest() {
  const newest = await call("GET", "/events?fire_only=true&limit=" + LATEST);
  $("latest").replaceChildren(...(newest.length ? newest.map((event) => el("li", {},
    el("button", { type: "button", "aria-label": `${levelName(event.highest_level)}, ${eventPlace(event)}, ${clock(event.started_at)}`,
      onclick: run(() => openEvent(event.id)) },
    el("span", { className: "thumb" }, eventImage(event, true)),
    el("span", { className: "facts" }, mark(event.highest_level),
      el("span", { className: "when" }, day(event.started_at) === day(serverNow()) ? clock(event.started_at) : `${day(event.started_at)} ${clock(event.started_at).slice(0, 5)}`),
      event.ended_at ? "" : el("span", { className: "now" }, t("events.now"))))))
    : [el("li", { className: "nothing" }, icon("shield-check"), t("events.empty"))]));
}

async function loadEvents(more = false) {
  const camera = $("event-camera").value;
  const cameras = state?.cameras ?? [];
  $("event-camera").replaceChildren(el("option", { value: "" }, t("events.all")),
    ...cameras.map((c) => el("option", { value: String(c.id) }, c.name)));
  $("event-camera").value = cameras.some((c) => String(c.id) === camera) ? camera : "";
  if (!events.length) $("events").replaceChildren(el("li", { className: "nothing" }, icon("loader-circle"), t("events.loading")));
  const query = new URLSearchParams({ limit: PAGE, fire_only: fireOnly() });
  if ($("event-camera").value) query.set("camera_id", $("event-camera").value);
  if (more && events.length) query.set("before_id", events.at(-1).id);
  const page = await call("GET", "/events?" + query);
  events = more ? [...events, ...page] : page;
  $("more-events").hidden = page.length < PAGE;
  $("no-events").hidden = events.length > 0;
  drawEvents();
}

const fireOnly = () => $("event-kind").value === "fire";

// A label can take an event off the list, or bring it back.
function saveLabel(saved) {
  events = events.map((e) => (e.id === saved.id ? saved : e))
    .filter((e) => !fireOnly() || e.label === "real_fire" || (e.highest_level !== "WATCH" && !(e.label && e.ended_at)));
  $("no-events").hidden = events.length > 0;
  drawEvents();
  loadLatest().catch(() => {});
}

function drawEvents() {
  let date = "";
  $("events").replaceChildren(...events.flatMap((event) => {
    const today = day(event.started_at);
    const head = today === date ? [] : [el("li", { className: "day" }, today)];
    date = today;
    return [...head, eventRow(event)];
  }));
}

function labelButtons(event, saved) {
  const label = (value, key, name) => el("button", {
    type: "button", "aria-pressed": String(event.label === value),
    onclick: run(async () => saved(await call("POST", `/events/${event.id}/label`, { label: event.label === value ? null : value }))),
  }, icon(name), el("span", {}, t(key)));
  return el("fieldset", { className: "label" }, el("legend", {}, t("events.question")),
    el("div", {}, label("real_fire", "events.real", "flame"), label("false_alarm", "events.false", "ban")));
}

function eventFacts(event) {
  const missed = event.highest_level !== "WATCH" && !event.acknowledged_at;
  return [
    el("p", { className: "when" }, clock(event.started_at), el("span", {},
      event.ended_at ? t("events.lasted", { time: duration(event.ended_at - event.started_at) }) : t("events.now"))),
    el("p", {}, t("events.confidence", { n: Math.round(event.max_confidence * 100) })),
    event.acknowledged_by ? el("p", {}, event.acknowledged_by === "dashboard" ? t("events.by_dashboard") : t("events.by", { name: event.acknowledged_by })) : "",
    missed ? el("p", { className: "danger" }, t("events.not_acknowledged")) : "",
  ];
}

function eventRow(event) {
  return el("li", { className: "event", "data-level": event.highest_level },
    el("button", { type: "button", className: "thumb", "aria-label": t("events.open"), onclick: run(() => openEvent(event.id)) }, eventImage(event)),
    el("div", { className: "facts" }, mark(event.highest_level), el("h3", {}, eventPlace(event)), ...eventFacts(event)),
    labelButtons(event, saveLabel));
}

const snapshotUrl = (id, name) => `/api/events/${id}/snapshots/${encodeURIComponent(name)}`;

async function openEvent(id) {
  const event = await call("GET", "/events/" + id);
  const head = (shown) => $("event-head").replaceChildren(mark(shown.highest_level), el("h3", {}, eventPlace(shown)),
    el("p", { className: "hint" }, `${day(shown.started_at)}, ${t("events.count", { n: event.snapshots.length })}`), ...eventFacts(shown),
    labelButtons(shown, (saved) => {
      head(saved);
      saveLabel(saved);
    }));
  head(event);
  $("pictures").replaceChildren(...event.snapshots.map((name) => el("img", { src: snapshotUrl(id, name), alt: "", loading: "lazy" })));
  $("report").hidden = !event.report;
  $("report-text").textContent = event.report ?? "";
  if (!$("pictures-dialog").open) $("pictures-dialog").showModal();
  $("pictures-dialog").scrollTop = 0;
}
