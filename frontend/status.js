const $ = id => document.getElementById(id);
const COLORS = {blue: "#579bff", muted: "#94a3b8", grid: "#27364b"};
const timeFormat = new Intl.DateTimeFormat("en-GB", {timeStyle: "medium"});
const clock = value => timeFormat.format(new Date(value));
const labels = {
    unauthorized: "Credentials rejected",
    unconfigured: "Credentials missing",
    disconnected: "OpenStack disconnected",
    stale: "Live stream interrupted"
};
let samples = [];
let timer;
let lastEvents = null;

function element(tag, className, text) {
    const node = document.createElement(tag);
    node.className = className;
    if (text != null) node.textContent = text;
    return node;
}

function setVip(value) {
    const link = $("demoLink");
    if (value && link.getAttribute("href") === value) return;
    link.hidden = true;
    link.removeAttribute("href");
    if (!value) return;
    try {
        const target = new URL(value);
        if (!["https:", "http:"].includes(target.protocol) || target.username || target.password) return;
        link.href = target.href;
        link.hidden = false;
        link.removeAttribute("aria-disabled");
    } catch {
        // No VIP configured. Never substitute a local web server.
    }
}

function card(vm, history) {
    const node = element("article", "server-card");
    const title = element("div", "server-top");
    const state = vm.status === "ACTIVE" ? "healthy" : vm.status === "ERROR" ? "offline" : "unknown";
    title.append(element("h3", "server-name", vm.name || vm.id),
                 element("span", "server-status " + state, vm.status));
    const details = element("dl", "details");
    const size = (n, unit) => n == null ? "—" : n + " " + unit;
    for (const [label, value] of [
        ["IPv4", vm.ipv4.join(", ") || "—"],
        ["vCPU", vm.vcpus ?? "—"],
        ["RAM", size(vm.ram_mb, "MB")],
        ["Disk", size(vm.disk_gb, "GB")]
    ]) {
        const item = element("div", "");
        item.append(element("dt", "", label), element("dd", "", value));
        details.append(item);
    }
    const strip = element("div", "strip");
    strip.setAttribute("aria-hidden", "true");
    let active = 0, known = 0;
    for (const row of history) {
        const status = row.byId.get(vm.id)?.status;
        if (status) known++;
        if (status === "ACTIVE") active++;
        const mark = element("i", status === "ACTIVE" ? "" : status ? "inactive" : "unknown");
        mark.title = row.time + " · " + (status || "No reading");
        strip.append(mark);
    }
    node.append(title, element("code", "vm-uuid", vm.id), details, strip,
        element("p", "pass-count", active + "/" + known + " observations ACTIVE"));
    window.addVMControls?.(node, vm);
    window.addDeleteControl?.(node, vm);
    return node;
}

function renderEvents(rows) {
    const events = [];
    for (let n = 0; n < rows.length; n++) {
        const row = rows[n], prev = rows[n-1];
        const add = (type, text) => events.unshift([row.time, type, text]);
        if (row.state !== "connected") {
            if (prev?.state !== row.state) add("warning", labels[row.state]);
            continue;
        }
        if (!prev) continue;
        if (prev.state !== "connected") {
            add("recovery", "OpenStack connection restored");
            continue;
        }
        for (const [id, vm] of row.byId) {
            const old = prev.byId.get(id);
            if (!old) add("recovery", vm.name + " appeared in Nova");
            else if (vm.status !== old.status)
                add(vm.status === "ACTIVE" ? "recovery" : "warning",
                    vm.name + " · " + old.status + " → " + vm.status);
        }
        for (const [id, vm] of prev.byId) {
            if (!row.byId.has(id)) add("warning", vm.name + " left the inventory");
        }
    }
    const key = JSON.stringify(events);
    if (key === lastEvents) return;
    lastEvents = key;
    const nodes = events.map(([time, type, text]) => {
        const line = element("div", "event-row");
        const message = element("div", "event-message");
        message.append(element("span", "event-indicator " + type), element("span", "", text));
        line.append(element("time", "event-time", time), message);
        return line;
    });
    $("events").replaceChildren(...(nodes.length ? nodes : [
        element("div", "empty-events", "No changes in the current sample window.")
    ]));
}

