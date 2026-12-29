// Lap review page: browse saved sessions, inspect each lap's telemetry,
// and see where the driver locked up (chart bands + track-map markers).

const $ = (id) => document.getElementById(id);

const COL = {
  blue: "#2ea3ff", green: "#00d26a", red: "#e10600",
  ink: "#e8e8ee", dim: "#8a8a9a", grid: "#222230", axis: "#3a3a4a",
  surface: "#1d1d27", lockband: "rgba(225,6,0,0.14)", lockline: "rgba(225,6,0,0.45)",
};

// ---- formatting ----------------------------------------------------------
function fmtLap(ms) {
  if (!ms) return "--:--.---";
  const m = Math.floor(ms / 60000), s = Math.floor((ms % 60000) / 1000);
  return `${m}:${String(s).padStart(2, "0")}.${String(ms % 1000).padStart(3, "0")}`;
}
const fmtSec = (ms) => (ms ? (ms / 1000).toFixed(3) : "--.---");

// ---- state ---------------------------------------------------------------
let sessions = [];
let currentFile = null;
let laps = [];
let selectedLap = null;
let lapD = null;              // current /api/lapdata payload
const charts = {};            // per-canvas geometry for hover

// ---- data loading --------------------------------------------------------
async function api(path) {
  const r = await fetch(path);
  if (!r.ok) throw new Error(`${path}: ${r.status}`);
  return r.json();
}

async function loadSessions() {
  sessions = await api("/api/sessions");
  const sel = $("sessionSel");
  sel.innerHTML = "";
  if (!sessions.length) {
    sel.innerHTML = "<option>no sessions found</option>";
    $("sessionHint").textContent = "drive (or save) a session first";
    renderLapTable([]);
    return;
  }
  for (const s of sessions) {
    const o = document.createElement("option");
    const d = new Date(s.mtime * 1000);
    o.value = s.file;
    o.textContent = `${s.saved ? "" : "⏺ in progress — "}${s.file}  (${d.toLocaleString()})`;
    sel.appendChild(o);
  }
  sel.value = sessions[0].file;
  await loadLaps(sessions[0].file);
}

async function loadLaps(file) {
  currentFile = file;
  selectedLap = null;
  $("sessionHint").textContent = "loading…";
  let answer = null;
  try {
    answer = await api(`/api/laps?file=${encodeURIComponent(file)}`);
  } catch (e) { /* handled below */ }
  if (file !== currentFile) return;     // another session was picked while waiting
  if (!answer) {
    // Do not leave the last session's laps on screen under this one's name.
    laps = [];
    renderLapTable(laps);
    clearCharts();
    $("sessionHint").textContent = "this session cannot be read";
    return;
  }
  laps = answer;
  $("sessionHint").textContent = `${laps.length} lap${laps.length === 1 ? "" : "s"}`;
  renderLapTable(laps);
  if (laps.length) {
    // ?lap=N deep-links a lap; otherwise default to the session's best.
    const want = Number(new URLSearchParams(location.search).get("lap"));
    let pick = laps.find((l) => l.lap === want);
    if (!pick) {
      const completed = laps.filter((l) => l.lapTimeMS);
      pick = completed.length
        ? completed.reduce((a, b) => (a.lapTimeMS <= b.lapTimeMS ? a : b))
        : laps[0];
    }
    await selectLap(pick.lap);
  } else {
    clearCharts();
  }
}

async function selectLap(n) {
  selectedLap = n;
  [...$("lapRows").children].forEach((tr) =>
    tr.classList.toggle("sel", Number(tr.dataset.lap) === n));
  const file = currentFile;
  let answer = null;
  try {
    answer = await api(`/api/lapdata?file=${encodeURIComponent(file)}&lap=${n}`);
  } catch (e) { /* handled below */ }
  if (file !== currentFile || n !== selectedLap) return;    // something else was picked
  lapD = answer;
  if (lapD) drawAll();
  else clearCharts();       // the lap is gone, for example undone by a flashback
}

