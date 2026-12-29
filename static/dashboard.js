// F1 25 telemetry dashboard frontend.
// Connects to the Python server's WebSocket and renders live state.

const WS_URL = `ws://${location.hostname}:8765`;

const $ = (id) => document.getElementById(id);

// ---- rev light strip (15 LEDs: green -> red -> blue) --------------------
const REV_LEDS = 15;
const revbar = $("revbar");
for (let i = 0; i < REV_LEDS; i++) revbar.appendChild(document.createElement("i"));
const revLeds = [...revbar.children];

function ledColor(i) {
  const t = i / (REV_LEDS - 1);
  if (t < 0.55) return "var(--green)";
  if (t < 0.8) return "var(--red)";
  return "var(--blue)";
}

// ---- time formatting ----------------------------------------------------
function fmtLap(ms) {
  if (!ms || ms <= 0) return "--:--.---";
  const m = Math.floor(ms / 60000);
  const s = Math.floor((ms % 60000) / 1000);
  const mm = ms % 1000;
  return `${m}:${String(s).padStart(2, "0")}.${String(mm).padStart(3, "0")}`;
}
function fmtSec(ms) {
  if (!ms || ms <= 0) return "--.---";
  return (ms / 1000).toFixed(3);
}
function fmtDelta(ms) {
  if (!ms || ms <= 0) return "--";
  return "+" + (ms / 1000).toFixed(2);
}

// ---- tyre temp -> color (cool blue .. optimal green .. hot red) ---------
function tempColor(t) {
  if (t < 70) return "var(--blue)";
  if (t < 90) return "var(--green)";
  if (t < 105) return "var(--yellow)";
  return "var(--red)";
}

// ---- minimap state ------------------------------------------------------
// Draws a live trail that grows as you drive — no need to finish a lap first.
const canvas = $("map");
const ctx = canvas.getContext("2d");
const CW = canvas.width, CH = canvas.height;
let trail = [];                 // every recorded point {x, z}, in order
let bounds = null;              // {minX, maxX, minZ, maxZ}, grows as we explore

function project(x, z) {
  // Fit bounds into canvas with padding, flip z so "up" reads naturally.
  const pad = 24;
  const w = bounds.maxX - bounds.minX || 1;
  const h = bounds.maxZ - bounds.minZ || 1;
  const scale = Math.min((CW - pad * 2) / w, (CH - pad * 2) / h);
  const ox = (CW - w * scale) / 2;
  const oz = (CH - h * scale) / 2;
  return [
    ox + (x - bounds.minX) * scale,
    CH - (oz + (z - bounds.minZ) * scale),
  ];
}

function drawMap(carX, carZ, yaw) {
  ctx.clearRect(0, 0, CW, CH);
  if (!bounds) return;

  // trail so far (open path, not closed — it's a growing line)
  if (trail.length > 1) {
    ctx.beginPath();
    ctx.lineWidth = 3;
    ctx.lineJoin = "round";
    ctx.strokeStyle = "#5a5a72";
    trail.forEach((p, i) => {
      const [px, py] = project(p.x, p.z);
      i ? ctx.lineTo(px, py) : ctx.moveTo(px, py);
    });
    ctx.stroke();
  }

  // car marker (triangle rotated by yaw)
  const [cx, cy] = project(carX, carZ);
  ctx.save();
  ctx.translate(cx, cy);
  ctx.rotate(-yaw);            // game yaw: 0 = +Z; canvas y is flipped
  ctx.fillStyle = "#e10600";
  ctx.beginPath();
  ctx.moveTo(0, -9);
  ctx.lineTo(6, 7);
  ctx.lineTo(-6, 7);
  ctx.closePath();
  ctx.fill();
  ctx.restore();
}

function updateTrace(d) {
  const x = d.worldPositionX, z = d.worldPositionZ;
  // Ignore the (0,0) placeholder we hold before any Motion packet arrives.
  if (x === 0 && z === 0) return;

  // Grow the bounding box to include this point so the whole trail stays
  // in view as the track reveals itself.
  if (!bounds) {
    bounds = { minX: x, maxX: x, minZ: z, maxZ: z };
  } else {
    bounds.minX = Math.min(bounds.minX, x);
    bounds.maxX = Math.max(bounds.maxX, x);
    bounds.minZ = Math.min(bounds.minZ, z);
    bounds.maxZ = Math.max(bounds.maxZ, z);
  }

  // Append the point if it has moved enough (keeps the trail light).
  const last = trail[trail.length - 1];
  if (!last || Math.hypot(x - last.x, z - last.z) > 3) {
    trail.push({ x, z });
    // Cap memory: one lap is a few thousand points; keep the last ~8000.
    if (trail.length > 8000) trail.shift();
  }
}

