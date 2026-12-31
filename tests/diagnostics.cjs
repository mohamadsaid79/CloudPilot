const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const script = fs.readFileSync(path.join(__dirname, "../frontend/diagnostics.js"), "utf8");
const diagnose = vm.runInNewContext(script + "\ndiagnoseInfrastructure");
const sample = { latency_ms: 170, servers: [
  { id: "a", name: "web-01", status: "ACTIVE" },
  { id: "b", name: "web-02", status: "ACTIVE" },
] };
function live(status = "UP", pool = "UP") {
  return { state: "live", group: "original", member_ids: { one: "a", two: "b" },
    current: { pool: { status: pool }, members: { one: { status }, two: { status: "UP" } } } };
}

test("healthy pool, one application failure, full outage and recovery", () => {
  const read = feed => diagnose("connected", sample, feed);
  assert.equal(read(live()).summary[0], "Healthy");
  const failure = read(live("DOWN"));
  assert.equal(failure.summary[0], "Degraded");
  assert.match(failure.members[0].hint, /health/);
  assert.equal(failure.members[1].ready, true);
  const outage = live("DOWN", "DOWN");
  outage.current.members.two.status = "DOWN";
  assert.equal(read(outage).summary[0], "Pool down");
  assert.equal(read(live()).summary[0], "Healthy");
});
test("an inactive VM is distinct from an HTTP failure on an active VM", () => {
  const servers = [{ ...sample.servers[0], status: "SHUTOFF" }, sample.servers[1]];
  assert.match(diagnose("connected", { servers }, live("DOWN")).members[0].hint, /Horizon/);
  assert.match(diagnose("connected", { servers }, live()).members[0].hint, /disagree/);
});
test("do not reuse stale inventory or infer a pool outage from missing metrics", () => {
  for (const state of ["stale", "unauthorized", "disconnected", "unconfigured"]) {
    const result = diagnose(state, sample, live());
    assert.equal(result.members[0].power, "Unknown");
    assert.equal(result.summary[0], "Check needed");
  }
  for (const state of ["disabled", "offline"]) {
    const result = diagnose("connected", sample, { ...live("DOWN", "DOWN"), state });
    assert.equal(result.members.length, 0);
    assert.equal(result.summary[0], "Incomplete");
  }
  assert.equal(diagnose("connecting", null, null).summary[0], "Incomplete");
});
test("managed groups resolve UUIDs, standalone groups require a unique name", () => {
  const feed = live();
  feed.group = "custom";
  feed.member_ids = {};
  feed.current.members = { b: { status: "UP" } };
  assert.equal(diagnose("connected", sample, feed).members[0].name, "web-02");
  feed.group = "original";
  feed.current.members = { "web-01": { status: "UP" } };
  const duplicate = { servers: [sample.servers[0], { ...sample.servers[0], id: "c" }] };
  assert.equal(diagnose("connected", duplicate, feed).members[0].power, "Unknown");
  assert.equal(diagnose("connected", sample, feed).members[0].power, "ACTIVE");
  feed.member_ids = { "web-01": "missing" };
  assert.equal(diagnose("connected", sample, feed).members[0].power, "Unknown");
});
test("drain, unknown and transitional checks are never fully healthy", () => {
  for (const status of ["DRAIN", "UNKNOWN", "UP"]) {
    const feed = live(status);
    feed.current.members.one.stable = false;
    assert.equal(diagnose("connected", sample, feed).members[0].ready, false);
  }
});
