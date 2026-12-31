// node --test tests/report-windows.cjs (Node 18+, no lab or npm install)
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../frontend/traffic.js"), "utf8");
const at = t => new Date(1700000000000 + t * 1000).toISOString();
const feed = {
  state: "live", started: at(0), group: "original",
  groups: [{ id: "original", title: "Lab" }],
  current: { at: at(300), front: { ok: 500, failed: 5, total: 505 }, members: {} },
  samples: Array.from({ length: 150 }, (_, i) => ({
    at: at(2 + i * 2), delta: { ok: 2, failed: i === 149 ? 1 : 0 },
  })),
};

// Run the actual report and export functions without starting browser polling.
function dashboard(input) {
  const context = vm.createContext({
    input, Blob, setTimeout: () => {}, $: () => ({}),
    element: () => ({ click() {} }),
    URL: { createObjectURL(blob) { context.file = blob; } },
  });
  const beforeNav = source.indexOf("for (const [key, [label]] of Object.entries(pages))");
  assert.ok(beforeNav > 0);
  vm.runInContext(source.slice(0, beforeNav) + `
    feed = input;
    inventory = () => null;
    trafficTable = incidentTable = () => {};
    table = (id, headers, data) => { if (id === "reportTotals") globalThis.result = data; };
    report();
  `, context);
  return context;
}

test("report separates complete recent intervals from cumulative counts", () => {
  const { result } = dashboard(feed);
  assert.deepEqual(Array.from(result[0]), ["Last 1 min", "60.0 s", "61", "60", "1", "98.4%"]);
  assert.deepEqual(Array.from(result[1]), ["Last 5 min", "298.0 s", "299", "298", "1", "99.7%"]);
  assert.equal(result[2][5], "99.0%");
});

test("exclude partial boundaries, resets, gaps and invalid deltas", () => {
  const { result } = dashboard({ ...feed, samples: [
    { at: at(237) }, { at: at(241), delta: { ok: 99, failed: 0 } },
    { at: at(296), delta: null }, { at: at(298), delta: { ok: -1, failed: 0 } },
    { at: at(300), delta: { ok: 0, failed: 0 } },
  ] });
  assert.deepEqual(Array.from(result[0]), ["Last 1 min", "2.0 s", "0", "0", "0", "—"]);
  assert.equal(result[1][2], "99");
  assert.equal(dashboard({ ...feed, samples: [] }).result[0][2], "—");
  assert.equal(dashboard({ ...feed, state: "offline", current: null }).result.length, 0);
});

test("CSV and JSON preserve totals and report both windows", async () => {
  const app = dashboard(feed);
  app.download("json");
  const data = JSON.parse(await app.file.text());
  assert.equal(data.traffic.current.front.total, 505);
  assert.deepEqual(data.response_windows.map(w => [w.seconds, w.total, w.failed]), [[60,61,1],[300,299,1]]);
  app.download("csv");
  const lines = (await app.file.text()).split("\r\n").filter(line => line.includes('"window"'));
  assert.equal(lines.length, 2);
  assert.ok(lines[0].endsWith('"60","60","1","61"'));
  assert.ok(lines[1].endsWith('"298","298","1","299"'));
});
