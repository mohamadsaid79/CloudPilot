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
          <label>Password<input required name="password" type="password" minlength="16" maxlength="128" autocomplete="new-password"></label>
          <small>16–128 characters. Letters, numbers, or symbols. No spaces at the start or end.</small>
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
        note(defaults,"Loading…");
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
        note(single,"Loading…");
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
        note(single,"Testing access…");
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
        note(single,"Saving password…");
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

;(() => {
  const byId = id => document.getElementById(id);
  const panel = byId("tgAlerts"), pair = byId("tgPair"), result = byId("tgResult");
  let busy = false;
  function node(tag, value, cls="") {
    const el = document.createElement(tag);
    el.textContent = value;
    el.className = cls;
    return el;
  }
  function button(title, callback, primary=false) {
    const b = node("button",title,primary?"button primary":"button");
    b.type="button";
    b.onclick=callback;
    return b;
  }
  function message(value, bad=false){
    result.className=bad?"pool-bad":"muted";
    result.textContent=value;
  }
  function render(s) {
    byId("tgState").textContent=!s.configured?"Set TELEGRAM_BOT_TOKEN in .env, then refresh.":
      !s.allowed?"Automatic alerts paused. Set TELEGRAM_ENABLED=true in .env. Manual tests still send.":
      s.listeners ? s.listeners+" listener(s) detected · DOWN and recovery alerts while the dashboard backend runs. Server and group alerts use HAProxy statistics without sending requests to your sites." : "No listeners detected yet. Check Load Balancers and the SSH connection.";
    const cards=byId("tgTargets");
    cards.replaceChildren();
    for(const kind of ["private","group"]){
      const t=s.targets[kind], card=node("div",""), row=node("div","","pool-row");
      row.append(node("strong",kind==="private"?"Personal chat":"Team group"));
      const on=s.allowed && s.configured && t?.enabled;
      row.append(node("span",on?"Enabled":"Off",on?"pool-good":"muted"));
      const actions=node("div","","pool-buttons");
      if(!t){
        if(s.configured)actions.append(button("Connect",()=>request("pair",kind),true));
      }else{
        if(s.configured)actions.append(button("Send test",()=>request("test",kind),!t.tested));
        if(t.enabled)actions.append(button("Turn off",()=>request("disable",kind)));
        else if(t.tested && s.allowed && s.configured)actions.append(button("Enable alerts",()=>request("enable",kind),true));
        actions.append(button("Disconnect",()=>{
          if(confirm("Disconnect this Telegram chat?"))request("remove",kind);
        }));
      }
      card.append(row,node("p",t?.name||"Not connected","muted"),actions);
      cards.append(card);
    }
    const history=byId("tgHistory");
    history.replaceChildren(...s.log.map(x=>node("p",[new Date(x.at).toLocaleString(),x.kind,x.result,x.message.replaceAll("\n"," · ")].join(" · "))));
    if(!s.log.length)history.textContent="No automatic alerts yet.";
  }
  async function request(action,kind){
    if(busy)return;
    busy=true;
    panel.querySelectorAll("button").forEach(b=>b.disabled=true);
    message("Checking…");
    try{
      const r=await fetch("/api/settings/telegram",{method:action?"POST":"GET",cache:"no-store",redirect:"error",
        headers:{"Content-Type":"application/json","X-CloudPilot":"dashboard"},
        body:action?JSON.stringify({action,kind}):undefined});
      if(r.status===401){location.replace("/login.html#settings");return;}
      const s=await r.json();
      if(!r.ok)throw Error(typeof s.detail==="string"?s.detail:"Check Telegram settings.");
      render(s);
      if(action){
        pair.replaceChildren();
        pair.hidden=!(s.command||s.candidate);
        if(s.command){
          const where=kind==="private"?"Open the bot and press Start.":"Add the bot to your team group.";
          pair.append(node("p",where+" Send this command in that chat within 5 minutes, then press Find chat."),
            node("code",s.command),node("p",""),button("Find chat",()=>request("find",kind),true));
        }else if(s.candidate){
          pair.append(node("p","Confirm destination: "+s.candidate),
            button("Confirm chat",()=>request("link",kind),true));
        }
      }
      message(s.error||({test:"Test sent. Check Telegram before enabling alerts.",enable:"Alerts enabled.",
        link:"Chat connected. Send a test first.",disable:"Alerts paused.",remove:"Disconnected."}[action]||""),!!s.error);
    }catch(e){message(e.message,true);}
    finally{busy=false;panel.querySelectorAll("button").forEach(b=>b.disabled=false);}
  }
  function refresh(){
    if(location.hash==="#settings")request();
    else {pair.hidden=true;pair.replaceChildren();}
  }
  window.addEventListener("hashchange",refresh);
  refresh();
})();