let novaState = "connecting";
let lastFrame = "";
let paintedHistory = null;
let paintedState = null;

function render(rows) {
    if (!Array.isArray(rows) || !rows.length) throw Error("Missing history");
    const recent = rows.slice(-60);
    for (const row of recent) {
        if (row.source !== "openstack" || !Number.isFinite(Date.parse(row.checked_at)) ||
            (row.state === "connected" ? !Array.isArray(row.servers) ||
                !Number.isFinite(row.latency_ms) : !Object.hasOwn(labels, row.state))) {
            throw Error("Unexpected inventory sample");
        }
    }
    samples = recent;
    novaState = samples.at(-1).state;
    paintNova();
}

function paintNova() {
    if (document.hidden) return;
    const last = samples.at(-1);
    const connected = novaState === "connected";
    const message = connected ? "OpenStack connected" : labels[novaState] || "Checking Nova";
    if ($("summary").textContent !== message) {
        $("summary").textContent = message;
        $("service").className = connected ? "service online" : "service unknown";
    }
    if (!$("servers").hidden) paintServers();
}

function paintServers() {
    if (document.hidden || $("servers").hidden || novaState === "connecting") return;
    const last = samples.at(-1);
    if (paintedHistory === samples && paintedState === novaState) return;
    const changed = paintedHistory !== samples;
    if (changed && samples.length) {
        // Only the visible inventory needs per-VM maps and formatted history.
        for (const row of samples) {
            row.time = clock(row.checked_at);
            row.byId = new Map((row.servers || []).map(vm => [vm.id, vm]));
        }
        renderEvents(samples);
        drawMainChart();
    }
    paintedHistory = samples;
    paintedState = novaState;
    const stale = novaState === "stale";
    $("lastChecked").textContent = stale ? "Updates paused" : "Last attempt " + last.time;
    if (novaState !== "connected") {
        $("stream").className = "";
        $("stream").textContent = stale ? "No live data" : "Retrying";
        $("healthyCount").textContent = "VM states unknown";
        $("members").replaceChildren(element("div", "loading",
            novaState === "unauthorized" || novaState === "unconfigured"
                ? "Check the application credential and restart the dashboard."
                : "VM states unknown. Waiting for a fresh OpenStack response…"));
        if (stale) $("caption").textContent = "Historical data only · Stream interrupted";
        return;
    }
    const total = last.servers.length;
    const active = last.servers.filter(vm => vm.status === "ACTIVE").length;
    $("stream").textContent = "Live";
    $("stream").className = "live";
    $("healthyCount").textContent = active + " of " + total + " ACTIVE";
    $("members").replaceChildren(...(total ? last.servers.map(vm => card(vm, samples)) : [
        element("div", "loading", "Connected · No instances in this OpenStack project.")
    ]));
}

function setupCanvas(canvas) {
    const ratio = window.devicePixelRatio || 1;
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    const w = Math.round(width * ratio), h = Math.round(height * ratio);
    if (canvas.width !== w) canvas.width = w;
    if (canvas.height !== h) canvas.height = h;
    const ctx = canvas.getContext("2d");
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, width, height);
    return {
        ctx,
        width,
        height
    };

}


/* =========================
   Draw Chart Line
========================= */

function drawLine(
    ctx,
    values,
    color,
    left,
    top,
    width,
    height,
    maxValue
) {
    let connected = false;
    ctx.beginPath();
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = 2.5;
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    values.forEach((value, index) => {
        if (value === null) {
            connected = false;
            return;
        }
        const x = values.length === 1
            ? left + width / 2
            : left + (
                index / (values.length - 1)
            ) * width;
        const y = top + height -
            (value / maxValue) * height;
        if (connected) {
            ctx.lineTo(x, y);
        } else {
            ctx.moveTo(x, y);
        }
        ctx.fillRect(x - 1.5, y - 1.5, 3, 3);
        connected = true;
    });
    ctx.stroke();

}


