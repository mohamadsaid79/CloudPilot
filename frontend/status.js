const $ = (id) => document.getElementById(id);

const SERVER_NAMES = ["web-01", "web-02"];

const COLORS = {
    blue: "#579bff",
    green: "#59dfb5",
    red: "#ff747f",
    muted: "#94a3b8",
    grid: "#27364b"
};

const REFRESH_INTERVAL = 3000;
const MAX_SAMPLES = 60;
const MAX_EVENTS = 10;

const samples = [];
const events = [];

let previousStatus = {};
let monitoringLost = false;
let latestMembers = [];


/* =========================
   Time Formatting
========================= */

function formatTime(date) {
    return new Date(date).toLocaleTimeString("en-GB", {
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit"
    });
}


/* =========================
   Server Icon
========================= */

function serverIcon() {
    return `
        <svg class="icon" viewBox="0 0 24 24">

            <rect x="3" y="3"
                  width="18" height="7"
                  rx="2"/>

            <rect x="3" y="14"
                  width="18" height="7"
                  rx="2"/>

            <path d="M7 6.5H7.1M7 17.5H7.1"/>

        </svg>
    `;
}


/* =========================
   Service Status
========================= */

function updateServiceStatus(members) {

    const healthy = members.filter(
        member => member.ready
    ).length;

    const total = members.length;

    $("healthyCount").textContent =
        `${healthy} of ${total} healthy`;

    if (healthy === total) {

        $("service").className = "service online";
        $("summary").textContent = "All healthy";

    } else if (healthy > 0) {

        $("service").className = "service degraded";
        $("summary").textContent = "Degraded";

    } else {

        $("service").className = "service offline";
        $("summary").textContent = "All checks failed";

    }

    const activeIndex = members.findIndex(
        member => member.ready
    );

    if (activeIndex !== -1) {

        $("demoLink").href =
            `http://127.0.0.1:${8001 + activeIndex}/`;

        $("demoLink").removeAttribute("aria-disabled");

    } else {

        $("demoLink").href = "#members";

        $("demoLink").setAttribute(
            "aria-disabled",
            "true"
        );

    }

}


/* =========================
   Render Server Cards
========================= */

function renderServers(members) {

    $("members").innerHTML = members.map((member, index) => {

        const healthy = member.ready;

        const state = healthy
            ? "healthy"
            : "offline";

        const statusText = healthy
            ? "Healthy"
            : "Failed";

        const latency = healthy
            ? `${member.latency_ms.toFixed(1)} ms`
            : "Check failed";

        return `

            <article class="server-card">

                <div class="server-top">

                    <div class="server-left">

                        <div class="server-icon">
                            ${serverIcon()}
                        </div>

                        <h3 class="server-name">
                            ${SERVER_NAMES[index]}
                        </h3>

                    </div>

                    <div class="server-status ${state}">
                        ${statusText}
                    </div>

                    <span class="latency ${healthy ? "" : "failed"}">
                        ${latency}
                    </span>

                </div>

                <canvas
                    class="mini-chart"
                    id="miniChart${index}">
                </canvas>

            </article>

        `;

    }).join("");

    drawMiniCharts();

}


/* =========================
   Events
========================= */

function addEvent(message, type, date = new Date()) {

    events.unshift({
        message,
        type,
        time: formatTime(date)
    });

    if (events.length > MAX_EVENTS) {
        events.pop();
    }

    renderEvents();

}


function renderEvents() {

    const container = $("events");

    container.replaceChildren();

    if (events.length === 0) {

        const empty = document.createElement("div");

        empty.className = "empty-events";

        empty.textContent =
            "No incidents recorded yet.";

        container.appendChild(empty);

        return;

    }

    events.forEach(event => {

        const row = document.createElement("div");
        row.className = "event-row";

        const time = document.createElement("span");
        time.className = "event-time";
        time.textContent = event.time;

        const message = document.createElement("div");
        message.className = "event-message";

        const indicator = document.createElement("span");

        indicator.className =
            `event-indicator ${event.type}`;

        const text = document.createElement("span");
        text.textContent = event.message;

        message.append(indicator, text);

        row.append(time, message);

        container.appendChild(row);

    });

}


/* =========================
   Detect Server Changes
========================= */

function detectChanges(members, checkedAt) {

    members.forEach(member => {

        const name = member.instance;
        const current = member.ready;
        const previous = previousStatus[name];

        if (previous === undefined) {

            if (!current) {

                addEvent(
                    `${name} failed its health check`,
                    "failure",
                    checkedAt
                );

            }

        } else if (previous !== current) {

            if (current) {

                addEvent(
                    `${name} recovered successfully`,
                    "recovery",
                    checkedAt
                );

            } else {

                addEvent(
                    `${name} failed its health check`,
                    "failure",
                    checkedAt
                );

            }

        }

        previousStatus[name] = current;

    });

}


/* =========================
   Save Chart Samples
========================= */

function saveSample(members, checkedAt) {

    samples.push({

        time: formatTime(checkedAt),

        values: members.map(member =>
            member.ready
                ? member.latency_ms
                : null
        )

    });

    if (samples.length > MAX_SAMPLES) {
        samples.shift();
    }

}


