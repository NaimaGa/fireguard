"use strict";
// The public front page.

// The measured test on town_hall_fire.webm: WARNING after 3.0 s, ALARM after 5.0 s.
const REPLAY = [[0, "start"], [3, "WARNING"], [5, "ALARM"]];
let replayAt = 5;
let replayFrame = 0;

function drawReplay() {
  const level = REPLAY.filter(([second]) => replayAt >= second).pop()[1];
  $("replay-level").textContent = level === "start" ? t("landing.start") : levelName(level);
  $("replay-clock").textContent = replayAt.toFixed(1) + " s";
  $("replay-status").className = "plate " + level;
  $("replay").classList.toggle("quiet-scene", replayAt < 0.4); // before the first boxes
}

function stopReplay() {
  cancelAnimationFrame(replayFrame);
  replayAt = 5;
}

function playReplay() {
  stopReplay();
  const began = performance.now();
  const step = (now) => {
    replayAt = Math.min(5, Math.max(0, (now - began) / 1000));
    drawReplay();
    if (replayAt < 5) replayFrame = requestAnimationFrame(step);
  };
  step(began);
}

function showLanding() {
  $("login").hidden = $("boot").hidden = true;
  $("landing").hidden = false;
  drawReplay();
  if (!matchMedia("(prefers-reduced-motion: reduce)").matches) playReplay();
}

