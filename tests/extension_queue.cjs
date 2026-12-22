const assert = require("node:assert/strict");
const stored = {};
let listener, timer, blocked = false;
const visits = [];
const item = {id:7, name_zh:"测试", xianyu_url:"fish", pdd_url:"pdd"};
global.chrome = {
  runtime:{onMessage:{addListener(fn){ listener=fn; }}},
  storage:{local:{
    async get(key){ return {[key]:stored[key]}; },
    async set(values){ Object.assign(stored,structuredClone(values)); }
  }},
  tabs:{
    onRemoved:{addListener(){}}, onUpdated:{addListener(){}},
    async create({url}){ visits.push(url); return {id:42}; },
    async update(id,{url}){ assert.equal(id,42); visits.push(url); return {id}; },
    async sendMessage(){ return {blocked,kit_id:7,platform:"xianyu"}; }
  }
};
global.fetch = async url => Response.json(url.includes("extension-queue") ? [item] : {matched_kit:item});
global.setTimeout = (fn, delay) => {
  assert.ok(delay > 7500 && delay <= 8000);
  timer = fn;
  return 1;
};
global.clearTimeout = () => { timer=null; };
require("../extension/background.js");

async function send(type, params={}, id=42) {
  const response = await new Promise(resolve => listener({type,...params},{tab:{id}},resolve));
  assert.ok(response.ok, response.error);
  return response.data;
}

(async () => {
  const q = await send("QUEUE_START",{platforms:["xianyu","pdd"],auto:true});
  assert.equal(q.total,2);
  await send("QUEUE_NEXT");
  const capture = {payload:{platform:"xianyu"}};
  await send("SUBMIT_LISTINGS",capture,99);
  assert.equal((await send("QUEUE_STATUS")).completed,0);
  await send("SUBMIT_LISTINGS",capture);
  const stale = timer;
  blocked=true;
  await send("BLOCKED");
  await stale();
  assert.equal((await send("QUEUE_PAUSE")).paused,true);
  assert.deepEqual(visits,["fish"]);
  blocked=false;
  assert.equal((await send("QUEUE_PAUSE")).paused,false);
  await timer();
  assert.deepEqual(visits,["fish","pdd"]);
  await send("SUBMIT_LISTINGS",{payload:{platform:"pdd"}});
  assert.equal((await send("QUEUE_STATUS")).completed,2);
  assert.equal(timer,null);
  await send("QUEUE_STOP");
  assert.equal(await send("QUEUE_STATUS"),null);
})().catch(error => { console.error(error); process.exitCode=1; });