// ---- lap table -----------------------------------------------------------
function renderLapTable(rows) {
  const tbody = $("lapRows");
  tbody.innerHTML = "";
  $("lapEmpty").style.display = rows.length ? "none" : "block";

  const completed = rows.filter((l) => l.lapTimeMS);
  const min = (k) => Math.min(...completed.filter((l) => l[k]).map((l) => l[k]));
  const bestLap = completed.length ? min("lapTimeMS") : null;
  const bestS = [1, 2, 3].map((i) =>
    completed.some((l) => l[`sector${i}MS`]) ? min(`sector${i}MS`) : null);

  for (const l of rows) {
    const tr = document.createElement("tr");
    tr.dataset.lap = l.lap;
    const cell = (txt, cls) => `<td class="${cls || ""}">${txt}</td>`;
    tr.innerHTML =
      cell(`${l.lap}${l.invalid ? ' <span class="invalid-tag">INV</span>' : ""}`) +
      cell(l.lapTimeMS ? fmtLap(l.lapTimeMS) : "—",
           l.lapTimeMS ? (l.lapTimeMS === bestLap ? "best" : "") : "na") +
      [1, 2, 3].map((i) => {
        const v = l[`sector${i}MS`];
        return cell(v ? fmtSec(v) : "—", v ? (v === bestS[i - 1] ? "best" : "") : "na");
      }).join("") +
      cell(l.lockups, l.lockups > 0 ? "lockups-yes" : "na") +
      cell(l.maxSpeed);
    tr.addEventListener("click", () => selectLap(l.lap));
    tbody.appendChild(tr);
  }
}

// ---- chart plumbing ------------------------------------------------------
const PAD = { l: 46, r: 14, t: 12, b: 24 };

function setupChart(id, yMax, yFmt) {
  const cv = $(id);
  const ctx = cv.getContext("2d");
  ctx.clearRect(0, 0, cv.width, cv.height);
  const g = {
    cv, ctx, yMax,
    x0: PAD.l, x1: cv.width - PAD.r,
    y0: cv.height - PAD.b, y1: PAD.t,
    dMax: lapD.dist.length ? lapD.dist[lapD.dist.length - 1] : 1,
  };
  g.px = (d) => g.x0 + (d / g.dMax) * (g.x1 - g.x0);
  g.py = (v) => g.y0 - (Math.min(v, yMax) / yMax) * (g.y0 - g.y1);

  // recessive grid + labels (text in ink tokens, never series color)
  ctx.font = "10px monospace";
  ctx.lineWidth = 1;
  const steps = 4;
  for (let i = 0; i <= steps; i++) {
    const v = (yMax / steps) * i, y = g.py(v);
    ctx.strokeStyle = i === 0 ? COL.axis : COL.grid;
    ctx.beginPath(); ctx.moveTo(g.x0, y); ctx.lineTo(g.x1, y); ctx.stroke();
    ctx.fillStyle = COL.dim;
    ctx.textAlign = "right"; ctx.textBaseline = "middle";
    ctx.fillText(yFmt(v), g.x0 - 6, y);
  }
  // x labels every ~500 m
  const step = g.dMax > 3000 ? 1000 : 500;
  ctx.textAlign = "center"; ctx.textBaseline = "top";
  for (let d = 0; d <= g.dMax; d += step) {
    ctx.fillStyle = COL.dim;
    ctx.fillText(`${Math.round(d)}m`, g.px(d), g.y0 + 6);
  }
  return g;
}

function drawLockupBands(g) {
  for (const [a, b] of lapD.lockupZones) {
    const x1 = g.px(a), x2 = Math.max(g.px(b), x1 + 3);
    g.ctx.fillStyle = COL.lockband;
    g.ctx.fillRect(x1, g.y1, x2 - x1, g.y0 - g.y1);
    g.ctx.strokeStyle = COL.lockline;
    g.ctx.lineWidth = 1;
    g.ctx.strokeRect(x1 + 0.5, g.y1 + 0.5, x2 - x1 - 1, g.y0 - g.y1 - 1);
  }
}