// ---- main render --------------------------------------------------------
function render(d) {
  // Core
  const gearEl = $("gear");
  const gearTxt = d.gear === -1 ? "R" : d.gear === 0 ? "N" : String(d.gear);
  gearEl.textContent = gearTxt;
  gearEl.classList.toggle("rev", d.gear === -1);
  $("speed").textContent = d.speed;
  $("rpm").textContent = d.rpm;

  const lit = Math.round((d.revLightsPercent / 100) * REV_LEDS);
  revLeds.forEach((led, i) => {
    led.style.background = i < lit ? ledColor(i) : "var(--panel2)";
  });

  $("thrBar").style.width = (d.throttle * 100).toFixed(0) + "%";
  $("brkBar").style.width = (d.brake * 100).toFixed(0) + "%";
  $("thrVal").textContent = Math.round(d.throttle * 100) + "%";
  $("brkVal").textContent = Math.round(d.brake * 100) + "%";
  $("steer").style.left = (50 + d.steer * 48) + "%";

  setBadge("drs", d.drs === 1, "DRS", "on-drs");
  setBadge("pit", d.pitStatus > 0, d.pitStatus === 1 ? "PITTING" : "IN PIT", "on-pit");
  const inv = d.currentLapInvalid === 1;
  const invEl = $("inv");
  invEl.textContent = inv ? "INVALID" : "LAP OK";
  invEl.classList.toggle("on-inv", inv);

  // Timing
  $("curLap").textContent = fmtLap(d.currentLapTimeMS);
  $("lastLap").textContent = fmtLap(d.lastLapTimeMS);
  // Sectors: once a lap completes we have all three (S3 derived server-side);
  // before that, show the current lap's S1/S2 live as they get set.
  const haveLast = d.lastLapSector3MS > 0;
  const secIds = ["sec1", "sec2", "sec3"];
  const colorClasses = ["sec-purple", "sec-green", "sec-yellow"];
  if (haveLast) {
    $("secCaption").textContent = "Last Lap Sectors";
    $("sec1").innerHTML = `<small>S1</small>${fmtSec(d.lastLapSector1MS)}`;
    $("sec2").innerHTML = `<small>S2</small>${fmtSec(d.lastLapSector2MS)}`;
    $("sec3").innerHTML = `<small>S3</small>${fmtSec(d.lastLapSector3MS)}`;
    const colors = d.lastLapSectorColors || ["none", "none", "none"];
    secIds.forEach((id, i) => {
      const el = $(id);
      el.classList.remove("active", ...colorClasses);
      const c = { purple: "sec-purple", green: "sec-green", yellow: "sec-yellow" }[colors[i]];
      if (c) el.classList.add(c);
    });
  } else {
    $("secCaption").textContent = "Current Lap Sectors";
    $("sec1").innerHTML = `<small>S1</small>${fmtSec(d.sector1TimeMS)}`;
    $("sec2").innerHTML = `<small>S2</small>${fmtSec(d.sector2TimeMS)}`;
    $("sec3").innerHTML = `<small>S3</small>--.---`;
    secIds.forEach((id, i) => {
      const el = $(id);
      el.classList.remove(...colorClasses);
      el.classList.toggle("active", d.sector === i);
    });
  }
  $("pos").textContent = d.carPosition || "--";
  $("lapNum").textContent = d.currentLapNum || "--";
  $("ahead").textContent = fmtDelta(d.deltaToCarInFrontMS);
  // lap progress: assume ~5km track for the bar if no better signal
  const prog = Math.min(100, (d.lapDistance % 6000) / 6000 * 100);
  $("lapProg").style.width = (d.lapDistance > 0 ? prog : 0) + "%";

  // Tyres — wire order is RL, RR, FL, FR
  const [rl, rr, fl, fr] = [0, 1, 2, 3];
  setTyre("tFL", d.tyreSurfaceTemps[fl], d.tyreInnerTemps[fl], d.tyrePressures[fl]);
  setTyre("tFR", d.tyreSurfaceTemps[fr], d.tyreInnerTemps[fr], d.tyrePressures[fr]);
  setTyre("tRL", d.tyreSurfaceTemps[rl], d.tyreInnerTemps[rl], d.tyrePressures[rl]);
  setTyre("tRR", d.tyreSurfaceTemps[rr], d.tyreInnerTemps[rr], d.tyrePressures[rr]);

  // Minimap + g-force
  updateTrace(d);
  drawMap(d.worldPositionX, d.worldPositionZ, d.yaw);
  $("gLat").textContent = d.gForceLateral.toFixed(1);
  $("gLon").textContent = d.gForceLongitudinal.toFixed(1);
  $("dist").textContent = Math.round(d.totalDistance).toLocaleString() + " m";

  // Throttle / brake trace (in-game telemetry style)
  pushTrace(d.throttle, d.brake);
}

