(() => {
  const dlg=$("poolEditor"), form=$("poolForm"), f=form.elements, msg=$("poolMessage");
  let state, counters=[], editing, deleting=false, reviewed, busy=false, reading=false, polling=false;
  let picks=[], primaryStats;
  try { localStorage.removeItem("cp-pending-pools"); } catch {}
  const text=(tag,label,cls="")=>element(tag,cls,label);
  const vm=id=>state?.vms.find(v=>v.id===id);
  const key=g=>"cp_"+g.id.replaceAll("-","");
  const active=()=>!document.hidden && location.hash==="#pools";
  const original=g=>g.id==="original";
  const algorithmLabels = {roundrobin:"Round Robin",leastconn:"Least Connections",source:"Source IP (IP Hash)"};
  const algorithmLabel = value => Object.hasOwn(algorithmLabels,value) ? algorithmLabels[value] : "Unknown";
  async function api(path="",body) {
    const r=await fetch("/api/pools"+path,{cache:"no-store",method:body?"POST":"GET",
      headers:{"Content-Type":"application/json","X-CloudPilot":"dashboard","X-Control-Mode":path==="/apply"?"live":"preview"},
      body:body?JSON.stringify(body):undefined});
    if(r.status===401) location.replace("/login.html#pools");
    const data=await r.json();
    if(!r.ok) throw Error(typeof data.detail==="string"?data.detail:"Check group fields and member ports.");
    return data;
  }

  function choices(choice,data){
    choice.dataset.revision=data.revision;
    for(const g of [data.original,...data.groups]){
      const option=new Option(g.company+" / "+g.name+" · :"+g.port,g.id);
      option.disabled=!data.live || data.deploy_version!==1 || g.path!=="/health";
      choice.add(option);
    }
  }
  window.poolChoices=field=>{
    const choice=field("Load balancer (optional)","pool",[["","None (standalone)"]]);
    choice.required=false;
    api().then(data=>choices(choice,data)).catch(()=>choice.add(new Option("Agent offline · standalone only","")));
    return choice;
  };
  async function jobsApi(path="",body){
    const r=await fetch("/api/onboarding"+path,{method:body?"POST":"GET",cache:"no-store",
      headers:{"Content-Type":"application/json","X-CloudPilot":"dashboard","X-Control-Mode":"live"},
      body:body?JSON.stringify(body):undefined});
    if(r.status===401) location.replace("/login.html#servers");
    const data=await r.json();
    if(!r.ok) throw Error(typeof data.detail==="string"?data.detail:"Check deployment options.");
    return data;
  }
  window.labSecurity=field=>{
    const select=field("Security group","security",[["","Auto · cloudpilot-web"]]);
    select.required=false;
    jobsApi("/security").then(groups=>{
      for(const g of groups)select.add(new Option(g.name+" · "+g.id.slice(0,8),g.id));
    }).catch(()=>select.title="Check Neutron permissions");
    return select;
  };
  let lastDismissed="",last="",watching=false;
  async function watch(){
    if(watching)return;
    watching=true;
    try {
      const jobs=await jobsApi();
      const job=jobs[0];
      $("deploymentLog").hidden=!job;
      $("deploymentRows").replaceChildren(...jobs.map(item=>text("p",
        [new Date(item.started*1000).toLocaleString(),item.name,item.ip,item.status,item.message].filter(Boolean).join(" · "))));
      if(!job||lastDismissed===job.id+job.status){
        for(const id of ["serverDeployment","poolDeployment"])$(id).hidden=true;
        return;
      }
      for(const id of ["serverDeployment","poolDeployment"]){
        const box=$(id);
        box.hidden=false;
        box.className="deployment "+job.status;
        box.textContent=[job.name,job.ip,job.status.toUpperCase(),job.message,
          ["interrupted","failed"].includes(job.status) && job.server?"Check Servers · IP & deploy to retry on the existing VM.":""].filter(Boolean).join(" · ");
        if(job.status!=="running")box.append(" ",button("Dismiss",()=>{
          lastDismissed=job.id+job.status;
          for(const id of ["serverDeployment","poolDeployment"])$(id).hidden=true;
        }));
      }
      if(last!==job.status+job.id && job.status!=="running" && active() && !dlg.open)load();
      last=job.status+job.id;
    }catch(e){for(const id of ["serverDeployment","poolDeployment"]){
      $(id).hidden=false;$(id).textContent="Deployment status unavailable · "+e.message;
    }}finally{watching=false;}
  }
  window.startJoin=async body=>{await jobsApi("",body);watch();};
  setInterval(()=>{if(!document.hidden && (active()||location.hash==="#servers"))watch();},4000);
  watch();
  const join=$("joinDialog"), jf=join.querySelector("form");
  window.openJoin=async (id,group=null)=>{
    const info=$("joinInfo"), submit=$("joinSubmit"), fields=jf.querySelector("fieldset");
    fields.replaceChildren();
    submit.disabled=true;
    info.textContent="Loading options…";
    join.showModal();
    try{
      const data=await api();
      if(!join.open)return;
      const v=data.vms.find(x=>x.id===id);
      if(!v||v.status!=="ACTIVE")throw Error("Refresh and wait for ACTIVE.");
      $("joinName").textContent=v.name+" · "+id.slice(0,8);
      function field(title,name,options){
        const label=text("label",title), select=element("select","");
        select.name=name;
        for(const [value,title] of options)select.add(new Option(title,value));
        label.append(select);fields.append(label);return select;
      }
      const pool=field("Add to","pool",[["","Floating IP only"]]);
      choices(pool,data);
      const sg=window.labSecurity(field);
      if(group)pool.value=group;
      function update(){
        sg.parentElement.hidden=!pool.value;
        const reason=!data.live?"Enable live mode first.":pool.value && v.key!=="cloudpilot-key"?
          "Needs cloudpilot-key. This server uses "+(v.key||"no key")+".":pool.selectedOptions[0]?.disabled?
          "Needs Auto Deploy and /health.":!pool.value&&v.ips.length?"This server already has a floating IP. Pick a group to deploy.":"";
        submit.disabled=!!reason;
        submit.textContent=pool.value?"Deploy & add":"Assign IP";
        info.textContent=reason||(pool.value?
          "Ubuntu only · "+(v.ips[0]||"Assigns a floating IP")+", deploys site files, checks health, then sends traffic.":
          "Attaches a floating IP without changing traffic.");
      }
      pool.onchange=update;update();
      jf.onsubmit=async event=>{
        event.preventDefault();
        if(submit.disabled)return;
        submit.disabled=true;
        try{
          await window.startJoin({server:id,group:pool.value||null,security:pool.value?sg.value||null:null,revision:data.revision});
          join.close();
        }catch(e){info.textContent=e.message;submit.disabled=false;}
      };
    }catch(e){info.textContent=e.message;}
  };
  $("joinClose").onclick=()=>join.close();
  function button(label,fn,cls=""){
    const b=text("button",label,cls); b.type="button"; b.onclick=fn; return b;
  }
  function stat(g,m){
    if(original(g)) return m?primaryStats?.members?.[m.id]:primaryStats?.front;
    const r=counters.find(r=>r.pxname===key(g)+(m?"":"_in")&&r.svname===(m?m.id:"FRONTEND"));
    return r && {status:r.status,ok:+r.hrsp_2xx + +r.hrsp_3xx,failed:+r.hrsp_4xx + +r.hrsp_5xx,scur:r.scur};
  }
  function updateStats(){
    for(const card of $("poolList").children) {
      const g=card.group,s=stat(g);
      card.querySelector(".pool-count").textContent=s? s.ok+" OK · "+s.failed+" failed":"No stats";
      const counts=g.members.map(m=>stat(g,m));
      const total=counts.reduce((sum,r)=>sum+(r?r.ok+r.failed:0),0);
      card.querySelectorAll("tbody tr").forEach((tr,i)=>{
        const m=g.members[i], row=stat(g,m), status=m.drain?"DRAIN":row?.status || "Unknown";
        tr.cells[2].textContent=status;
        tr.cells[2].className=status==="UP"?"pool-good":status==="DOWN"?"pool-bad":"";
        tr.cells[4].textContent=row?row.ok+" / "+row.failed:"—";
        tr.cells[5].textContent=row?.scur??"—";
        tr.cells[6].textContent=row&&total?((row.ok+row.failed)*100/total).toFixed(1)+"%":"—";
      });
    }
  }
  function draw(){
    const list=$("poolList");list.replaceChildren();if(!state)return;
    for(const g of [state.original,...state.groups]){
      if($("poolCompany").value && $("poolCompany").value!==g.company) continue;
      const card=element("article",""), top=element("div","pool-row"),tags=element("div","pool-tags");
      card.group=g;
      top.append(text("h2",g.company+" / "+g.name));
      const link=text("a","Open :"+g.port+" ↗");
      link.href="http://"+(g.host||state.host)+":"+g.port+"/"; link.target="_blank";link.rel="noopener noreferrer";
      top.append(link);
      for(const v of [original(g)?"Fixed port":"Managed",algorithmLabel(g.algorithm),"GET "+(g.path||"—"),g.members.length+" members"])
        tags.append(text("span",v));
      tags.append(text("span","","pool-count"));
      const scroll=element("div","pool-scroll"),table=element("table",""),head=table.createTHead().insertRow();
      for(const h of ["Server","Address","Status","Weight","OK / Failed","Active connections","Share"]) head.append(text("th",h));
      const body=table.createTBody();
      for(const m of g.members){
        const row=body.insertRow();
        const name=original(g)?(vm(m.uuid)?.name||state.vms.find(v=>v.ips.includes(m.ip))?.name||"Unmatched"):vm(m.id)?.name||m.id;
        for(const val of [name,m.ip+":"+m.port,"—",m.drain?0:m.weight,"—","—","—"]) row.insertCell().textContent=val;
        row.title=m.id;
      }
      scroll.append(table);
      const actions=element("div","pool-buttons");
      {
        actions.append(button("Edit",()=>open(g)));
        actions.append(button("Traffic",()=>window.showTraffic(g.id)));
      }
      const copy=button("Duplicate",()=>open(g,true));
      copy.disabled=!state.ports.length;actions.append(copy);
      if(!original(g)) actions.append(button("Delete",()=>open(g,false,null,true),"danger"));
      card.append(top,tags,scroll,actions);list.append(card);
    }
    updateStats();
  }
  async function poll(){
    if(!active()||!state||polling) return;
    polling=true;
    try {
      primaryStats=null;
      const [primary,managed]=await Promise.all([
        fetch("/api/traffic",{cache:"no-store"}).then(r=>r.json()).catch(()=>null),
        state.groups.length?api("/stats").catch(()=>null):[]
      ]);
      primaryStats=primary?.current;
      counters=managed||[];
      if(!managed)msg.textContent="Managed statistics offline. Refresh to reconnect.";
    }
    catch {counters=[];msg.textContent="Managed statistics offline. Refresh to reconnect."; }
    finally {polling=false;updateStats();}
  }
  async function load(note=""){
    if(reading || !active()) return;
    reading=true;$("poolCompany").disabled=true;$("poolNew").disabled=true;msg.textContent="Loading groups…";
    try{
      state=await api();counters=[];
      const filter=$("poolCompany"),previous=filter.value;
      filter.replaceChildren(new Option("All companies",""));
      for(const c of new Set([state.original,...state.groups].map(g=>g.company))) filter.add(new Option(c,c));
      filter.value=Array.from(filter.options).some(o=>o.value===previous)?previous:"";
      msg.textContent=[note,state.live?"Live changes enabled":"Preview mode",state.warning || "New groups use ports 9200–9299."].filter(Boolean).join(" · ");
      $("poolNew").disabled=!state.ports.length;
      draw();poll();
    }catch(e){state=null;$("poolList").replaceChildren();msg.textContent=e.message;}
    finally{reading=false;$("poolCompany").disabled=!state;}
  }
  function member(v,m,selected){
    const row=element("div","pool-member");
    function control(label,type,value){
      const box=text("label",label,type==="checkbox"?"pool-check":"");
      const input=element(type==="select"?"select":"input","");
      if(type==="checkbox"){input.type=type;input.checked=!!value;box.prepend(input);}
      else {if(type==="number"){input.type=type;input.min=1;input.max=65535;input.value=value;}box.append(input);}
      row.append(box);return input;
    }
    const check=control(v.name+" · "+v.id.slice(0,8),"checkbox",m||selected);
    const addr=control("Floating IP","select");
    for(const ip of v.ips) addr.add(new Option(ip,ip));
    if(m && !v.ips.includes(m.ip)) addr.add(new Option("Missing · "+m.ip,m.ip));
    if(m)addr.value=m.ip;
    if(!v.ips.length&&!m){addr.add(new Option("Needs Floating IP",""));check.disabled=true;}
    const port=control("Port","number",m?.port||f.defaultPort.value),weight=control("Weight","number",m?.weight||1);
    weight.max=256;
    weight.title="Relative server weight (1–256). Equal weights give equal shares with Round Robin.";
    const drain=control("Drain","checkbox",m?.drain);
    drain.title="Stop new regular traffic without powering off the VM. Health checks continue.";
    const toggle=()=>{for(const x of [addr,port,weight,drain])x.disabled=!check.checked;};
    check.onchange=()=>{if(!m)port.value=f.defaultPort.value;toggle();};toggle();
    picks.push(()=>check.checked?{id:v.id,ip:addr.value,port:+port.value,weight:+weight.value,drain:drain.checked}:null);
    $("poolMembers").append(row);
    if(!m && !deleting && editing){
      const action=button(v.status==="ACTIVE"?"IP & deploy · "+v.name:"Wait for ACTIVE · "+v.name,()=>{
        dlg.close();window.openJoin(v.id,editing.id);
      });
      action.disabled=v.status!=="ACTIVE";
      $("poolMembers").append(action);
    }
  }
  function edit(){
    reviewed=null;$("poolReview").hidden=true;$("poolFields").hidden=deleting;
    $("poolBack").hidden=true;$("poolSubmit").hidden=false;$("poolSubmit").textContent="Review changes";
    $("poolError").textContent=deleting?"This deletes the group only. Your servers are kept.":"";
  }
  function open(g,copy=false,selected=null,remove=false){
    deleting=remove;editing=copy?null:g;picks=[];form.reset();edit();
    $("poolTitle").textContent=remove?"Delete "+g.company+" / "+g.name:editing?"Edit load balancer":"Create load balancer";
    f.company.value=g?.company||$("poolCompany").value;
    f.site.value=(g?.name||"")+(copy?" copy":"");
    $("siteTemplateRow").hidden=!!editing||remove;
    f.template.replaceChildren(new Option("Already deployed / manual",""));
    if(state.template_version===1){
      for(const t of state.templates||[])f.template.add(new Option(t.name+" — "+t.description,t.id));
    }
    f.template.disabled=!!editing||remove||f.template.options.length===1;
    f.template.title=f.template.disabled&&!editing?"Update the Ubuntu agent to install the website catalog.":"All selected VMs receive the same template.";
    f.template.onchange=()=>{
      if(!f.site.value.trim()&&f.template.value){
        f.site.value=(state.templates||[]).find(t=>t.id===f.template.value)?.name||"";
      }
      if(f.template.value)f.path.value="/health";
    };
    f.port.replaceChildren();
    $("deployRow").hidden=!editing||remove;
    $("autoDeploy").checked=!!editing&&!remove;
    const primary=editing?.id==="original";
    const listenerHost = g?.host || state.host;
    $("poolPortLabel").textContent = listenerHost ? "Listener port ("+listenerHost+")" : "Listener port";
    f.port.disabled=primary;
    for(const p of (primary?[g.port]:[...(editing?[g.port]:[]),...state.ports]))f.port.add(new Option(p,p));
    f.algorithm.value=g?.algorithm||"roundrobin";f.path.value=g?.path||"/health";
    f.defaultPort.value=g?.members[0]?.port||8001;
    $("poolMembers").replaceChildren();
    let matched=0;
    const vms=[...state.vms];
    if(editing && !primary) for(const m of g.members) if(!vm(m.id)) vms.push({id:m.id,name:"Unavailable",ips:[]});
    for(const v of vms){
      const m=g?.members.find(x=>original(g)?v.ips.includes(x.ip)&&(!x.uuid||x.uuid===v.id):x.id===v.id);
      if(m)matched++;
      member(v,m,v.id===selected);
    }
    if(primary){
      $("poolError").textContent="Changes affect the live site on port 9000.";
      if(matched!==g.members.length){
        $("poolError").textContent="Some existing addresses do not match Nova. Refresh and verify floating IP ownership before editing.";
        $("poolSubmit").hidden=true;
      }
    }
    if(copy && matched!==g.members.length) $("poolError").textContent="Some members could not be matched. Verify the selection.";
    dlg.showModal();
  }
  function describe(g){
    if(!g)return "No listener";
    return [g.company+" / "+g.name+" · :"+g.port+" · "+algorithmLabel(g.algorithm)+" · GET "+g.path,
      ...g.members.map(m=>(m.uuid?(vm(m.uuid)?.name||m.uuid):vm(m.id)?.name||m.id)+" → "+m.ip+":"+m.port+(m.drain?" · DRAIN":" · weight "+m.weight))].join("\n");
  }
  form.onsubmit=async e=>{
    e.preventDefault();if(busy||$("poolSubmit").hidden)return;
    busy=true;for(const b of form.querySelectorAll("button"))b.disabled=true;
    $("poolError").textContent="Validating…";
    try{
      if(!reviewed){
        const group=deleting?editing:{id:editing?.id||crypto.randomUUID(),company:f.company.value.trim(),name:f.site.value.trim(),
          port:+f.port.value,algorithm:f.algorithm.value,path:f.path.value,members:picks.map(p=>p()).filter(Boolean)};
        if(!group.members.length)throw Error("Select a VM with a floating IP first.");
        const template=!editing&&!deleting?f.template.value||null:null;
        if(template){
          const occupied=new Set([state.original,...state.groups].flatMap(g=>g.members.flatMap(m=>[m.id,m.uuid,m.ip])));
          if(group.path!=="/health")throw Error("Website templates require /health.");
          if(group.members.some(m=>occupied.has(m.id)||occupied.has(m.ip)||m.drain||m.port<1024||
            vm(m.id)?.status!=="ACTIVE"||vm(m.id)?.key!=="cloudpilot-key")){
            throw Error("Choose fresh ACTIVE Ubuntu VMs with cloudpilot-key, a Floating IP, and an unprivileged port. Existing pool members are protected.");
          }
        }
        const deploy=!!template||!!editing&&!deleting&&$("autoDeploy").checked&&
          group.members.some(m=>!editing.members.some(old=>old.ip===m.ip));
        const body={revision:state.revision,group,delete:deleting,deploy};
        if(template)body.template=template;
        const preview=await api("/preview",body);
        if(deploy&&!preview.deploy?.length) throw Error("Update backend and Ubuntu agent first.");
        if(template&&preview.template?.id!==template)throw Error("Ubuntu agent did not verify the selected template.");
        reviewed={...body,plan:preview.plan};
        $("poolFields").hidden=true;$("poolReview").hidden=false;
        $("poolReview").textContent="BEFORE\n"+describe(preview.before)+"\n\nAFTER\n"+describe(preview.after);
        if(template){
          $("poolReview").textContent+="\n\nWEBSITE TEMPLATE: "+preview.template.name+
            " · "+preview.template.checksum.slice(0,12)+"\nDeploy the same static site to "+preview.deploy.join(", ")+
            ". Existing sites are protected. Verify files and HTTP before enabling routing.";
        }else if(deploy) $("poolReview").textContent+="\n\nAUTO DEPLOY → "+preview.deploy.join(", ")+
          "\nCopy public static files from an UP member, start cloudpilot-web, verify files and HTTP, then enable routing.";
        $("poolSubmit").textContent=deploy?"Deploy & apply":deleting?"Delete listener":group.id==="original"?"Apply to :9000":"Apply & reload";
        $("poolSubmit").hidden=!state.live;$("poolBack").hidden=deleting;
        $("poolError").textContent=state.live?(group.id==="original"?"Live :9000 · HAProxy may restart briefly. Requests may fail and counters reset.":"Only managed listeners reload. Their counters may reset."):"Preview only · CLOUDPILOT_POOLS_LIVE=1 required.";
      }else{
        if(reviewed.deploy) $("poolError").textContent="Deploying and verifying the site before routing… Keep this window open.";
        const result=await api("/apply",reviewed);
        watch();dlg.close();$("poolCompany").value="";await load((result.deployed?
          "Deployed "+result.deployed.files+" files from "+result.deployed.source+" to "+result.deployed.targets.join(", ")+" · ":"")+"Saved · "+result.backup);
      }
    }catch(e){
      $("poolError").textContent=e.message+(reviewed?.deploy?" Check the target and refresh the pool before trying again.":"");
    }
    finally{busy=false;for(const b of form.querySelectorAll("button"))b.disabled=false;}
  };
  dlg.oncancel=e=>{if(busy)e.preventDefault();};
  $("poolBack").onclick=edit;$("poolCancel").onclick=()=>dlg.close();
  $("poolCompany").onchange=draw;$("poolNew").onclick=()=>open(null);$("poolRefresh").onclick=()=>load();
  const route=()=>{if(active()&&!dlg.open)load();};
  window.addEventListener("hashchange",route);document.addEventListener("visibilitychange",route);
  setInterval(poll,5000);route();
})();
