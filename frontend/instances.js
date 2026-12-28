(() => {
    const create = document.getElementById("createInstance");
    const feedback = document.getElementById("instanceResult");
    const base = "/api/openstack/";
    let state = null, busy = false;
    const dialog = document.createElement("dialog");
    dialog.className = "instance-dialog";
    dialog.setAttribute("aria-labelledby", "instanceTitle");
    dialog.innerHTML = `
      <form>
        <h2 id="instanceTitle"></h2>
        <p class="muted" id="instanceHint"></p>
        <fieldset></fieldset>
        <p class="instance-error" role="alert"></p>
        <footer><button type="button">Cancel</button><button type="submit">Continue</button></footer>
      </form>`;
    document.body.append(dialog);
    const form = dialog.querySelector("form"), fields = form.querySelector("fieldset");
    const title = dialog.querySelector("h2"), hint = dialog.querySelector("#instanceHint");
    const error = dialog.querySelector("[role=alert]");
    const [cancel, submit] = dialog.querySelectorAll("button");
    cancel.onclick = () => dialog.close();
    dialog.oncancel = e => { if (busy) e.preventDefault(); };
    dialog.onclose = () => { fields.replaceChildren(); form.onsubmit = null; };
    async function api(path, method = "GET", body, live = false) {
        const r = await fetch(base + path, {
            method, cache: "no-store", redirect: "error",
            headers: {"Content-Type":"application/json", "X-CloudPilot":"dashboard",
                      "X-Control-Mode":live ? "live" : "preview"},
            body: body ? JSON.stringify(body) : undefined
        });
        if (r.status === 401) location.replace("/login.html#servers");
        const data = await r.json();
        if (!r.ok) throw Error(typeof data.detail === "string" ? data.detail : "Check the form values.");
        return data;
    }
    window.cloudpilotWebMap = () => state?.web || {};
    function paint() {
        create.disabled = busy || !state;
        create.textContent = state?.live ? "+ Create server" : "Preview creation";
        document.querySelectorAll(".instance-delete").forEach(b => {
            b.disabled = busy || !state;
            b.textContent = state?.live ? "Delete" : "Preview deletion";
        });
    }
    async function sync() {
        try { state = await api("managed-instances"); }
        catch (e) { state = null; feedback.textContent = e.message; }
        paint();
        if (typeof paintServers === "function") paintServers();
    }
    function field(label, name, choices) {
        const box = document.createElement("label");
        box.textContent = label;
        const input = document.createElement(choices ? "select" : "input");
        input.name = name;
        input.required = name !== "key";
        if (choices) for (const [id, text] of choices) input.add(new Option(text, id));
        box.append(input);
        fields.append(box);
        return input;
    }
    function open(vm) {
        const live = state.live, deleting = Boolean(vm);
        error.textContent = "";
        fields.replaceChildren();
        title.textContent = (live ? "" : "Preview · ") + (deleting ? "Delete server" : "Create server");
        submit.textContent = live ? (deleting ? "Delete permanently" : "Create server") : "Preview";
        submit.className = deleting ? "danger" : "button primary";
        submit.disabled = false;
        if (deleting) {
            const warning = state.web[vm.id] ?
                " HAProxy and the floating IP are not updated. Deleting the last healthy server takes the site offline." : "";
            hint.textContent = vm.name + " · " + vm.id + ". Deletion removes the VM and its local disk." + warning;
        } else {
            hint.textContent = "Private VM only. No floating IP or HAProxy changes. Check available RAM before creating.";
            const name = field("Server name", "name");
            name.placeholder = "lab-test-01";
            name.maxLength = 255;
            const group = window.poolChoices(field);
            submit.disabled = true;
            const original = name;
            error.textContent = "Loading OpenStack options…";
            api("instance-options").then(opts => {
                if (!original.isConnected || !dialog.open) return;
                if (!opts.images.length || !opts.flavors.length || !opts.networks.length)
                    throw Error("Check active images, flavors and private networks.");
                const byName = list => list.map(x => [x.id, x.name + " · " + x.id.slice(0,8)]);
                const image = field("Image", "image", byName(opts.images));
                const flavor = field("Flavor", "flavor", opts.flavors.map(f =>
                    [f.id, f.name + " · " + f.cpu + " vCPU · " + f.ram + " MB · " + f.disk + " GB"]));
                const network = field("Network", "network", byName(opts.networks));
                const key = field("Key pair", "key", [["","None"], ...opts.keys.map(k => [k,k])]);
                image.value = opts.images.find(x => x.name?.startsWith("cirros"))?.id || image.value;
                flavor.value = opts.flavors.find(x => x.name === "m1.micro")?.id || flavor.value;
                network.value = opts.networks.find(x => x.name === "private")?.id || network.value;
                if (opts.keys.includes("cloudpilot-key")) key.value = "cloudpilot-key";
                const security = window.labSecurity(field);
                const choose = () => {
                    const deploy = !!group.value;
                    security.parentElement.hidden = !deploy;
                    security.disabled = !deploy;
                    key.disabled = deploy;
                    if (deploy) {
                        image.value = (opts.images.find(i => i.name === "cloudpilot-ubuntu-24.04")
                            || opts.images.find(i => /ubuntu/i.test(i.name)))?.id || "";
                        flavor.value = opts.flavors.find(f => f.name === "ds512M")?.id || flavor.value;
                        key.value = "cloudpilot-key";
                    }
                    submit.disabled = deploy && (!live || !opts.keys.includes("cloudpilot-key"));
                    error.textContent = submit.disabled ? "Live mode and cloudpilot-key are required." : "";
                    hint.textContent = deploy
                        ? "Ubuntu · cloudpilot-key · Floating IP · copy static site · verify health · enable traffic. A failed deployment keeps the VM and allocated IP."
                        : "Standalone VM · No automatic Floating IP or HAProxy changes.";
                    submit.textContent = deploy ? "Create & deploy" : live ? "Create server" : "Preview";
                };
                group.onchange = choose;
                choose();
            }).catch(e => { if (original.isConnected) error.textContent = e.message; });
        }
        form.onsubmit = async e => {
            e.preventDefault();
            if (busy || submit.disabled) return;
            const body = deleting ? {confirm_id: vm.id} : Object.fromEntries(new FormData(form));
            const pool = body.pool;
            const security = body.security || null;
            delete body.security;
            delete body.pool;
            busy = fields.disabled = cancel.disabled = submit.disabled = true;
            paint();
            error.textContent = "Contacting Nova…";
            try {
                if (pool) {
                    body.key = "cloudpilot-key";
                    await window.startJoin({create:body, group:pool, security,
                        revision:form.elements.pool.dataset.revision});
                    feedback.textContent = "Deployment queued · " + body.name;
                    dialog.close();
                    return;
                }
                const data = await api(deleting ? "servers/" + encodeURIComponent(vm.id) : "servers",
                    deleting ? "DELETE" : "POST", body, live);
                feedback.textContent = (vm?.name || body.name) + " · " + data.message;

                dialog.close();
                await sync();
            } catch (err) {
                error.textContent = err.message + " Check the inventory before retrying.";
            } finally {
                busy = fields.disabled = cancel.disabled = submit.disabled = false;
                paint();
            }
        };
        dialog.showModal();
        if (deleting) cancel.focus();
    }
    create.onclick = () => open(null);
    window.addDeleteControl = (node, vm) => {
        if (!vm.id || !["ACTIVE","SHUTOFF","ERROR"].includes(vm.status)) return;
        const button = document.createElement("button");
        button.type = "button";
        button.className = "instance-delete";
        button.disabled = busy || !state;
        button.textContent = state?.live ? "Delete" : "Preview deletion";
        button.setAttribute("aria-label", "Delete " + vm.name + " " + vm.id);
        button.onclick = () => open(vm);
        const actions = node.querySelector(".vm-actions") || node;
        actions.append(button);
        if (vm.status === "ACTIVE") {
            const join = document.createElement("button");
            join.type = "button";
            join.textContent = "IP & deploy";
            join.onclick = () => window.openJoin(vm.id);
            actions.append(join);
        }
    };
    sync();
    setInterval(() => { if (!document.hidden && !document.getElementById("servers").hidden && !busy) sync(); }, 15000);
})();