function setBadge(id, on, text, cls) {
  const el = $(id);
  el.textContent = text;
  el.classList.toggle(cls, on);
}

function setTyre(id, surf, inner, psi) {
  const el = $(id);
  el.querySelector(".temp").textContent = surf + "°";
  el.querySelector(".sub").textContent = `${inner}° in · ${psi} psi`;
  const heat = el.querySelector(".heat");
  heat.style.background = tempColor(surf);
  heat.style.width = Math.min(100, (surf / 130) * 100) + "%";
}

// ---- throttle / brake trace ---------------------------------------------
// The in-game telemetry trace: throttle (green) and brake (red) pedal
// inputs over time, each 0-100%. Directly responsive to your pedals.
const accelCanvas = $("accel");
const actx = accelCanvas.getContext("2d");
const ACW = accelCanvas.width, ACH = accelCanvas.height;
const TRACE_LEN = 600;          // samples retained (~20s at 30Hz)
const PAD_L = 32, PAD_T = 8, PAD_B = 8;
const thrBuf = new Array(TRACE_LEN).fill(0);   // 0..1
const brkBuf = new Array(TRACE_LEN).fill(0);   // 0..1

function pctToY(p) {
  // p in 0..1; 100% -> top, 0% -> bottom
  const plot = ACH - PAD_T - PAD_B;
  return PAD_T + (1 - Math.max(0, Math.min(1, p))) * plot;
}

function pushTrace(throttle, brake) {
  thrBuf.push(throttle); thrBuf.shift();
  brkBuf.push(brake);    brkBuf.shift();

  $("thrNow").textContent = Math.round(throttle * 100) + "%";
  $("brkNow").textContent = Math.round(brake * 100) + "%";

  drawTrace();
}

function plotLine(buf, color) {
  const x0 = PAD_L;
  const span = ACW - PAD_L;
  // filled area under the line for readability
  actx.beginPath();
  actx.moveTo(x0, pctToY(0));
  for (let i = 0; i < TRACE_LEN; i++) {
    actx.lineTo(x0 + (i / (TRACE_LEN - 1)) * span, pctToY(buf[i]));
  }
  actx.lineTo(ACW, pctToY(0));
  actx.closePath();
  actx.fillStyle = color.fill;
  actx.fill();
  // line on top
  actx.beginPath();
  for (let i = 0; i < TRACE_LEN; i++) {
    const x = x0 + (i / (TRACE_LEN - 1)) * span;
    const y = pctToY(buf[i]);
    i ? actx.lineTo(x, y) : actx.moveTo(x, y);
  }
  actx.lineWidth = 2;
  actx.strokeStyle = color.line;
  actx.stroke();
}

function drawTrace() {
  actx.clearRect(0, 0, ACW, ACH);

  // gridlines + axis labels at 0/25/50/75/100%
  actx.font = "10px monospace";
  actx.textBaseline = "middle";
  actx.lineWidth = 1;
  for (const p of [0, 0.25, 0.5, 0.75, 1]) {
    const y = pctToY(p);
    actx.strokeStyle = (p === 0 || p === 1) ? "#3a3a4a" : "#222230";
    actx.beginPath();
    actx.moveTo(PAD_L, y);
    actx.lineTo(ACW, y);
    actx.stroke();
    actx.fillStyle = "#6a6a7a";
    actx.fillText(p * 100 + "%", 4, y);
  }

  // brake under throttle so a green throttle line stays readable on top
  plotLine(brkBuf, { line: "#e10600", fill: "rgba(225,6,0,0.22)" });
  plotLine(thrBuf, { line: "#00d26a", fill: "rgba(0,210,106,0.22)" });
}

drawTrace();

// ---- connection ---------------------------------------------------------
function setStatus(live, problem) {
  $("dot").classList.toggle("live", live && !problem);
  $("dot").classList.toggle("bad", !!problem);
  $("statusTxt").textContent =
    problem || (live ? "receiving telemetry" : "waiting for data…");
}

