"use strict";
// The agent's work and the conversation, together in the order in which they happened.

const feed = new Map();    // key -> element
let feedKey = "";
let agentBusy = false;
let atEnd = true;          // the newest step stays visible until somebody scrolls back

function clearFeed() {
  feed.clear();
  feedKey = "";
  $("feed").replaceChildren();
}

async function loadAgent() {
  const agent = await call("GET", "/agent");
  const status = agent.status === "ok" && agent.busy ? "busy" : agent.status;
  agentBusy = agent.busy;
  renderAgentChip();
  $("tab-agent").dataset.status = status;
  $("agent-status").textContent = [t("agent.status." + status, { n: agent.max_runs_per_hour }),
    agent.error ? t("agent.error." + agent.error) : ""].filter(Boolean).join(" ");
  document.querySelector(".usage").hidden = !agent.model;
  $("agent-usage").textContent = t("agent.usage", { model: agent.model, n: agent.runs_last_hour,
    max: agent.max_runs_per_hour, in: agent.input_tokens, out: agent.output_tokens });
  const key = `${agent.steps.at(-1)?.id}|${agent.chat.at(-1)?.id}|${agent.busy}|${language}`;
  if (key === feedKey) return; // keep the scroll position and opened details
  feedKey = key;
  renderFeed(agent);
}
setInterval(() => { if (isShown("agent") && state && !lost && !document.hidden) loadAgent().catch(() => {}); }, 1500);

function renderFeed(agent) {
  const list = $("feed");
  const first = !feed.size;
  const said = new Set(agent.chat.filter((m) => m.role === "agent").map((m) => m.text));
  const items = [
    ...agent.steps.filter((s) => s.tool || !said.has(s.result)) // an answer is shown once, as a message
      .map((step) => ({ key: "s" + step.id, time: step.time, step })),
    ...agent.chat.map((message) => ({ key: "c" + message.id, time: message.time, message })),
  ].sort((a, b) => a.time - b.time);
  // The oldest messages reach further back than the steps; start where both are known.
  const start = agent.steps.length >= 80 ? agent.steps[0].time : 0;
  const wanted = [];
  let event, trigger;
  for (const item of items.filter((i) => i.time >= start)) {
    const { step } = item;
    if (step && step.event_id !== event) {
      event = step.event_id;
      trigger = null;
      if (event) wanted.push(["e" + item.key, () => el("li", { className: "event-mark" }, t("agent.event", { n: event }), el("span", {}, day(step.time)))]);
    }
    if (step && step.trigger !== trigger) {
      trigger = step.trigger;
      const why = trigger.split(", ").map((name) => t("trigger." + name)).filter((text) => !text.startsWith("trigger.")).join(", ");
      if (why) wanted.push(["t" + item.key, () => el("li", { className: "woken" }, icon("bell"), why)]);
    }
    if (step && !step.tool) trigger = null; // the run is over; the next one says again why it started
    wanted.push([item.key, () => (step ? stepRow(step) : messageRow(item.message))]);
  }
  if (agent.busy) wanted.push(["busy", () => el("li", { className: "busy" }, icon("scan-eye"), t("agent.checking"))]);
  if (!wanted.length) wanted.push(["none", () => el("li", { className: "nothing" }, icon("bot"), t("agent.no_log"))]);

  const keys = new Set(wanted.map(([key]) => key));
  for (const [key, node] of feed) if (!keys.has(key)) { node.remove(); feed.delete(key); }
  wanted.forEach(([key, make], i) => {
    let node = feed.get(key);
    if (!node) {
      node = make();
      if (!first) node.classList.add("new");
      feed.set(key, node);
    }
    if (list.children[i] !== node) list.insertBefore(node, list.children[i] ?? null);
  });
  if (first) atEnd = true;
  if (atEnd) list.scrollTop = list.scrollHeight;
}

function followFeed() {
  const list = $("feed");
  let height = 0;
  list.addEventListener("scroll", () => {
    if (list.clientHeight === height) atEnd = list.scrollHeight - list.scrollTop - list.clientHeight < 80;
  }, { passive: true });
  new ResizeObserver(() => { height = list.clientHeight; if (atEnd) list.scrollTop = list.scrollHeight; }).observe(list);
}

function messageRow(message) {
  const person = message.role === "person";
  return el("li", { className: "bubble " + message.role },
    el("small", {}, `${!person ? t("agent.title") : message.name === "dashboard" ? t("agent.person") : message.name}, ${clock(message.time)}`),
    el("p", {}, message.text));
}

