const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const read = name => fs.readFileSync(path.join(__dirname,"../frontend",name),"utf8");
const html = read("index.html"), js = read("pools.js");
const codes = ["roundrobin","leastconn","source"];
const names = ["Round Robin","Least Connections","Source IP (IP Hash)"];
test("canonical HAProxy labels retain the existing algorithm values",()=>{
  const select = html.match(/<select name="algorithm">([\s\S]*?)<\/select>/)[1];
  const options = [...select.matchAll(/<option value="([^"]+)">([^<]+)<\/option>/g)];
  assert.deepEqual(options.map(o=>o[1]),codes);
  assert.deepEqual(options.map(o=>o[2]),names);
  const context = vm.createContext({codes});
  vm.runInContext(js.slice(js.indexOf("  const algorithmLabels"),js.indexOf("  async function api"))+
    "\nglobalThis.labels = codes.map(algorithmLabel);",context);
  assert.deepEqual(Array.from(context.labels),names);
  assert.match(js,/algorithmLabel\(g\.algorithm\)/);
  assert.match(js,/algorithm:f\.algorithm\.value/);
  assert.match(js,/weight\.max=256/);
});
test("listener port label uses configured host rather than an obsolete fixed IP",()=>{
  assert.match(html,/id="poolPortLabel">Listener port/);
  assert.match(js,/const listenerHost = g\?\.host \|\| state\.host/);
});