let activeWS = null;

function connect() {
  const ws = new WebSocket(WS_URL);
  activeWS = ws;
  ws.onmessage = (ev) => {
    const d = JSON.parse(ev.data);
    setStatus(!!d.connected, d.problem);
    render(d);
    handleReplay(d.replay);
    handleSavedNotice(d.savedNotice);
    showRecording(d.recording);
    $("unfinishedTxt").textContent = d.unfinished || "";
  };
  ws.onclose = () => {
    setStatus(false, "not connected to the app, retrying…");
    showRecording(null);         // unknown until it is back
    setTimeout(connect, 1500);   // auto-reconnect
  };
  ws.onerror = () => ws.close();
}

// ---- replay controls ----------------------------------------------------
let seeking = false;

function sendCmd(cmd, value) {
  if (!activeWS || activeWS.readyState !== WebSocket.OPEN) return false;
  activeWS.send(JSON.stringify({ cmd, value }));
  return true;
}

function fmtClock(sec) {
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}

function handleReplay(r) {
  const bar = $("replayBar");
  const saveBtn = $("saveBtn");
  if (!r) {                                          // live mode
    bar.style.display = "none";
    if (saveBtn) saveBtn.style.display = "";
    return;
  }
  bar.style.display = "flex";
  if (saveBtn) saveBtn.style.display = "none";       // no saving during replay
  $("statusTxt").textContent = "replay";

  $("rwPlay").textContent = r.playing ? "⏸" : "▶";
  if (!seeking) {
    $("rwSeek").value = Math.round((r.fraction || 0) * 1000);
  }
  // total duration inferred from fraction + index isn't exact; show frame pos
  const totalSec = r.totalDuration || 0;
  const curSec = (r.fraction || 0) * totalSec;
  $("rwTime").textContent = totalSec
    ? `${fmtClock(curSec)} / ${fmtClock(totalSec)}`
    : `${r.index + 1} / ${r.total}`;
}

function wireReplayControls() {
  $("rwPlay").addEventListener("click", () => {
    const playing = $("rwPlay").textContent === "⏸";
    sendCmd(playing ? "pause" : "play");
  });
  const seek = $("rwSeek");
  seek.addEventListener("input", () => { seeking = true; });
  seek.addEventListener("change", () => {
    sendCmd("seek", seek.value / 1000);
    seeking = false;
  });
  document.querySelectorAll(".rw-spd").forEach((b) => {
    b.addEventListener("click", () => {
      document.querySelectorAll(".rw-spd").forEach((x) => x.classList.remove("rw-spd-on"));
      b.classList.add("rw-spd-on");
      sendCmd("speed", parseFloat(b.dataset.s));
    });
  });
}

// ---- save session -------------------------------------------------------
let lastSavedAt = 0;

function wireSaveButton() {
  $("saveBtn").addEventListener("click", () => {
    if (!sendCmd("save")) {
      showToast("Not connected to the app, so nothing was saved yet.", true);
      return;
    }
    const b = $("saveBtn");
    b.disabled = true;
    b.textContent = "💾 Saving…";
    setTimeout(() => { b.disabled = false; b.textContent = "💾 Save Session"; }, 1500);
  });
}

function showToast(text, auto) {
  const t = $("savedToast");
  t.textContent = text;
  t.classList.toggle("auto", !!auto);
  t.style.display = "block";
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => { t.style.display = "none"; }, 4000);
}

function handleSavedNotice(notice) {
  if (!notice || !notice.at || notice.at === lastSavedAt) return;
  lastSavedAt = notice.at;   // only react to a new save event
  const auto = notice.reason !== "manual";
  const how = !auto ? "Saved" :
              notice.reason === "recovered" ? "Recovered from last time" : "Auto-saved";
  showToast(`${how}: ${notice.file} (${notice.rows.toLocaleString()} rows)`,
            auto);
}

// ---- recording status ----------------------------------------------------
function showRecording(rec) {
  const el = $("recTxt");
  const texts = {
    recording: () => `● REC ${rec.rows.toLocaleString()} rows`,
    saving: () => "saving…",
    saved: () => "saved",
    failed: () => "not recording",
  };
  el.textContent = !rec ? "" : rec.message || texts[rec.state]();
  el.classList.toggle("bad", !!rec && (!!rec.message || rec.state === "failed"));
  el.classList.toggle("on", !!rec && rec.state === "recording");
}

wireReplayControls();
wireSaveButton();
connect();
