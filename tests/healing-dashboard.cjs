const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname,"../frontend/healing.js"),"utf8");
const id = "11111111-1111-4111-8111-111111111111";
const server = {id,name:"Juniper Coffee House",status:"ACTIVE"};
class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.dataset = {}; }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = items; }
  querySelectorAll(tag) { return this.children.flatMap(c => [ ...(c.tag === tag ? [c] : []), ...c.querySelectorAll(tag) ]); }
}
const settle = () => new Promise(resolve=>setImmediate(resolve));
async function setup(data, confirmed = true) {
  const nodes = new Map(), requests = [];
  const state = structuredClone(data);
  function get(id) { if(!nodes.has(id)) nodes.set(id,new Element("div")); return nodes.get(id); }
  const sandbox = {
    document:{getElementById:get,createElement:tag=>new Element(tag)},
    location:{hash:"#self-healing"},
    window:{confirm:()=>confirmed,addEventListener:()=>{}},
    setInterval:()=>{},
    fetch:async (url,opts)=>{
      requests.push({url,opts});
      if(opts.method === "POST") {
        const {action,name} = JSON.parse(opts.body);
        if(action==="enroll") state.targets[id]=name;
        else delete state.targets[id];
        return {ok:true,json:async()=>({message:"Saved"})};
      }
      return {ok:true,json:async()=>structuredClone(state)};
    }
  };
  vm.runInNewContext(source,sandbox);
  await settle();
  return {get, requests,buttons:()=>get("healingServers").querySelectorAll("button")};
}
test("enroll and remove send only explicit confirmed UUID changes",async()=>{
  const ui = await setup({targets:{},live:true,paused:false,inventory_fresh:true,servers:[server]});
  assert.equal(ui.buttons()[0].textContent,"Enable self-healing");
  await ui.buttons()[0].onclick();
  assert.equal(ui.get("healingCount").textContent,1);
  assert.equal(ui.buttons()[0].textContent,"Remove enrollment");
  assert.deepEqual(JSON.parse(ui.requests.find(r=>r.opts.method==="POST").opts.body),{action:"enroll",name:server.name});
  await ui.buttons()[0].onclick();
  assert.equal(ui.get("healingCount").textContent,0);
  assert.equal(ui.buttons()[0].textContent,"Enable self-healing");
});
test("stale inventory retains removable enrollment; cancellation sends nothing",async()=>{
  const ui = await setup({targets:{[id]:server.name}, live:true,paused:true,inventory_fresh:false,servers:[]},false);
  assert.equal(ui.get("healingState").textContent,"Paused");
  assert.equal(ui.buttons()[0].textContent,"Remove enrollment");
  await ui.buttons()[0].onclick();
  assert.equal(ui.requests.filter(r=>r.opts.method==="POST").length,0);
});
test("inactive and preview servers cannot be enrolled",async()=>{
  for(const sample of [{live:true,servers:[{...server,status:"SHUTOFF"}]},{live:false,servers:[server]}]){
    const ui = await setup({targets:{},paused:false,inventory_fresh:true,...sample});
    assert.equal(ui.buttons()[0].disabled,true);
  }
});
