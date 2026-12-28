(() => {
    const notice = document.createElement("div");
    notice.className = "cp-notice";
    notice.setAttribute("role", "status");
    notice.hidden = true;
    document.body.append(notice);
    const logout = document.getElementById("cpLogout");
    const headers = {"X-CloudPilot": "dashboard"};
    let live = null, busy = false, timer;
    const cooldown = new Map();

    function show(text) {
        clearTimeout(timer);
        notice.textContent = text;
        notice.hidden = false;
        timer = setTimeout(() => { notice.hidden = true; }, 6500);
    }

    function signIn() {
        location.replace("/login.html" + location.hash);
    }

    function refresh() {
        document.querySelectorAll(".vm-actions [data-action]").forEach(button => {
            const {id, action} = button.dataset;
            button.disabled = live === null || busy || (cooldown.get(id) || 0) > Date.now();
            const name = action[0].toUpperCase() + action.slice(1);
            button.textContent = live === false ? "Preview " + name : name;
        });
    }

    async function checkSession() {
        try {
            const result = await fetch("/api/session", {cache:"no-store"});
            if (result.status === 401) return signIn();
            if (!result.ok) throw Error();
            live = (await result.json()).live;
        } catch {
            live = null;
        }
        refresh();
    }

    logout.onclick = async () => {
        try {
            const result = await fetch("/api/session/logout", {method:"POST", headers});
            if (result.ok || result.status === 401) return signIn();
        } catch {}
        show("Sign out failed. Check the connection and try again.");
    };

    async function run(vm, action) {
        if (busy || live === null || (cooldown.get(vm.id) || 0) > Date.now()) return;
        busy = true;
        refresh();
        show(vm.name + " · Checking " + action + "…");
        try {
            const url = "/api/openstack/servers/" + encodeURIComponent(vm.id) + "/" + action;
            const result = await fetch(url, {
                method: "POST", redirect: "error", cache: "no-store",
                headers: {...headers, "X-Control-Mode": live ? "live" : "preview"}
            });
            if (result.status === 401) return signIn();
            const data = await result.json();
            show(vm.name + " · " + action + " · " + (data.message || data.detail || "Rejected"));
            if (result.status === 202) {
                cooldown.set(vm.id, Date.now() + 6000);
                setTimeout(refresh, 6100);
            }
        } catch {
            show("No confirmation. Check the VM state before retrying.");
        } finally {
            busy = false;
            refresh();
        }
    }

    let scheduled = false;
    const consoleBox = document.createElement("dialog");
    consoleBox.className = "instance-dialog vm-console";
    consoleBox.innerHTML = `<h2></h2><p class="muted"></p>
      <footer><button type="button">Refresh boot log</button>
      <button type="button" class="button primary">Open noVNC ↗</button>
      <button type="button">Close</button></footer><pre tabindex="0"></pre>`;
    document.body.append(consoleBox);
    const [readLog, openVnc, closeBox] = consoleBox.querySelectorAll("button");
    const output = consoleBox.querySelector("pre"), info = consoleBox.querySelector("p");
    let selected;
    closeBox.onclick = () => consoleBox.close();
    consoleBox.onclose = () => { selected = null; output.textContent = ""; };
    async function consoleRequest(vm, interactive) {
        const r = await fetch("/api/openstack/servers/"+encodeURIComponent(vm.id)+
          (interactive?"/console":"/console-log"), {
            method:interactive?"POST":"GET", headers, cache:"no-store", redirect:"error"
          });
        if(r.status===401) signIn();
        const result = await r.json();
        if(!r.ok) throw Error(result.detail || "Console unavailable.");
        return result;
    }
    readLog.onclick = async () => {
        const vm = selected;
        output.textContent = "Reading Nova console…";
        try {
            const data = await consoleRequest(vm,false);
            if(selected===vm) output.textContent = data.output.replace(/\x1b\[[0-9;]*[a-zA-Z]/g,"") || "No boot output yet.";
        } catch(e) { if(selected===vm) output.textContent=e.message; }
    };
    openVnc.onclick = async () => {
        const vm = selected, tab = window.open("about:blank","_blank");
        if(!tab){ info.textContent="Allow pop-ups for this dashboard."; return; }
        tab.opener = null;
        openVnc.disabled=true;
        try {
            const data = await consoleRequest(vm,true);
            if(selected===vm) tab.location.replace(data.url); else tab.close();
        } catch(e) {
            tab.close();
            if(selected===vm) info.textContent=e.message;
        } finally { if(selected===vm) openVnc.disabled=false; }
    };
    function consoleButton(vm) {
        const button=document.createElement("button");
        button.type="button";button.textContent="Console";
        button.onclick=()=>{
            selected=vm;
            consoleBox.querySelector("h2").textContent=vm.name+" · Console";
            info.textContent="Last 100 lines · Interactive console uses the guest login.";
            openVnc.disabled=!["ACTIVE","REBOOT","HARD_REBOOT"].includes(vm.status);
            consoleBox.showModal();
            readLog.onclick();
        };
        return button;
    }
    window.addVMControls = (node, vm) => {
        if (!vm.id) return;
        const bar = document.createElement("div");
        bar.className = "vm-actions";
        const actions = vm.status === "ACTIVE" ? ["reboot", "stop"] : vm.status === "SHUTOFF" ? ["start"] : [];
        for (const action of actions) {
            const button = document.createElement("button");
            button.type = "button";
            button.dataset.id = vm.id;
            button.dataset.action = action;
            button.setAttribute("aria-label", action + " " + vm.name + " " + vm.id);
            button.disabled = true;
            button.onclick = () => run(vm, action);
            bar.append(button);
        }
        bar.append(consoleButton(vm));
        if(vm.status==="ACTIVE"){
            const reset=document.createElement("button");
            reset.type="button";
            reset.textContent="Reset Console Password";
            reset.onclick=()=>window.resetConsolePassword(vm);
            bar.append(reset);
        }
        node.append(bar);
        if (!scheduled) {
            scheduled = true;
            queueMicrotask(() => { scheduled = false; refresh(); });
        }
    };
    checkSession();
    setInterval(checkSession, 30000);
    window.addEventListener("pageshow", e => { if (e.persisted) checkSession(); });
    document.addEventListener("visibilitychange", () => { if (!document.hidden) checkSession(); });
})();
