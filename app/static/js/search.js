"use strict";
// Ctrl+K: jump to a camera, an event, a setting or an action.

let found = [];
let chosen = 0;
let searchable = [];

async function openSearch() {
  if (!state || $("search-dialog").open) return;
  $("search-text").value = "";
  searchable = searchItems([]);
  $("search-dialog").showModal();
  showFound();
  try {
    searchable = searchItems(await call("GET", "/events?fire_only=true&limit=50"));
    if ($("search-dialog").open) showFound();
  } catch { /* cameras and settings can still be found */ }
}

function searchItems(list) {
  const action = (icon, key, work) => ({ kind: "search.action", icon, name: t(key), work });
  return [
    ...state.cameras.map((c) => ({ kind: "search.camera", icon: "cctv", name: c.name, more: `${c.location} ${levelName(c.label)}`,
      work: () => { openTab("live"); const { box } = cards.get(c.id); box.scrollIntoView({ block: "center" }); box.classList.add("pointed"); setTimeout(() => box.classList.remove("pointed"), 1600); } })),
    ...["live", "agent", "events", "settings"].map((name) => ({ kind: "search.action", icon: "chevron-right", name: t("nav." + name), work: () => openTab(name) })),
    ...[...document.querySelectorAll("#tab-settings .group")].map((group) => ({ kind: "search.setting", icon: group.dataset.icon,
      name: group.querySelector("h2").textContent, work: () => { openTab("settings"); setTimeout(() => openGroup(group.id), 80); } })),
    ...Object.values(GROUPS).flat().map((name) => ({ kind: "search.setting", icon: "sliders-horizontal", name: `${t(settingGroup(name))}: ${t(name)}`, more: t("help." + name),
      work: async () => { openTab("settings"); await loadSettings(); const input = $("engine-form").elements[name]; input.focus(); input.scrollIntoView({ block: "center" }); } })),
    ...list.map((event) => ({ kind: "search.event", icon: levelIcon(event.highest_level), name: `${levelName(event.highest_level)}, ${event.camera_name ?? ""}`,
      more: `${day(event.started_at)} ${clock(event.started_at)} ${event.camera_location ?? ""} ${event.label ? t(event.label === "real_fire" ? "events.real" : "events.false") : ""}`,
      work: () => openEvent(event.id) })),
    action("plus", "camera.add", () => { openTab("settings"); openCamera(null); }),
    ...(sound.on ? [] : [action("volume-2", "sound.enable", actions.sound)]),
    action("languages", "language.other", actions.language),
    action("moon", "theme", actions.theme),
    action("log-out", "logout", actions.logout),
  ];
}

const plain = (text) => text.toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "");

function showFound() {
  const wanted = plain($("search-text").value).split(/\s+/).filter(Boolean);
  found = searchable.filter((item) => {
    const text = plain(`${item.name} ${item.more ?? ""} ${t(item.kind)}`);
    return wanted.every((word) => text.includes(word));
  }).slice(0, 12);
  chosen = 0;
  $("search-list").replaceChildren(...(found.length ? found.map((item, i) => el("li", { id: "found-" + i, role: "option", onclick: () => choose(i) },
    icon(item.icon), el("span", {}, el("b", {}, item.name), item.more?.trim() ? el("small", {}, item.more) : ""), el("small", { className: "kind" }, t(item.kind))))
    : [el("li", { className: "nothing" }, t("search.none"))]));
  point();
}

function point() {
  [...$("search-list").children].forEach((node, i) => node.setAttribute("aria-selected", String(i === chosen)));
  $("search-text").setAttribute("aria-activedescendant", found.length ? "found-" + chosen : "");
  $("search-list").children[chosen]?.scrollIntoView({ block: "nearest" });
}

function choose(i) {
  $("search-dialog").close();
  if (found[i]) run(found[i].work)();
}

function searchKeys(event) {
  const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
  if (step && found.length) { event.preventDefault(); chosen = (chosen + step + found.length) % found.length; point(); }
  if (event.key === "Enter") { event.preventDefault(); choose(chosen); }
}
