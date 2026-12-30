"use strict";

// Use the two existing feeds. A missing observation is not a service failure.
function diagnoseInfrastructure(state, sample, traffic) {
  const inventory = state === "connected" ? sample?.servers : null;
  const current = traffic?.state === "live" ? traffic.current : null;
  const original = !traffic?.group || traffic.group === "original";
  const novaHints = {
    unauthorized: "Check the reader credential, project and Nova permissions.",
    unconfigured: "Configure the Keystone URL and application credential, then restart the dashboard.",
    disconnected: "Check Keystone and Nova reachability from the dashboard host.",
    stale: "The inventory stream stopped. Check the dashboard connection and session.",
    connecting: "Waiting for a fresh inventory sample.",
  };
  const nova = inventory
    ? ["Connected", "ok", sample.latency_ms + " ms · " + inventory.length + " project VMs"]
    : [state, "warn", novaHints[state] || "Inventory unavailable."];
  let metrics;
  if (current) metrics = ["Live", "ok", "Receiving health checks for this group."];
  else if (!traffic) metrics = ["Waiting", "warn", "Waiting for the first traffic sample."];
  else if (traffic.state === "disabled") metrics = ["Disabled", "warn", "Start the dashboard with --lab to collect HAProxy statistics."];
  else metrics = ["Offline", "warn", original
    ? "Check the dashboard session and SSH tunnel to the local stats endpoint on port 9101."
    : "Check the dashboard session and the lab agent's HAProxy stats socket."];

  const byId = new Map((inventory || []).map(vm => [vm.id, vm]));
  const members = Object.entries(current?.members || {}).map(([key, check]) => {
    // Prefer the listener's UUID association. Standalone labs can lack group metadata.
    const id = traffic.member_ids?.[key] || (original ? null : key);
    let vm = byId.get(id);
    if (!id && original && inventory && !traffic.groups?.length) {
      const matches = inventory.filter(item => item.name === key);
      if (matches.length === 1) vm = matches[0];
    }
    const name = vm?.name || traffic.names?.[key] || key;
    const power = vm?.status || "Unknown";
    const http = check.status;
    let hint;
    if (http === "DRAIN") hint = "Draining. Confirm planned maintenance before taking action.";
    else if (!inventory) hint = "Restore Nova monitoring to confirm VM state.";
    else if (!vm) hint = "Verify the member mapping and selected OpenStack project.";
    else if (power !== "ACTIVE") hint = http === "UP"
      ? "Signals disagree. Verify the member mapping and latest VM state."
      : "Check the VM state and action log in Horizon.";
    else if (http === "DOWN") hint = "VM active. Check the app, /health, and network access from HAProxy.";
    else if (http !== "UP") hint = "Check the HAProxy health check configuration.";
    else if (check.stable === false) hint = "Health is changing. Watch the next checks.";
    else hint = "VM active and HTTP checks passing.";
    return { key, name, power, http, hint, ready: power === "ACTIVE" && http === "UP" && check.stable !== false };
  });
  const up = members.filter(m => m.http === "UP").length;
  const pool = current?.pool?.status || "Unknown";
  let summary = ["Incomplete", "warn", "Waiting for live HAProxy data. Service availability is unknown."];
  if (pool === "DOWN") summary = ["Pool down", "bad", "HAProxy reports the pool down. Check the affected members first."];
  else if (current && (!members.length || pool !== "UP"))
    summary = ["Incomplete", "warn", "Verify the selected pool and its member configuration."];
  else if (current && up < members.length)
    summary = ["Degraded", "warn", "The pool is up with reduced capacity. Review the member checks below."];
  else if (current && members.some(m => !m.ready))
    summary = ["Check needed", "warn", "HTTP checks are up. Verify VM mappings, inventory or changing health."];
  else if (current) summary = ["Healthy", "ok", "HAProxy and Nova agree for all members in this group."];
  return {
    summary, members,
    sources: [
      ["Nova inventory", ...nova],
      ["HAProxy metrics", ...metrics],
      ["Pool health", pool, pool === "DOWN" ? "bad" : summary[1],
       current ? up + " of " + members.length + " members UP" : "No fresh member data."],
    ],
  };
}

function paintDiagnostics() {
  const result = diagnoseInfrastructure(novaState, samples.at(-1), feed);
  if (!changed("diagnostics", result)) return;
  const [label, color, detail] = result.summary;
  if ($("diagnosticState").textContent !== label) $("diagnosticState").replaceChildren(pill(label, color));
  $("diagnosticSummary").textContent = detail;
  $("diagnosticSources").replaceChildren(...result.sources.map(([title, state, tone, text]) => {
    const card = element("div", "");
    const heading = element("div", "section-header");
    heading.append(element("strong", "", title), pill(state, tone));
    card.append(heading, element("p", "", text));
    return card;
  }));
  if (changed("diagnosticMembers", result.members)) {
    table("diagnosticMembers", ["Member", "Nova", "HTTP", "Next check"],
      result.members.map(m => [m.name === m.key ? m.name : m.name + " · " + m.key, m.power,
        pill(m.http, m.http === "UP" ? "ok" : m.http === "DOWN" ? "bad" : "warn"), m.hint]),
      "No current member checks for this group.");
  }
}
