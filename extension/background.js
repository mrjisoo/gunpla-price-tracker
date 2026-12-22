const local = chrome.storage.local;
const defaultBase = "http://127.0.0.1:8787";
const warning = "检测到登录/验证页，请人工完成后点击继续";

async function api(path, body) {
  const {apiBase = defaultBase} = await local.get("apiBase");
  if (!/^http:\/\/(localhost|127\.0\.0\.1):\d{1,5}$/.test(apiBase))
    throw Error("请设置本机服务地址");
  let response;
  try {
    response = await fetch(apiBase + path, {
      redirect: "error", signal: AbortSignal.timeout(15000),
      ...(body && {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)})
    });
  } catch {
    throw Error("无法连接胶价雷达，请启动本地服务并检查地址");
  }
  const result = await response.json().catch(() => null);
  if (!response.ok || !result) {
    throw Error(typeof result?.detail === "string" ? result.detail : "服务返回异常，请检查采集内容或地址 (" + response.status + ")");
  }
  return result;
}

function fetchQueue({scope="watchlist", grade="all", limit=1000}) {
  return api("/api/sync/extension-queue?" + new URLSearchParams({scope,grade,limit}));
}

// Serialize storage transitions, including late capture results and tab events.
let pending = Promise.resolve();
function change(fn) {
  const task = pending.then(async () => {
    const {queue} = await local.get("queue");
    return fn(queue);
  });
  pending = task.catch(() => {});
  return task;
}

function status(q) {
  return q && {total:q.items.length, index:q.index, current:q.items[q.index],
    completed:q.index + Number(q.done), paused:q.paused, reason:q.reason, auto:q.auto,
    tabId:q.tabId, done:q.done, skipped:q.skipped};
}

let timer;
async function save(q) {
  clearTimeout(timer);
  await local.set({queue:q});
  if (q?.due && !q.paused) {
    const due = q.due;
    timer = setTimeout(() => change(async current => {
      if (current?.due !== due || current.paused) return;
      const page = await inspect(current.tabId);
      const item = current.items[current.index];
      if (!page || page.blocked || page.kit_id !== item.id || page.platform !== item.platform)
        return pause(current, page?.blocked ? warning : "请检查巡检标签页后继续");
      await next(current).catch(() => pause(current,"无法打开下一款，请检查标签页"));
    }), Math.max(0, due - Date.now()));
  }
  return status(q);
}

async function inspect(id) {
  try { return await chrome.tabs.sendMessage(id, {type:"PAGE_STATUS"}); }
  catch { return null; }
}

function pause(q, reason="已暂停") {
  return save({...q, paused:true, reason, due:null});
}

async function next(q) {
  if (!q || q.paused) throw Error("请先加载或继续队列");
  const index = q.index + Number(q.tabId != null || q.done);
  const item = q.items[index];
  if (!item) return status(q);
  if (q.tabId != null) {
    const page = await inspect(q.tabId);
    if (!page || page.blocked) return pause(q, warning);
  }
  const options = {url:item.url, active:true};
  const tab = q.tabId == null ? await chrome.tabs.create(options) : await chrome.tabs.update(q.tabId, options);
  const skipped = q.skipped + Number(q.tabId != null && !q.done);
  return save({...q, index, skipped, tabId:tab.id, done:false, due:null, reason:""});
}

async function toggle(q) {
  if (!q) throw Error("请先加载队列");
  if (!q.paused) return pause(q);
  if (q.tabId != null) {
    const page = await inspect(q.tabId);
    if (page?.blocked || !page) return pause(q, warning);
  }
  return save({...q, paused:false, reason:"", due:q.auto && q.done ? Date.now()+8000 : null});
}

async function handle(m, sender) {
  const tab = sender.tab?.id;
  switch (m.type) {
    case "CHECK_HEALTH": return api("/api/overview");
    case "FETCH_KITS": return api("/api/kits?" + new URLSearchParams({q:m.q || ""}));
    case "FETCH_QUEUE": return fetchQueue(m);
    case "QUEUE_START": {
      const rows = await fetchQueue(m);
      const items = rows.flatMap(({id,name_zh,...row}) => m.platforms.map(platform =>
        ({id,name_zh,platform,url:row[platform+"_url"]})));
      if (!items.length) throw Error("所选范围没有巡检项，请检查关注清单和平台");
      return change(() => save({items,index:0,skipped:0,done:false,paused:false,auto:m.auto,tabId:null}));
    }
    case "QUEUE_AUTO": return change(q => q && save({...q,auto:m.auto,
      due:m.auto && q.done && !q.paused && q.index+1 < q.items.length ? Date.now()+8000 : null}));
    case "QUEUE_STATUS": return change(status);
    case "QUEUE_NEXT": return change(next);
    case "QUEUE_PAUSE": return change(toggle);
    case "QUEUE_STOP": return change(() => save(null));
    case "BLOCKED": return change(q => q && q.tabId === tab && pause(q, warning));
    case "SUBMIT_LISTINGS": {
      const result = await api("/api/ingest/browser-extension", m.payload);
      await change(q => {
        const item = q?.items[q.index];
        if (!item || q.tabId !== tab || q.done || result.matched_kit.id !== item.id ||
            m.payload.platform !== item.platform) return;
        const advance = q.auto && !q.paused && q.index+1 < q.items.length;
        return save({...q, done:true, due:advance ? Date.now()+8000 : null});
      });
      return result;
    }
    default: throw Error("未知操作");
  }
}

chrome.runtime.onMessage.addListener((message,sender,reply) => {
  handle(message,sender).then(data => reply({ok:true,data}), e => reply({ok:false,error:e.message}));
  return true;
});
chrome.tabs.onRemoved.addListener(id => change(q => {
  if (q?.tabId === id) return pause({...q,tabId:null}, "巡检标签页已关闭");
}));
chrome.tabs.onUpdated.addListener((id,info) => {
  if (info.url && /login|passport|verify|captcha/i.test(info.url))
    change(q => q?.tabId === id && pause(q, warning));
});
// Restore an interrupted countdown on worker restart.
change(q => q?.due && save(q));