const TOOL_ICON = {
  get_snapshot: "scan-eye", get_recent_frames: "images", get_detections: "activity", get_camera_status: "cctv",
  get_event_history: "history", raise_level: "triangle-alert", send_update: "send", ask_human: "message-circle",
  schedule_recheck: "calendar-clock", save_note: "notebook-pen", propose_setting: "lightbulb", write_report: "file-text",
};

function parse(text) {
  try { return JSON.parse(text); } catch { return null; } // long results are saved shortened
}

// One plain sentence for each tool, made only from what the tool really returned.
function outcome(step) {
  const given = parse(step.arguments) ?? {};
  const result = step.result ?? "";
  if (result.startsWith("ERROR")) return { text: t("step.failed") };
  switch (step.tool) {
    case "get_snapshot": {
      const status = parse(result.replace(/ \[\d+ picture\(s\)\]$/, ""));
      if (!status) return {};
      const list = status.found_now.map((item) => {
        const [label, confidence] = item.split(" ");
        return `${t("box." + label)} ${Math.round(confidence * 100)}%`;
      }).join(", ");
      return { text: list ? t("step.found", { list }) : t("step.found_none") };
    }
    case "get_recent_frames": {
      const [, n, s] = /^(\d+) frames, oldest first: (\d+) s/.exec(result) ?? [];
      return n ? { text: t("step.frames", { n, s }) } : {};
    }
    case "get_detections": {
      const periods = parse(result)?.periods;
      if (!periods) return {};
      const frames = periods.reduce((sum, p) => sum + p.frames, 0);
      const lines = ["smoke", "fire"].flatMap((label) => {
        const hits = periods.filter((p) => p[label]);
        if (!hits.length) return [];
        return [t("step.detections", { what: t("box." + label),
          share: Math.round(100 * hits.reduce((sum, p) => sum + p.frames * p[label].share_of_frames, 0) / frames),
          best: Math.round(100 * Math.max(...hits.map((p) => p[label].best_confidence))) })];
      });
      return { text: lines.join(". ") || t("step.detections_none") };
    }
    case "get_camera_status": { const status = parse(result); return status ? { text: t("step.cameras", { n: status.cameras.length }) } : {}; }
    case "raise_level": return { text: t("step.level", { level: levelName(given.level) }) };
    case "send_update": return { quote: given.message, text: t("step.sent", { n: /\d+/.exec(result)?.[0] ?? "" }) };
    case "ask_human": { const n = /^Asked (\d+)/.exec(result)?.[1]; return { text: n ? t("step.sent", { n }) : t("step.screen_only") }; }
    case "schedule_recheck": return { text: t("step.recheck", { n: given.seconds }) };
    case "save_note": return { quote: given.note };
    case "write_report": return { quote: given.summary };
    default: return {};
  }
}

const NOTES = [["agent offline: ", "note.offline"], ["the agent works again", "note.back"], ["limit of", "note.limit"],
  ["stopped:", "note.slow"], ["answer not sent:", "note.corrected"]];

function stepRow(step) {
  const time = el("time", {}, clock(step.time));
  if (!step.tool) {
    const note = NOTES.find(([start]) => step.reason?.startsWith(start));
    const why = step.reason?.startsWith("agent offline: ") ? t("agent.error." + step.reason.slice(15)) : "";
    if (!step.result) {
      return el("li", { className: "step note" }, icon("circle-alert"), el("div", {}, time,
        el("strong", {}, note ? t(note[1]) : t("agent.note")), el("p", {}, note ? why : step.reason ?? "")));
    }
    return el("li", { className: "step decision" }, icon("check"),
      el("div", {}, time, el("strong", {}, t("agent.decision")), el("p", {}, step.result)));
  }
  const { text, quote } = outcome(step);
  return el("li", { className: "step " + step.tool }, icon(TOOL_ICON[step.tool] ?? "activity"),
    el("div", {}, time, el("strong", {}, t("tool." + step.tool)),
      quote ? el("blockquote", {}, quote) : "",
      text ? el("p", {}, text) : "",
      el("details", {}, el("summary", {}, t("agent.raw")),
        step.reason ? el("p", {}, t("agent.why", { reason: step.reason })) : "",
        el("pre", {}, [step.arguments, step.result].filter(Boolean).join("\n")))));
}