/* =========================
   Canvas Setup
========================= */

function setupCanvas(canvas) {

    const ratio = window.devicePixelRatio || 1;

    const width = canvas.clientWidth;
    const height = canvas.clientHeight;

    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);

    const ctx = canvas.getContext("2d");

    ctx.scale(ratio, ratio);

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


/* =========================
   Mini Charts
========================= */

function drawMiniCharts() {

    latestMembers.forEach((member, index) => {

        const canvas = $(`miniChart${index}`);

        if (!canvas) return;

        const { ctx, width, height } =
            setupCanvas(canvas);

        const values = samples
            .slice(-20)
            .map(sample => sample.values[index]);

        const validValues = values.filter(
            value => value !== null
        );

        const maxValue =
            Math.max(1, ...validValues) * 1.2;

        const color = member.ready
            ? COLORS.green
            : COLORS.red;

        drawLine(
            ctx,
            values,
            color,
            4,
            5,
            width - 8,
            height - 10,
            maxValue
        );

        if (!member.ready) {

            ctx.beginPath();

            ctx.strokeStyle = COLORS.red;

            ctx.setLineDash([5, 5]);

            ctx.moveTo(width - 35, height / 2);

            ctx.lineTo(width - 4, height / 2);

            ctx.stroke();

            ctx.setLineDash([]);

        }

    });

}


/* =========================
   Main Response Chart
========================= */

function drawMainChart() {

    const canvas = $("responseChart");

    const { ctx, width, height } =
        setupCanvas(canvas);

    const range = Number($("chartRange").value);

    const currentSamples = samples.slice(-range);

    const padding = {
        top: 15,
        right: 15,
        bottom: 32,
        left: 60
    };

    const chartWidth =
        width - padding.left - padding.right;

    const chartHeight =
        height - padding.top - padding.bottom;

    if (chartWidth <= 0 || chartHeight <= 0) {
        return;
    }

    const values = currentSamples
        .flatMap(sample => sample.values)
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

    // Web-01

    drawLine(
        ctx,
        currentSamples.map(sample => sample.values[0]),
        COLORS.blue,
        padding.left,
        padding.top,
        chartWidth,
        chartHeight,
        maxValue
    );

    // Web-02

    drawLine(
        ctx,
        currentSamples.map(sample => sample.values[1]),
        COLORS.green,
        padding.left,
        padding.top,
        chartWidth,
        chartHeight,
        maxValue
    );

}


/* =========================
   Monitoring Error
========================= */

function handleMonitoringError() {

    if (!monitoringLost) {

        addEvent(
            "Monitoring API unavailable",
            "warning"
        );

    }

    monitoringLost = true;

    $("service").className = "service unknown";

    $("summary").textContent = "Status unknown";

    $("healthyCount").textContent =
        "Monitoring unavailable";

    $("members").innerHTML = `
        <div class="loading">
            Unable to retrieve server status.
            Retrying automatically...
        </div>
    `;

    latestMembers = [];

    samples.push({
        time: formatTime(new Date()),
        values: [null, null]
    });

    if (samples.length > MAX_SAMPLES) {
        samples.shift();
    }

    $("demoLink").href = "#members";

    drawMainChart();

}


/* =========================
   Backend Connection
========================= */

async function fetchStatus() {

    const controller = new AbortController();

    const timeout = setTimeout(() => {
        controller.abort();
    }, 6000);

    try {

        const response = await fetch("/api/status", {
            method: "GET",
            cache: "no-store",
            signal: controller.signal
        });

        if (!response.ok) {
            throw new Error("API request failed");
        }

        const data = await response.json();

        if (!Array.isArray(data.members)) {
            throw new Error("Invalid API response");
        }

        const members = SERVER_NAMES.map(name =>
            data.members.find(
                member => member.instance === name
            )
        );

        const valid = members.every(member =>

            member &&
            typeof member.ready === "boolean" &&
            Number.isFinite(member.latency_ms) &&
            member.latency_ms >= 0

        );

        if (
            !valid ||
            !Number.isFinite(Date.parse(data.checked_at))
        ) {
            throw new Error("Invalid monitoring data");
        }

        if (monitoringLost) {

            addEvent(
                "Monitoring connection restored",
                "recovery",
                data.checked_at
            );

        }

        monitoringLost = false;

        latestMembers = members;

        detectChanges(members, data.checked_at);

        saveSample(members, data.checked_at);

        updateServiceStatus(members);

        renderServers(members);

        drawMainChart();

        $("lastChecked").textContent =
            `Last checked ${formatTime(data.checked_at)}`;

    } catch (error) {

        console.error("Monitoring error:", error);

        handleMonitoringError();

    } finally {

        clearTimeout(timeout);

        setTimeout(fetchStatus, REFRESH_INTERVAL);

    }

}


/* =========================
   Listeners
========================= */

$("chartRange").addEventListener(
    "change",
    drawMainChart
);

window.addEventListener("resize", () => {

    drawMainChart();

    drawMiniCharts();

});


/* =========================
   Start Dashboard
========================= */

fetchStatus();