function drawMainChart() {
    if ($("servers").hidden) return;
    const css = getComputedStyle(document.documentElement);
    for(const key in COLORS) COLORS[key] = css.getPropertyValue("--" + key).trim();
    const canvas = $("responseChart");
    const { ctx, width, height } =
        setupCanvas(canvas);
    const range = Number($("chartRange").value);
    const currentSamples = samples.slice(-range);
    $("caption").textContent = currentSamples.length + " requests · Gaps indicate missing data";
    const padding = {
        top: 15,
        right: 15,
        bottom: 32,
        left: 78
    };
    const chartWidth =
        width - padding.left - padding.right;
    const chartHeight =
        height - padding.top - padding.bottom;
    if (chartWidth <= 0 || chartHeight <= 0) {
        return;
    }
    const values = currentSamples
        .map(sample => sample.latency_ms)
        .filter(value => value !== null);
    const maxValue = Math.ceil(
        Math.max(1, ...values) * 1.2
    );
    ctx.font = '12px "Segoe UI", Arial';
    ctx.textBaseline = "middle";
    // Horizontal grid
    for (let i = 0; i <= 4; i++) {
        const y = padding.top +
            (chartHeight / 4) * i;
        const value = maxValue -
            (maxValue / 4) * i;
        ctx.beginPath();
        ctx.strokeStyle = COLORS.grid;
        ctx.lineWidth = 1;
        ctx.moveTo(padding.left, y);
        ctx.lineTo(width - padding.right, y);
        ctx.stroke();
        ctx.fillStyle = COLORS.muted;
        ctx.textAlign = "right";
        ctx.fillText(
            `${Number(value.toFixed(1))} ms`,
            padding.left - 10,
            y
        );
    }
    // Time labels
    const labelCount = Math.min(
        currentSamples.length,
        Math.max(1, Math.floor(chartWidth / 85))
    );
    for (let i = 0; i < labelCount; i++) {
        const index = labelCount === 1
            ? currentSamples.length - 1
            : Math.round(
                i * (currentSamples.length - 1) /
                (labelCount - 1)
            );
        const x = currentSamples.length === 1
            ? padding.left + chartWidth / 2
            : padding.left +
                (index / (currentSamples.length - 1))
                * chartWidth;
        ctx.fillStyle = COLORS.muted;
        ctx.textAlign = index === currentSamples.length - 1
            && currentSamples.length > 1
            ? "right"
            : "center";
        ctx.fillText(
            currentSamples[index].time,
            x,
            height - 10
        );
    }
    drawLine(ctx, currentSamples.map(row => row.latency_ms), COLORS.blue,
             padding.left, padding.top, chartWidth, chartHeight, maxValue);
}

const stream = new EventSource("/api/live");
// SSE frames contain the full rolling window. Keep just the newest while hidden.
let receivedAt = 0;
function stale() {
    clearTimeout(timer);
    lastFrame = "";
    novaState = "stale";
    paintNova();
}
function applyFrame() {
    if (document.hidden) return;
    if (!lastFrame || Date.now() - receivedAt > 16000) return stale();
    try {
        render(JSON.parse(lastFrame));
    } catch {
        stale();
    }
}
stream.onerror = stale;
stream.onmessage = event => {
    lastFrame = event.data;
    receivedAt = Date.now();
    clearTimeout(timer);
    timer = setTimeout(stale, 16000);
    applyFrame();
};
timer = setTimeout(stale, 16000);
document.addEventListener("visibilitychange", applyFrame);
function redraw() {
    if (!document.hidden && samples.length && novaState !== "stale") drawMainChart();
}
$("chartRange").addEventListener("change", redraw);
