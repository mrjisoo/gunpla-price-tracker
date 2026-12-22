const $ = id => document.getElementById(id);
const names = {xianyu:"闲鱼",pdd:"拼多多"};
let tab, page, catalog = [];

async function request(type, params={}) {
  const r = await chrome.runtime.sendMessage({type,...params});
  if (!r.ok) throw Error(r.error);
  return r.data;
}

async function currentPage() {
  [tab] = await chrome.tabs.query({active:true,currentWindow:true});
  page = await chrome.tabs.sendMessage(tab.id,{type:"PAGE_STATUS"}).catch(() => null);
  $("page").textContent = page ? names[page.platform]+" · "+page.count+" 条" : "非支持页面";
  $("capture").disabled = !page || page.blocked;
  if (page?.blocked) $("result").textContent = "检测到登录/验证页，请人工完成后点击继续";
  if (!page && /^https:\/\/(www\.goofish\.com|(?:s\.)?2\.taobao\.com|(?:mobile\.)?yangkeduo\.com|www\.pinduoduo\.com)\//.test(tab.url))
    $("result").textContent = "请等待加载或刷新页面后重新打开插件";
}

const norm = s => (s || "").normalize("NFKC").toLowerCase().replace(/\s+/g,"");
function populate() {
  const query = norm($("search").value);
  const fields = k => [k.code,k.slug,k.name_zh,k.name_en,k.search_keyword_xianyu,k.search_keyword_pdd].map(norm);
  const rows = catalog.filter(k => [...fields(k),norm(k.series)].some(v => v.includes(query)));
  const keyword = norm(page?.query);
  const matches = keyword ? rows.filter(k => fields(k).includes(keyword)) : [];
  const selected = query ? rows[0]?.id : page?.kit_id || (matches.length===1 && matches[0].id);
  $("kit").replaceChildren(new Option(query ? "请选择模型" : "按页面关键词匹配",""));
  for (const k of rows) $("kit").add(new Option(k.name_zh+" · "+k.code,k.id,false,k.id===selected));
  if (query && !rows.length) $("kit").options[0].text = "没有匹配的模型";
}
$("search").oninput = populate;
$("capture").onclick = async () => {
  $("capture").disabled = true;
  $("result").textContent = "回传中…";
  try {
    const kit_id = Number($("kit").value) || null;
    if (!kit_id && $("search").value) throw Error("请选择模型");
    const r = await chrome.tabs.sendMessage(tab.id,{type:"CAPTURE",kit_id});
    $("result").textContent = r.message || r.error;
  } catch(e) {
    $("result").textContent = e.message.startsWith("请") ? e.message : "页面已变化，请刷新后重试";
  } finally { $("capture").disabled = false; }
};

function render(q) {
  const total = q?.total || 0;
  const completed = q?.completed || 0;
  const finished = completed === total;
  $("count").textContent = "已完成 "+completed+" / "+total;
  $("progress").max = total || 1;
  $("progress").value = completed;
  $("current").textContent = !q ? "选择范围和平台后加载队列" : finished ? "巡检完成" :
    [q.current.name_zh,names[q.current.platform],q.reason || (q.done ? "已回传" : q.tabId == null ? "待打开" : "等待回传")].join(" · ");
  if (q?.skipped) $("current").textContent += " · 已跳过 "+q.skipped+" 项";
  $("pause").textContent = q?.paused ? "继续" : "暂停";
  const skipping = q?.tabId != null && !q.done;
  $("next").textContent = skipping ? "跳过并打开下一款" : "打开下一款";
  $("next").disabled = finished || !!q?.paused || (skipping && q.index+1===total);
  $("pause").disabled = finished;
  $("stop").disabled = !q;
  if (q) $("auto").checked = q.auto;
}

function control(id,type,params=()=>({})) {
  $(id).onclick = async () => {
    $("notice").textContent = "";
    $(id).disabled = true;
    try { render(await request(type,params())); }
    catch(e) {
      $("notice").textContent = e.message;
      render(await request("QUEUE_STATUS"));
    } finally { if (id==="load") $(id).disabled=false; }
  };
}
control("load","QUEUE_START",() => {
  const value = $("scope").value;
  const grade = ["RG","MG","PG"].includes(value) ? value : "all";
  return {scope:grade==="all" ? value : "grade",grade,auto:$("auto").checked,
    platforms:Object.keys(names).filter(key => $(key).checked)};
});
control("next","QUEUE_NEXT");
control("pause","QUEUE_PAUSE");
control("stop","QUEUE_STOP");
$("auto").onchange = () => request("QUEUE_AUTO",{auto:$("auto").checked});
chrome.storage.onChanged.addListener((changes,area) => {
  if (area==="local" && changes.queue) request("QUEUE_STATUS").then(render);
});

async function connect() {
  const {apiBase="http://127.0.0.1:8787"} = await chrome.storage.local.get("apiBase");
  $("base").value = $("board").href = apiBase;
  try {
    const health = await request("CHECK_HEALTH");
    $("health").textContent = "已连接 "+new URL(apiBase).host;
    $("health").className = "online";
    $("fx").textContent = "当前汇率 "+health.fx.suan_rate.toFixed(2)+" 算";
    $("search").placeholder = "搜索 "+health.total_kits+" 款模型 · 名称、编号或系列";
    catalog = await request("FETCH_KITS");
    populate();
  } catch(e) {
    $("health").textContent = "未启动";
    $("health").className = "";
    $("fx").textContent = "当前汇率 — 算";
    $("result").textContent = e.message;
  }
}
$("save").onclick = async () => {
  const apiBase = $("base").value.trim().replace(/\/$/,"");
  if (!/^http:\/\/(localhost|127\.0\.0\.1):\d{1,5}$/.test(apiBase) || Number(apiBase.split(":")[2])>65535) {
    $("error").textContent = "请输入 http://127.0.0.1:端口 或 http://localhost:端口";
    return;
  }
  await chrome.storage.local.set({apiBase});
  location.reload();
};
request("QUEUE_STATUS").then(render);
currentPage().then(connect);