function drawLine(g, values, color) {
  g.ctx.beginPath();
  for (let i = 0; i < lapD.dist.length; i++) {
    const x = g.px(lapD.dist[i]), y = g.py(values[i]);
    i ? g.ctx.lineTo(x, y) : g.ctx.moveTo(x, y);
  }
  g.ctx.lineWidth = 2;
  g.ctx.strokeStyle = color;
  g.ctx.stroke();
}

function directLabel(g, values, color, text) {
  // small colored chip + ink text near the line's end
  const i = lapD.dist.length - 1;
  if (i < 0) return;
  const y = Math.max(g.y1 + 8, Math.min(g.y0 - 8, g.py(values[i])));
  const x = g.x1 - 4;
  g.ctx.fillStyle = color;
  g.ctx.fillRect(x - 64, y - 4, 8, 3);
  g.ctx.fillStyle = COL.ink;
  g.ctx.font = "10px monospace";
  g.ctx.textAlign = "left"; g.ctx.textBaseline = "middle";
  g.ctx.fillText(text, x - 52, y - 2);
}

// ---- the three charts ----------------------------------------------------
function drawSpeed() {
  const max = Math.max(...lapD.speed, 100) * 1.08;
  const g = setupChart("speedChart", max, (v) => `${Math.round(v)}`);
  drawLockupBands(g);
  drawLine(g, lapD.speed, COL.blue);
  charts.speedChart = g;
}

function drawInputs() {
  const g = setupChart("inputChart", 1, (v) => `${Math.round(v * 100)}%`);
  drawLockupBands(g);
  drawLine(g, lapD.brake, COL.red);
  drawLine(g, lapD.throttle, COL.green);
  directLabel(g, lapD.throttle, COL.green, "throttle");
  directLabel(g, lapD.brake, COL.red, "brake");
  charts.inputChart = g;
}

function drawMap() {
  const cv = $("mapChart"), ctx = cv.getContext("2d");
  ctx.clearRect(0, 0, cv.width, cv.height);
  const xs = lapD.x, zs = lapD.z;
  if (xs.length < 2) return;
  const minX = Math.min(...xs), maxX = Math.max(...xs);
  const minZ = Math.min(...zs), maxZ = Math.max(...zs);
  const pad = 26;
  const sc = Math.min((cv.width - pad * 2) / ((maxX - minX) || 1),
                      (cv.height - pad * 2) / ((maxZ - minZ) || 1));
  const ox = (cv.width - (maxX - minX) * sc) / 2;
  const oz = (cv.height - (maxZ - minZ) * sc) / 2;
  const P = (x, z) => [ox + (x - minX) * sc, cv.height - (oz + (z - minZ) * sc)];

  // lap path
  ctx.beginPath();
  xs.forEach((x, i) => {
    const [px, py] = P(x, zs[i]);
    i ? ctx.lineTo(px, py) : ctx.moveTo(px, py);
  });
  ctx.lineWidth = 2.5;
  ctx.lineJoin = "round";
  ctx.strokeStyle = "#5a5a72";
  ctx.stroke();

  // start marker
  const [sx, sy] = P(xs[0], zs[0]);
  ctx.fillStyle = COL.dim;
  ctx.beginPath(); ctx.arc(sx, sy, 4, 0, 7); ctx.fill();
  ctx.fillStyle = COL.dim;
  ctx.font = "10px monospace"; ctx.textAlign = "left";
  ctx.fillText("start", sx + 8, sy + 3);

  // lockup markers: ≥8px marker with a surface ring so overlaps stay legible
  let n = 0;
  xs.forEach((x, i) => {
    if (!lapD.lockup[i]) return;
    n++;
    const [px, py] = P(x, zs[i]);
    ctx.beginPath(); ctx.arc(px, py, 6.5, 0, 7);
    ctx.fillStyle = COL.surface; ctx.fill();          // 2px ring
    ctx.beginPath(); ctx.arc(px, py, 4.5, 0, 7);
    ctx.fillStyle = COL.red; ctx.fill();
  });
  $("lockupCount").innerHTML =
    n ? `<b>${lapD.lockupZones.length}</b> lockup zone${lapD.lockupZones.length === 1 ? "" : "s"} · <b>${n}</b> frames` : "no lockups this lap — clean!";
}

