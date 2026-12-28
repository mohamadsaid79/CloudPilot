(() => {
    const defaults = document.getElementById("defaultConsole");
    const badge = document.getElementById("defaultState");
    const disable = document.getElementById("disableConsole");
    const dialog = document.getElementById("passwordDialog");
    const single = dialog.querySelector("form");
    const cancel = single.querySelector("button[type=button]");
    const check = document.getElementById("consoleCheck");
    const mode = single.elements.mode;
    let target, saving = false, resetting = false;
    for (const form of [defaults, single]) {
        form.querySelector(".console-inputs").innerHTML = `
          <label>Console password<input required name="password" type="password" minlength="16" maxlength="128" autocomplete="new-password"></label>
          <small>16–128 characters. Use English letters, digits or symbols. Avoid spaces at either end.</small>
          <label>Confirm password<input required name="confirm" type="password" minlength="16" maxlength="128" autocomplete="new-password"></label>`;
    }
    function clear(form) {
        form.elements.password.value = form.elements.confirm.value = "";
    }
    function note(form, text, error=false) {
        const p = form.querySelector("[role=status]");
        p.className = error ? "pool-bad" : "muted";
        p.textContent = text;
    }
    function values(form, action) {
        if (action === "default" || action === "disable") return {mode:action};
        const password = form.elements.password.value;
        if (password !== form.elements.confirm.value) throw Error("Passwords do not match.");
        return {mode:action,password,confirm:password};
    }
    async function request(path="", data) {
        const res = await fetch("/api/settings/console"+path,{
            method:data?"POST":"GET",cache:"no-store",redirect:"error",
            headers:{"Content-Type":"application/json","X-CloudPilot":"dashboard","X-Control-Mode":"live"},
            body:data?JSON.stringify(data):undefined
        });
        if (res.status === 401) location.replace("/login.html"+location.hash);
        const result = await res.json();
        if (!res.ok) throw Error(typeof result.detail==="string"?result.detail:"Check the console settings.");
        return result;
    }
    function draw(enabled,live){
        badge.textContent=enabled?"Enabled":"Off";
        badge.className=enabled?"pool-good":"muted";
        disable.hidden=!enabled;
        for(const b of defaults.querySelectorAll("button")) b.disabled=!live;
    }
    async function refresh(){
        if(location.hash!=="#settings"){clear(defaults);return;}
        if(saving)return;
        note(defaults,"Checking settings…");
        draw(false,false);
        try{
            const s=await request();
            if(saving)return;
            draw(s.enabled,s.live);
            note(defaults,s.live?"":"Live VM control is disabled.");
        }catch(e){note(defaults,e.message,true);}
    }
    async function save(action){
        if(saving)return;
        saving=true;
        for(const b of defaults.querySelectorAll("button")) b.disabled=true;
        try{
            const result=await request("",values(defaults,action));
            draw(action==="save",true);
            note(defaults,result.message);
        }catch(e){
            for(const b of defaults.querySelectorAll("button")) b.disabled=false;
            note(defaults,e.message,true);
        }finally{clear(defaults);saving=false;}
    }
    defaults.onsubmit=e=>{e.preventDefault();save("save");};
    disable.onclick=()=>save("disable");
    mode.onchange=()=>{
        clear(single);
        const custom=mode.value==="custom";
        single.querySelector(".console-inputs").hidden=!custom;
        single.elements.password.disabled=single.elements.confirm.disabled=!custom;
    };
    const submit=single.querySelector("button[type=submit]");
    window.resetConsolePassword=async vm=>{
        target=vm;
        single.reset();
        mode.value="custom";
        mode.onchange();
        cancel.textContent="Cancel";
        check.disabled=mode.disabled=submit.disabled=true;
        document.getElementById("passwordVM").textContent=vm.name+" · "+vm.id.slice(0,8);
        note(single,"Checking settings…");
        dialog.showModal();
        try{
            const s=await request();
            if(target!==vm)return;
            mode.options[1].disabled=!s.enabled;
            check.disabled=mode.disabled=submit.disabled=!s.live;
            note(single,s.live?(s.enabled?"":"No saved default. Enter a custom password."):"Live VM control is disabled.");
        }catch(e){note(single,e.message,true);}
    };
    cancel.onclick=()=>dialog.close();
    dialog.oncancel=e=>{if(resetting)e.preventDefault();};
    dialog.onclose=()=>{clear(single);target=null;};
    check.onclick=async ()=>{
        if(resetting || check.disabled)return;
        resetting=cancel.disabled=check.disabled=mode.disabled=submit.disabled=true;
        note(single,"Checking the VM without changing the password…");
        try {
            const result=await request("/"+encodeURIComponent(target.id),{mode:"check"});
            note(single,result.message);
        }catch(e){note(single,e.message,true);}
        finally{resetting=cancel.disabled=check.disabled=mode.disabled=submit.disabled=false;}
    };
    single.onsubmit=async event=>{
        event.preventDefault();
        if(resetting||submit.disabled)return;
        resetting=check.disabled=submit.disabled=cancel.disabled=mode.disabled=true;
        note(single,"Verifying VM identity and updating the console…");
        try{
            const result=await request("/"+encodeURIComponent(target.id),values(single,mode.value));
            note(single,result.message);
            cancel.textContent="Close";
        }catch(e){
            note(single,e.message,true);
            check.disabled=mode.disabled=submit.disabled=false;
        }finally{resetting=cancel.disabled=false;clear(single);}
    };
    window.addEventListener("hashchange",refresh);
    window.addEventListener("pagehide",()=>{clear(defaults);clear(single);});
    refresh();
})();
