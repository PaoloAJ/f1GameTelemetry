// Runs static/review.js against a stand-in page and a server that answers slowly.
// Prints what the page shows after each step, as JSON. Used by test_review_page.py.
const fs = require("fs"), path = require("path"), vm = require("vm");

const canvas = new Proxy({}, { get: (t, k) => (k in t ? t[k] : () => {}) });
const elements = {};
let created = 0;
function element(id) {
  return elements[id] ||= {
    id, children: [], dataset: {}, style: {}, listeners: {}, textContent: "",
    width: 1100, height: 230, parentElement: {},
    set innerHTML(html) { this.html = html; this.children = []; },
    get innerHTML() { return this.html; },
    classList: {
      on: new Set(),
      toggle(name, on) { on ? this.on.add(name) : this.on.delete(name); },
    },
    getContext: () => canvas,
    appendChild(child) { this.children.push(child); },
    addEventListener(name, f) { this.listeners[name] = f; },
  };
}
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

const lap = (n, ms) => ({ lap: n, lapTimeMS: ms, sector1MS: 1, sector2MS: 1, sector3MS: 1,
                          lockups: 0, maxSpeed: 1, invalid: false });
const trace = (n) => ({ lap: n, dist: [0, 1], speed: [9, 9], throttle: [0, 0], brake: [0, 0],
                        x: [0, 1], z: [0, 1], lockup: [false, false], lockupZones: [] });

// url -> [milliseconds, answer]; no answer means 404
function server(url) {
  if (url === "/api/sessions")
    return [1, [{ file: "small", saved: true, mtime: 2 }, { file: "big", saved: true, mtime: 1 }]];
  if (url.includes("laps?file=big")) return [150, [lap(1, 1000), lap(2, 900), lap(3, 950)]];
  if (url.includes("laps?file=small")) return [5, [lap(1, 5000)]];
  const n = Number(url.split("lap=").pop());
  if (n === 3) return [5];                       // a flashback has removed it
  return [n === 1 ? 100 : 5, trace(n)];
}

const page = {
  console, setTimeout, URLSearchParams, location: { search: "" },
  document: { getElementById: element, createElement: () => element(`new${created++}`) },
  fetch: async (url) => {
    const [ms, answer] = server(url);
    await wait(ms);
    return { ok: !!answer, status: answer ? 200 : 404, json: async () => answer };
  },
};
vm.createContext(page);
const errors = [];
process.on("unhandledRejection", (e) => errors.push(e.message));

const rows = () => element("lapRows").children;
const shown = () => ({
  session: element("sessionSel").value,
  laps: rows().length,
  hint: element("sessionHint").textContent,
  selected: rows().filter((r) => r.classList.on.has("sel")).map((r) => r.dataset.lap),
  charted: vm.runInContext("lapD && lapD.lap", page),
  errors: [...errors],
});
const pick = (file) => {
  element("sessionSel").value = file;
  element("sessionSel").listeners.change({ target: { value: file } });
};

(async () => {
  const out = {};
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../static/review.js"), "utf8"), page);
  await wait(150);
  pick("big"); await wait(20); pick("small"); await wait(400);
  out.changedMind = shown();
  pick("big"); await wait(300);
  rows()[0].listeners.click(); await wait(10); rows()[1].listeners.click(); await wait(200);
  out.twoClicks = shown();
  rows()[2].listeners.click(); await wait(100);
  out.missingLap = shown();
  console.log(JSON.stringify(out));
})();
