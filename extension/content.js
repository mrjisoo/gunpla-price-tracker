function mountRadar(platform, label, products) {
  const clean = s => (s || "").replace(/\s+/g," ").trim();
  const read = el => clean(el?.innerText || el?.textContent);
  const priceSelector = '[data-price],[itemprop="price"],[class*="price" i]';
  const money = /[¥￥]\s*([\d,]+(?:\s*\.\s*\d+)?)/;
  const warning = "检测到登录/验证页，请人工完成后点击继续";

  function blocked() {
    return /login|passport|verify|captcha|扫码|登录|安全验证/i.test(location.href+" "+document.title) ||
      /滑块|安全验证|请登录|扫码登录|扫码验证|请扫码|验证码登录|captcha|verify your identity|^(?:login|passport|verify|扫码)$/im.test(document.body.innerText) ||
      [...document.querySelectorAll('iframe[src*="captcha"],iframe[src*="login"],[id*="captcha"],[role="dialog"]')]
        .some(el => el.getClientRects().length && (el.matches('iframe,[id*="captcha"]') || /登录|扫码|验证|login|passport|verify/i.test(read(el))));
  }

  function binding() {
    const params = new URLSearchParams(location.search);
    const id = new URLSearchParams(location.hash.slice(1)).get("gunpla_kit_id");
    const query = params.get("q") || params.get("search_key") || params.get("keyword") ||
      document.querySelector('input[type="search"],input[placeholder*="搜"],input[name="q"],input[name="keyword"]')?.value;
    return {platform, query:clean(query), kit_id:/^[1-9]\d*$/.test(id) ? Number(id) : null};
  }

  function listing(card) {
    const text = read(card);
    if (!text || text.length > 1200 || !card.getClientRects().length) return;
    const price = card.querySelector(priceSelector);
    const value = price?.dataset.price || price?.getAttribute("content") ||
      clean(price?.textContent) || card.dataset.price || "";
    const raw = value.match(money)?.[1] || text.match(money)?.[1] ||
      value.match(/\d[\d,]*(?:\.\d+)?/)?.[0] || text.match(/(\d[\d,]*(?:\.\d+)?)\s*元/)?.[1];
    const price_cny = Number(raw?.replace(/[,\s]/g,""));
    if (!Number.isFinite(price_cny)) return;
    const heading = card.querySelector('[data-title],[itemprop="name"],[class*="title" i],h2,h3,h4');
    const title = clean(card.dataset.title || heading?.dataset.title) || read(heading) ||
      clean(card.getAttribute("title") || card.querySelector("img[alt]")?.alt) ||
      clean(text.split(/[¥￥]/)[0]) || clean(text.replace(money,""));
    if (!title || !/[a-z\u3400-\u9fff]/i.test(title)) return;
    const seller_name = read(card.querySelector('[class*="seller" i],[class*="nick" i],[class*="shop" i],[class*="userName" i],[data-seller]')) || card.dataset.seller || "";
    const link = card.closest("a[href]") || card.querySelector('a[href*="item"],a[href*="goods"],a[href]');
    let item_url = /^https?:/.test(link?.href) ? link.href : "";
    if (!item_url && card.dataset.goodsId) item_url = "https://mobile.yangkeduo.com/goods.html?goods_id="+encodeURIComponent(card.dataset.goodsId);
    if (!item_url && card.dataset.itemId) item_url = "https://www.goofish.com/item?id="+encodeURIComponent(card.dataset.itemId);
    const condition_tag = read(card.querySelector('[class*="condition" i]')) ||
      (text.match(/全新未拼|全新|未拆封|未拼|已拼|二手|已拆|成品|素组|定金|空盒/g) || []).join(" ");
    return {title, price_cny, seller_name, item_url, condition_tag};
  }

  function extract() {
    const rows = [];
    const seen = new Set();
    const accepted = new Set();
    function insideCard(el) {
      for (; el; el=el.parentElement) if (accepted.has(el)) return true;
      return false;
    }
    const cards = products + ',article,li,[role="listitem"],a[href],[class*="card" i]';
    function add(card) {
      if (seen.has(card) || insideCard(card)) return true;
      if (((card.innerText || "").match(/[¥￥]\s*\d/g) || []).length > 1 &&
          !card.matches(products) && card.querySelectorAll("a[href],img").length > 1) return false;
      if (card.querySelector(products) && !card.matches(products)) return false;
      const row = listing(card);
      if (!row) return false;
      rows.push(row);
      accepted.add(card);
      for (let el=card; el; el=el.parentElement) seen.add(el);
      return true;
    }
    // Prefer product containers, then infer a card from a nearby price and title.
    for (const card of document.querySelectorAll(products)) add(card);
    for (const card of document.querySelectorAll(cards)) add(card);
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    const seeds = new Set(document.querySelectorAll(priceSelector));
    while (walker.nextNode()) {
      if (/[¥￥]|\d元/.test(walker.currentNode.data)) seeds.add(walker.currentNode.parentElement);
    }
    for (const seed of seeds) {
      if (seed.closest("script,style,noscript") || insideCard(seed)) continue;
      let el = seed.parentElement;
      for (let i=0; el && el!==document.body && i<5; i++,el=el.parentElement) {
        if (seen.has(el) || el.querySelectorAll("img").length>4 || add(el)) break;
      }
    }
    return rows;
  }

  const host = document.createElement("div");
  host.style.cssText = "all:initial!important;position:fixed!important;bottom:22px;right:20px;z-index:2147483647!important";
  const root = host.attachShadow({mode:"closed"});
  root.innerHTML = `<style>
    section{font:13px/1.6 system-ui,sans-serif;color:#efffff;background:#101d2bf7;
      border:1px solid #345368;border-radius:14px;padding:10px 13px;box-shadow:0 8px 32px #00101f55;width:228px}
    header,footer{display:flex;align-items:center;justify-content:space-between;gap:10px}
    header{cursor:move;user-select:none;touch-action:none;font-weight:700}
    p{color:#b6c9dc;margin:6px 0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
    button{border:0;border-radius:8px;background:#55ebc8;padding:7px 12px;color:#082423;font-weight:bold;cursor:pointer}
    header button{background:#24364a;color:white;padding:2px 9px}
    button:disabled{opacity:.5}output{display:block;color:#65f5d3;overflow-wrap:anywhere}
    output:not(:empty){margin-top:7px}
  </style><section><header><span></span><button aria-label="展开或收起">−</button></header>
  <main><p></p><footer><b></b><button>一键回传</button></footer><output></output></main></section>`;
  document.body.append(host);
  const $ = selector => root.querySelector(selector);
  $("span").textContent = "胶价雷达 · " + label;
  $("header button").onclick = e => {
    $("main").hidden = !$("main").hidden;
    e.target.textContent = $("main").hidden ? "+" : "−";
  };
  const head = $("header");
  head.onpointerdown = e => {
    if (e.target.closest("button")) return;
    const rect = host.getBoundingClientRect();
    head.setPointerCapture(e.pointerId);
    head.onpointermove = p => {
      host.style.right = host.style.bottom = "auto";
      host.style.left = Math.max(0,Math.min(innerWidth-rect.width,rect.left+p.clientX-e.clientX))+"px";
      host.style.top = Math.max(0,Math.min(innerHeight-rect.height,rect.top+p.clientY-e.clientY))+"px";
    };
  };
  head.onlostpointercapture = () => head.onpointermove = null;

  let busy=false, locked=false, lastId, rows=[], pageUrl;
  const submit = $("footer button");
  const feedback = $("output");
  function scan() {
    const info = binding();
    const stop = blocked();
    if (stop && !locked) chrome.runtime.sendMessage({type:"BLOCKED"});
    if (stop || locked || pageUrl !== location.href) feedback.textContent = stop ? warning : "";
    locked = stop;
    pageUrl = location.href;
    rows = stop ? [] : extract();
    submit.disabled = stop || busy || !rows.length;
    $("b").textContent = stop ? "等待人工验证" : "识别到 "+rows.length+" 条";
    if (!info.kit_id) $("p").textContent = info.query || "请在插件中选择模型";
    else if (lastId !== info.kit_id) {
      $("p").textContent = "模型 #"+info.kit_id+" "+info.query;
      chrome.runtime.sendMessage({type:"FETCH_KITS"}).then(r => {
        const kit = r.data?.find(k => k.id === info.kit_id);
        if (kit && lastId === kit.id) $("p").textContent = kit.name_zh;
      });
    }
    lastId = info.kit_id;
    return {...info, count:rows.length, blocked:stop};
  }

  async function capture(override) {
    if (busy) return {error:"正在回传"};
    const {platform,query,kit_id,blocked:stop} = scan();
    if (stop || !rows.length) return {error:stop ? warning : "未识别到报价，请等待商品加载"};
    busy = submit.disabled = true;
    feedback.textContent = "回传中…";
    try {
      const payload = {kit_id:override || kit_id,query,platform,page_url:location.href,listings:rows};
      const r = await chrome.runtime.sendMessage({type:"SUBMIT_LISTINGS",payload});
      if (!r.ok) throw Error(r.error);
      const d = r.data;
      const signal = {BUY_NOW:"好价可入",WATCH:"接近好价",HIGH:"偏高",NO_DATA:"暂无报价"}[d.buy_signal];
      const price = d.low_cluster_suan == null ? "" : " · 低位均价 ¥"+d.low_cluster_avg_cny+" ("+d.low_cluster_suan.toFixed(2)+"算)";
      const message = d.matched_kit.name_zh+" 已入库 · 今日有效 "+d.valid_count+" 条，过滤 "+d.filtered_count+" 条"+price+" · "+signal;
      feedback.textContent = message;
      return {message};
    } catch(e) {
      feedback.textContent = e.message;
      return {error:e.message};
    } finally {
      busy = false;
      submit.disabled = locked || !rows.length;
    }
  }

  submit.onclick = e => { if (e.isTrusted) capture(); };
  chrome.runtime.onMessage.addListener((m, sender, reply) => {
    if (m.type === "PAGE_STATUS") reply(scan());
    if (m.type === "CAPTURE") {
      capture(m.kit_id).then(reply);
      return true;
    }
  });
  let timer;
  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(scan,800);
  }
  new MutationObserver(schedule).observe(document.body,{childList:true,subtree:true,characterData:true,
    attributes:true,attributeFilter:["hidden","aria-hidden","src","data-price"]});
  addEventListener("scroll",schedule,true);
  addEventListener("hashchange",schedule);
  scan();
}

if (/(?:^|\.)(goofish|taobao)\.com$/i.test(location.hostname)) {
  mountRadar("xianyu", "闲鱼", 'a[href*="/item"],a[href*="item.htm"],[data-item-id],[class*="feeds-item"],[class*="item-card"]');
} else if (/(?:^|\.)(yangkeduo|pinduoduo)\.com$/i.test(location.hostname)) {
  mountRadar("pdd", "拼多多", 'a[href*="goods"],[data-goods-id],[class*="goods-item"],[class*="goodsCard"],[class*="product-card"]');
}