function drawAll() {
  $("speedTitle").textContent = `Speed — km/h · Lap ${lapD.lap}`;
  drawSpeed();
  drawInputs();
  drawMap();
}

function clearCharts() {
  lapD = null;      // or moving the mouse over a chart would draw the old lap again
  for (const id of ["speedChart", "inputChart", "mapChart"]) {
    const cv = $(id);
    cv.getContext("2d").clearRect(0, 0, cv.width, cv.height);
  }
  $("lockupCount").textContent = "";
  $("speedTitle").textContent = "Speed — km/h";
}

// ---- hover: crosshair + tooltip on the distance charts -------------------
function nearestIndex(dist, d) {
  let lo = 0, hi = dist.length - 1;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    (dist[mid] < d) ? (lo = mid) : (hi = mid);
  }
  return (d - dist[lo] < dist[hi] - d) ? lo : hi;
}

function wireHover(canvasId, tipId) {
  const cv = $(canvasId), tip = $(tipId), wrap = cv.parentElement;
  cv.addEventListener("mousemove", (ev) => {
    const g = charts[canvasId];
    if (!g || !lapD || !lapD.dist.length) return;
    const rect = cv.getBoundingClientRect();
    const cx = (ev.clientX - rect.left) * (cv.width / rect.width);
    if (cx < g.x0 || cx > g.x1) { tip.style.display = "none"; drawAll(); return; }
    const d = ((cx - g.x0) / (g.x1 - g.x0)) * g.dMax;
    const i = nearestIndex(lapD.dist, d);

    drawAll();  // redraw both charts clean, then overlay crosshair on each
    for (const id of ["speedChart", "inputChart"]) {
      const gg = charts[id], x = gg.px(lapD.dist[i]);
      gg.ctx.strokeStyle = COL.dim;
      gg.ctx.lineWidth = 1;
      gg.ctx.setLineDash([3, 3]);
      gg.ctx.beginPath(); gg.ctx.moveTo(x, gg.y1); gg.ctx.lineTo(x, gg.y0); gg.ctx.stroke();
      gg.ctx.setLineDash([]);
    }
    const lk = lapD.lockup[i] ? ' · <span class="lk">LOCKUP</span>' : "";
    tip.innerHTML =
      `<b>${Math.round(lapD.dist[i])} m</b>${lk}<br>` +
      `speed <b>${lapD.speed[i]}</b> km/h<br>` +
      `throttle <b>${Math.round(lapD.throttle[i] * 100)}%</b> · ` +
      `brake <b>${Math.round(lapD.brake[i] * 100)}%</b>`;
    tip.style.display = "block";
    const wr = wrap.getBoundingClientRect();
    const left = ev.clientX - wr.left + 14;
    tip.style.left = Math.min(left, wrap.clientWidth - tip.offsetWidth - 6) + "px";
    tip.style.top = (ev.clientY - wr.top - 10) + "px";
  });
  cv.addEventListener("mouseleave", () => { tip.style.display = "none"; if (lapD) drawAll(); });
}

// ---- boot ----------------------------------------------------------------
$("sessionSel").addEventListener("change", (e) => loadLaps(e.target.value));
wireHover("speedChart", "tipSpeed");
wireHover("inputChart", "tipInput");
loadSessions().catch((e) => {
  $("sessionHint").textContent = `error: ${e.message}`;
});
